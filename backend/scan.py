"""3D Scan feature — photo-based room/site capture for Redline Robot.

Pipeline:
    phone photos -> 3D reconstruction -> scaled point cloud ->
    browser viewer (measure / set scale / top view) -> shareable client link.

Reconstruction engine: Dust3r (deep-learning multi-view stereo, pip-installable,
no camera calibration needed). OpenSfM was evaluated and REJECTED:
`pip install opensfm` fails — the package is NOT on PyPI ("No matching
distribution found"). Building OpenSfM from source requires a C++ toolchain
plus the Ceres solver and other native deps — unworkable inside the small
Railway containers this app deploys to. COLMAP was ruled out for the same
reason (too heavy). See SCAN-FEATURE.md for the full analysis and alternatives.

The engine is isolated behind _run_engine(): if no engine is importable the
job fails fast with a clear message and the user's credits are refunded —
never a fake point cloud.
"""
import json
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
from fastapi import APIRouter, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from auth import DB_PATH, get_user_by_token, use_credit, refund_credits

# ---------------------------------------------------------------------------
# Pricing (placeholder — SAM SETS FINAL PRICING)
# ---------------------------------------------------------------------------
# Credits deducted per scan upload. Refunded automatically if reconstruction
# fails. Sam: change this number (or make it photo-count based) when you
# decide the business model. Pro/unlimited plans never consume credits.
SCAN_CREDIT_COST = 5

# Upload limits
MIN_PHOTOS = 10
MAX_PHOTOS = 80
MAX_TOTAL_BYTES = 300 * 1024 * 1024  # 300 MB per scan
ALLOWED_EXT = {".jpg", ".jpeg", ".png"}

# LiDAR mesh upload limits (native iOS ARKit capture, already in meters)
MAX_LIDAR_BYTES = 100 * 1024 * 1024  # 100 MB per mesh

# Point-cloud cap (keeps PLY files / browser memory reasonable)
MAX_POINTS = 150_000

BASE = Path(__file__).parent
SCAN_ROOT = BASE / "uploads" / "scans"
SCAN_ROOT.mkdir(parents=True, exist_ok=True)

router = APIRouter(prefix="/api/scan", tags=["scan"])


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------
def init_scan_db():
    db = sqlite3.connect(str(DB_PATH))
    db.executescript("""
        CREATE TABLE IF NOT EXISTS scan_jobs (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            message TEXT DEFAULT '',
            photo_count INTEGER DEFAULT 0,
            scale_factor REAL,
            share_token TEXT,
            point_count INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        );
    """)
    db.commit()
    db.close()


def _db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _get_job(job_id: str):
    db = _db()
    row = db.execute(
        "SELECT * FROM scan_jobs WHERE id = ?", (job_id,)).fetchone()
    db.close()
    return dict(row) if row else None


def _update_job(job_id: str, **fields):
    db = _db()
    sets = ", ".join(f"{k} = ?" for k in fields)
    db.execute(f"UPDATE scan_jobs SET {sets} WHERE id = ?",
               (*fields.values(), job_id))
    db.commit()
    db.close()


def _job_dir(job_id: str) -> Path:
    return SCAN_ROOT / job_id


# ---------------------------------------------------------------------------
# Reconstruction engine (Dust3r)
# ---------------------------------------------------------------------------
try:
    import torch  # noqa: F401
    from dust3r.inference import inference  # noqa: F401
    from dust3r.model import AsymmetricCroCo3DStereo  # noqa: F401
    from dust3r.utils.image import load_images  # noqa: F401
    from dust3r.cloud_opt import global_aligner, GlobalAlignerMode  # noqa: F401
    _ENGINE_AVAILABLE = True
    _ENGINE_NAME = "dust3r"
except Exception as _e:  # pragma: no cover — import guard
    _ENGINE_AVAILABLE = False
    _ENGINE_NAME = None
    _ENGINE_ERROR = str(_e)


def _run_engine(image_paths: list, progress_cb) -> tuple:
    """Run 3D reconstruction.

    Returns (points (N,3) float32, colors (N,3) uint8) in arbitrary
    reconstruction units. Raises RuntimeError with a human-readable message
    on any failure (caller refunds credits).
    """
    if not _ENGINE_AVAILABLE:
        raise RuntimeError(
            "3D reconstruction engine is not installed on this server "
            f"(dust3r import failed: {_ENGINE_ERROR}). Your credits were "
            "refunded. See SCAN-FEATURE.md for deployment options.")
    return _run_dust3r(image_paths, progress_cb)


def _run_dust3r(image_paths: list, progress_cb) -> tuple:
    import torch
    from dust3r.inference import inference
    from dust3r.model import AsymmetricCroCo3DStereo
    from dust3r.utils.image import load_images
    from dust3r.cloud_opt import global_aligner, GlobalAlignerMode

    device = "cuda" if torch.cuda.is_available() else "cpu"
    # NOTE: default checkpoint corrected per dust3r README ("Usage" section):
    # naver/DUSt3R_ViTLarge_BaseDecoder_512_dpt. The weights download
    # automatically from HuggingFace on first run (~2 GB) unless
    # DUST3R_CHECKPOINT points at a local .pth file — bake it into the
    # Docker image to avoid slow cold starts (see SCAN-FEATURE.md).
    # LICENSE WARNING: Dust3r is CC BY-NC-SA 4.0 (NON-COMMERCIAL).
    # Using it in this revenue-generating app needs a license review.
    checkpoint = __import__("os").environ.get(
        "DUST3R_CHECKPOINT", "naver/DUSt3R_ViTLarge_BaseDecoder_512_dpt")

    progress_cb("Loading 3D model (first run downloads weights)…")
    model = AsymmetricCroCo3DStereo.from_pretrained(checkpoint).to(device)
    model.eval()

    progress_cb(f"Reconstructing from {len(image_paths)} photos…")
    # Star topology: pair every view with view 0 (robust, fewer pairs)
    images = load_images([str(p) for p in image_paths], size=512)
    pairs = [(images[0], images[i]) for i in range(1, len(images))]
    output = inference(pairs, model, device, batch_size=1, verbose=False)

    progress_cb("Aligning views into one model…")
    scene = global_aligner(output, device=device,
                           mode=GlobalAlignerMode.PointCloudOptimizer,
                           verbose=False)
    # Fewer iterations on CPU keeps small-container runtimes sane
    niter = 100 if device == "cpu" else 300
    scene.compute_global_alignment(init="mst", niter=niter,
                                   schedule="linear", lr=0.01)

    progress_cb("Building point cloud…")
    # Extraction follows dust3r's official "Usage" pattern:
    #   pts3d = scene.get_pts3d()          # list per view: (H, W, 3) tensor
    #   masks = scene.get_masks()          # list per view: (H, W) bool tensor
    #   imgs  = scene.imgs                 # list per view: (H, W, 3)
    def _to_numpy(x):
        if hasattr(x, "detach"):  # torch tensor
            return x.detach().cpu().numpy()
        return np.asarray(x)

    pts_list = scene.get_pts3d()
    mask_list = scene.get_masks()
    img_list = scene.imgs

    all_pts, all_col = [], []
    for pts, mask, img in zip(pts_list, mask_list, img_list):
        pts = _to_numpy(pts)
        keep = _to_numpy(mask).astype(bool) & np.isfinite(pts).all(axis=2)
        img = _to_numpy(img)
        if img.dtype != np.uint8:
            img = (np.clip(img, 0, 1) * 255).astype(np.uint8)
        all_pts.append(pts[keep])                       # (N, 3)
        all_col.append(img.reshape(-1, 3)[keep.reshape(-1)])  # (N, 3)

    points = np.concatenate(all_pts, axis=0).astype(np.float32)
    colors = np.concatenate(all_col, axis=0).astype(np.uint8)

    # Cap point count (random subsample) for browser + file sanity
    if len(points) > MAX_POINTS:
        idx = np.random.default_rng(0).choice(len(points), MAX_POINTS,
                                              replace=False)
        points, colors = points[idx], colors[idx]

    if len(points) < 100:
        raise RuntimeError(
            "Reconstruction produced too few 3D points — the photos probably "
            "don't overlap enough. Try 20–60 photos with 60–70% overlap "
            "between neighbours.")
    return points, colors


def _write_ply(path: Path, points: np.ndarray, colors: np.ndarray):
    """Write ASCII PLY. Points are pre-scaled to meters by the caller."""
    n = len(points)
    with open(path, "w") as f:
        f.write("ply\nformat ascii 1.0\n")
        f.write(f"element vertex {n}\n")
        f.write("property float x\nproperty float y\nproperty float z\n")
        f.write("property uchar red\nproperty uchar green\nproperty uchar blue\n")
        f.write("end_header\n")
        for (x, y, z), (r, g, b) in zip(points, colors):
            f.write(f"{x:.4f} {y:.4f} {z:.4f} {int(r)} {int(g)} {int(b)}\n")


def _regenerate_ply(job_id: str):
    """(Re)build the scaled PLY from cached recon data + current scale."""
    job = _get_job(job_id)
    d = _job_dir(job_id)
    data = np.load(d / "recon.npz")
    scale = job["scale_factor"] or 1.0
    _write_ply(d / "pointcloud.ply", data["points"] * scale, data["colors"])


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------
def _run_job(job_id: str, user_id: str):
    try:
        _update_job(job_id, status="processing",
                    message="Starting reconstruction…")
        d = _job_dir(job_id)
        images = sorted((d / "images").glob("*"))
        images = [p for p in images
                  if p.suffix.lower() in ALLOWED_EXT]

        def progress(msg: str):
            _update_job(job_id, message=msg)

        points, colors = _run_engine(
            [str(p) for p in images], progress)

        np.savez_compressed(d / "recon.npz",
                            points=points.astype(np.float32),
                            colors=colors.astype(np.uint8))
        _regenerate_ply(job_id)
        _update_job(job_id, status="ready", point_count=len(points),
                    message=f"Ready — {len(points):,} points. "
                            "Set a scale reference to measure in meters.")
    except Exception as e:
        # Honest failure: tell the user why, refund the credits.
        _update_job(job_id, status="failed", message=str(e)[:500])
        try:
            refund_credits(user_id, SCAN_CREDIT_COST)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Auth helper (same Bearer pattern as main.py)
# ---------------------------------------------------------------------------
def _current_user(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Not authenticated")
    user = get_user_by_token(authorization[7:])
    if not user:
        raise HTTPException(401, "Invalid or expired session")
    return user


def _deduct_credits(user_id: str, n: int):
    """Deduct n credits; refund partial takes and raise 402 if short."""
    taken = 0
    for _ in range(n):
        if not use_credit(user_id):
            break
        taken += 1
    if taken < n:
        if taken:
            try:
                refund_credits(user_id, taken)
            except Exception:
                pass
        raise HTTPException(
            402, f"Scan costs {n} credits; you have fewer. Top up to continue.")


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@router.post("/upload")
async def scan_upload(files: list[UploadFile] = File(...),
                      authorization: str = Header(None)):
    """Upload 10–80 room photos. Deducts SCAN_CREDIT_COST credits (refunded
    if reconstruction fails). Returns job_id; poll /status for progress."""
    user = _current_user(authorization)

    files = [f for f in files if f.filename]
    if not (MIN_PHOTOS <= len(files) <= MAX_PHOTOS):
        raise HTTPException(
            400, f"Upload {MIN_PHOTOS}–{MAX_PHOTOS} photos "
                 f"(got {len(files)}).")

    _deduct_credits(user["id"], SCAN_CREDIT_COST)

    job_id = uuid.uuid4().hex[:12]
    img_dir = _job_dir(job_id) / "images"
    img_dir.mkdir(parents=True, exist_ok=True)

    total = 0
    saved = 0
    for i, f in enumerate(files):
        ext = Path(f.filename).suffix.lower()
        if ext not in ALLOWED_EXT:
            continue
        dest = img_dir / f"img_{i:03d}{ext}"
        with open(dest, "wb") as out:
            while chunk := f.file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_TOTAL_BYTES:
                    out.close()
                    dest.unlink(missing_ok=True)
                    break
                out.write(chunk)
        saved += 1

    if saved < MIN_PHOTOS:
        refund_credits(user["id"], SCAN_CREDIT_COST)
        raise HTTPException(400, "Not enough valid JPG/PNG photos.")

    db = _db()
    db.execute(
        "INSERT INTO scan_jobs (id, user_id, status, message, photo_count,"
        " created_at) VALUES (?, ?, 'queued', 'Waiting to start…', ?, ?)",
        (job_id, user["id"], saved, datetime.utcnow().isoformat()))
    db.commit()
    db.close()

    threading.Thread(target=_run_job, args=(job_id, user["id"]),
                     daemon=True).start()
    return {"job_id": job_id, "photo_count": saved,
            "credits_used": SCAN_CREDIT_COST}


@router.post("/upload-lidar")
async def scan_upload_lidar(file: UploadFile = File(...),
                            source: str = "",
                            authorization: str = Header(None)):
    """Upload a LiDAR-captured mesh from the native iOS app.

    The mesh is binary little-endian PLY in meters (ARKit native units),
    so no reconstruction or scale calibration is needed — the job is
    marked ready immediately and plugs into the existing viewer pipeline.
    Contract documented in ios/LIDAR-API.md.
    """
    user = _current_user(authorization)

    if not file.filename or not file.filename.lower().endswith(".ply"):
        raise HTTPException(400, "Expected a .ply mesh file")

    _deduct_credits(user["id"], SCAN_CREDIT_COST)

    job_id = uuid.uuid4().hex[:12]
    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    dest = job_dir / "pointcloud.ply"

    total = 0
    with open(dest, "wb") as out:
        while chunk := file.file.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_LIDAR_BYTES:
                out.close()
                dest.unlink(missing_ok=True)
                refund_credits(user["id"], SCAN_CREDIT_COST)
                raise HTTPException(400, "Mesh exceeds 100 MB limit")
            out.write(chunk)

    if total < 100:
        dest.unlink(missing_ok=True)
        refund_credits(user["id"], SCAN_CREDIT_COST)
        raise HTTPException(400, "Uploaded file is empty or corrupt")

    # Sanity-check the PLY header (binary little-endian, has vertices)
    with open(dest, "rb") as f:
        header = f.read(2048)
    if not header.startswith(b"ply"):
        dest.unlink(missing_ok=True)
        refund_credits(user["id"], SCAN_CREDIT_COST)
        raise HTTPException(400, "Not a valid PLY file")
    header_text = header.split(b"end_header")[0].decode("ascii", "replace")
    if "format binary_little_endian" not in header_text:
        dest.unlink(missing_ok=True)
        refund_credits(user["id"], SCAN_CREDIT_COST)
        raise HTTPException(
            400, "PLY must be binary little-endian (ARKit export format)")
    if "element vertex" not in header_text:
        dest.unlink(missing_ok=True)
        refund_credits(user["id"], SCAN_CREDIT_COST)
        raise HTTPException(400, "PLY has no vertices")

    db = _db()
    db.execute(
        "INSERT INTO scan_jobs (id, user_id, status, message, photo_count,"
        " scale_factor, point_count, created_at)"
        " VALUES (?, ?, 'ready', 'LiDAR scan ready — already in meters.',"
        " 0, 1.0, -1, ?)",
        (job_id, user["id"], datetime.utcnow().isoformat()))
    db.commit()
    db.close()

    return {"job_id": job_id, "status": "ready",
            "credits_used": SCAN_CREDIT_COST,
            "message": "LiDAR mesh accepted — viewable immediately."}


@router.get("/{job_id}/status")
async def scan_status(job_id: str, authorization: str = Header(None)):
    user = _current_user(authorization)
    job = _get_job(job_id)
    if not job or job["user_id"] != user["id"]:
        raise HTTPException(404, "Scan not found")
    return {
        "job_id": job_id,
        "status": job["status"],
        "message": job["message"],
        "photo_count": job["photo_count"],
        "point_count": job["point_count"],
        "scale_factor": job["scale_factor"],
        "scale_set": job["scale_factor"] is not None,
        "engine": _ENGINE_NAME,
    }


class ScaleRequest(BaseModel):
    # Two clicked points, in currently-displayed (scaled) coordinates,
    # plus the real-world distance between them in meters.
    ax: float; ay: float; az: float
    bx: float; by: float; bz: float
    meters: float


@router.post("/{job_id}/set-scale")
async def scan_set_scale(job_id: str, req: ScaleRequest,
                         authorization: str = Header(None)):
    """Set the real-world scale from two identified points.

    The viewer shows the cloud multiplied by the current scale factor
    (1.0 until set). new_scale = meters * old_scale / displayed_distance.
    """
    user = _current_user(authorization)
    job = _get_job(job_id)
    if not job or job["user_id"] != user["id"]:
        raise HTTPException(404, "Scan not found")
    if job["status"] != "ready":
        raise HTTPException(400, "Scan is not ready yet")
    if req.meters <= 0:
        raise HTTPException(400, "Distance must be positive")

    disp = float(np.linalg.norm(
        np.array([req.ax - req.bx, req.ay - req.by, req.az - req.bz])))
    if disp <= 0:
        raise HTTPException(400, "Pick two different points")
    old_scale = job["scale_factor"] or 1.0
    new_scale = req.meters * old_scale / disp

    _update_job(job_id, scale_factor=new_scale)
    _regenerate_ply(job_id)
    return {"job_id": job_id, "scale_factor": new_scale,
            "message": f"Scale set: 1 reconstruction unit = "
                       f"{new_scale:.4f} m. Measurements now read in meters."}


def _resolve_job_for_read(job_id: str, token: str | None,
                          authorization: str | None):
    """Owner via Bearer token, or anyone with a valid share token."""
    job = _get_job(job_id)
    if not job:
        raise HTTPException(404, "Scan not found")
    if token and job["share_token"] and secrets.compare_digest(
            token, job["share_token"]):
        return job
    if authorization and authorization.startswith("Bearer "):
        user = get_user_by_token(authorization[7:])
        if user and job["user_id"] == user["id"]:
            return job
    raise HTTPException(401, "Not authorized")


@router.get("/{job_id}/pointcloud")
async def scan_pointcloud(job_id: str, token: str | None = None,
                          authorization: str = Header(None)):
    """Serve the scaled point cloud as PLY (reconstruction units × scale)."""
    job = _resolve_job_for_read(job_id, token, authorization)
    if job["status"] != "ready":
        raise HTTPException(400, f"Scan is {job['status']}")
    ply = _job_dir(job_id) / "pointcloud.ply"
    if not ply.exists():
        raise HTTPException(500, "Point cloud file missing")
    return FileResponse(str(ply), media_type="application/octet-stream",
                        filename=f"scan_{job_id}.ply")


@router.post("/{job_id}/share")
async def scan_share(job_id: str, authorization: str = Header(None)):
    """Create (or return) a public share token + viewer URL. No auth needed
    to view via the share link."""
    user = _current_user(authorization)
    job = _get_job(job_id)
    if not job or job["user_id"] != user["id"]:
        raise HTTPException(404, "Scan not found")
    if job["status"] != "ready":
        raise HTTPException(400, "Scan is not ready yet")
    if not job["share_token"]:
        token = secrets.token_urlsafe(16)
        _update_job(job_id, share_token=token)
    else:
        token = job["share_token"]
    return {"job_id": job_id, "share_token": token,
            "share_url": f"/api/scan/view/{token}"}


def _viewer_html_path() -> Path | None:
    for cand in (BASE / "frontend" / "scan_view.html",
                 BASE.parent / "frontend" / "scan_view.html"):
        if cand.exists():
            return cand
    return None


@router.get("/view/{share_token}", response_class=HTMLResponse)
async def scan_view(share_token: str):
    """Public, no-auth 3D viewer for a shared scan."""
    db = _db()
    row = db.execute("SELECT id, scale_factor FROM scan_jobs WHERE share_token = ?",
                     (share_token,)).fetchone()
    db.close()
    if not row:
        raise HTTPException(404, "Share link invalid")
    path = _viewer_html_path()
    if not path:
        raise HTTPException(500, "Viewer page missing")
    html = path.read_text()
    return HTMLResponse(html.replace("__SHARE_TOKEN__", share_token)
                           .replace("__JOB_ID__", row["id"])
                           .replace("__SCALE_SET__",
                                    "1" if row["scale_factor"] else "0"))
