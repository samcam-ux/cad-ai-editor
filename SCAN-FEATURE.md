# 3D Scan — photo-based room/site capture

**Status: built, API + viewer complete. Reconstruction engine NOT deployed —
see "Engine situation" below. The feature is wired end-to-end and fails
gracefully (with automatic credit refund) until an engine is available.**

## What it is

A "📸 3D Scan" card in the app. Sam (or his client) walks a room taking
20–60 overlapping phone photos, uploads them, and gets back a 3D point cloud
he can orbit, measure, and share with clients — Polycam-style, but
photo-only (see limits).

## How it works

1. **Upload** — `POST /api/scan/upload` takes 10–80 JPG/PNG photos, deducts
   `SCAN_CREDIT_COST` credits (currently **5** — placeholder, Sam sets final
   pricing), creates a job, and starts reconstruction in a background thread.
2. **Progress** — `GET /api/scan/{id}/status` returns
   `queued | processing | ready | failed` plus a human-readable message.
   The frontend polls every 3 seconds with a progress bar.
3. **Reconstruction** — the engine turns the photo set into a dense 3D point
   cloud (arbitrary units). Output is cached as `recon.npz`.
4. **Scale** — reconstructions have no real-world units. In the viewer Sam
   taps two points a known distance apart (e.g. a taped doorway), enters the
   meters, and `POST /api/scan/{id}/set-scale` computes
   `new_scale = meters × old_scale ÷ displayed_distance`. The PLY is
   regenerated in meters.
5. **View & measure** — Three.js viewer (CDN r160): orbit/zoom, tap-two-points
   measurement (reads meters once scale is set), top-down "floor plan" view
   (camera placed along the shortest bbox axis).
6. **Share** — `POST /api/scan/{id}/share` mints a tokenized public link
   (`/api/scan/view/{token}`) — no login needed. The shared viewer is
   read-only with measurement; the point cloud is fetchable with
   `?token=…`.

## API summary

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /api/scan/upload` | Bearer | Upload 10–80 photos, deduct credits, start job |
| `GET /api/scan/{id}/status` | Bearer | Job status + progress message |
| `POST /api/scan/{id}/set-scale` | Bearer | Set meters from two tapped points |
| `GET /api/scan/{id}/pointcloud` | Bearer or `?token=` | Scaled PLY download |
| `POST /api/scan/{id}/share` | Bearer | Mint public share link |
| `GET /api/scan/view/{token}` | None (public) | Standalone 3D viewer page |

Code: `backend/scan.py` (engine isolated behind `_run_engine()`),
`backend/auth.py` gained `refund_credits()`, `backend/main.py` only adds the
router import + `init_scan_db()`. Frontend: new card in `frontend/index.html`
+ public `frontend/scan_view.html`. Nothing existing was changed.

## Limits (be upfront with users)

- **No LiDAR** — iPhone LiDAR isn't exposed to web browsers. This is
  photo-based reconstruction only: slower and less crisp than Polycam.
- **Scale needs a human measurement.** The cloud is unitless until Sam taps
  two points and enters a tape-measured distance. Garbage in, garbage out —
  measure carefully.
- **Photo discipline matters.** 60–70% overlap, slow walk-around, good light.
  Mirrors, blank walls, and moving people break reconstruction.
- **Processing time.** On a small container expect roughly 1–3 min per
  10 photos on CPU (much faster on GPU). Large photo sets may time out —
  keep scans under ~40 photos on the current hosting.
- **Ephemeral storage.** Scan files live under `uploads/scans/` and the job
  table is in the app SQLite DB — both are wiped on Railway redeploys unless
  a volume is attached (same as existing upload jobs today).
- **"Up" axis is approximate.** The top-down view aligns to the shortest
  bounding-box axis, not true vertical — fine for floor-plan-ish views, not
  for survey work.

## Engine situation (read before promising this to clients)

**OpenSfM does not work here.** `pip install opensfm` fails — the package is
not on PyPI at all ("No matching distribution found"). Building it from
source requires a C++ toolchain plus the Ceres solver and other native
libraries: a multi-hour, fragile build that does not belong in the small
Railway containers this app runs on. COLMAP was ruled out for the same
reason (too heavy).

**The designed engine is Dust3r** (deep-learning multi-view stereo: photos
in, dense point cloud out, no camera calibration needed). The integration
code exists in `backend/scan.py::_run_dust3r`, written against Dust3r's
official usage API — but it is **not installed and could not be validated
in this environment**, for two concrete reasons:

1. It needs **PyTorch (~1 GB installed) plus ~2 GB of model weights**
   (downloaded from HuggingFace on first run, or baked into the image via
   the `DUST3R_CHECKPOINT` env var), and **GBs of RAM at inference time**.
   The install attempt in this sandbox failed on disk/RAM limits alone.
2. **License: Dust3r is CC BY-NC-SA 4.0 — non-commercial.** Shipping it
   inside this revenue-generating product needs a license review with a
   lawyer, or a commercial alternative.

**What the app does today:** the engine import is guarded. With no engine
installed, a scan job fails within seconds with a clear message ("3D
reconstruction engine is not installed…") and **the 5 credits are refunded
automatically**. The frontend shows a warning banner. Nothing fake is ever
generated — verified by test.

**Realistic paths to turn it on:**

1. **Bigger Railway service / GPU worker.** Deploy a second service with
   4 GB+ RAM (or a GPU), Docker-install `torch` + `dust3r` (git clone
   `--recursive`), bake the checkpoint into the image, point this app at it
   — or run reconstruction there and copy back the PLY. Cleanest real
   option; costs more per month.
2. **Cloud photogrammetry API.** Services like Agisoft Metashape Cloud /
   Pix4Dcloud take photo uploads via API and return measured point clouds —
   true geometry, pay-per-scan. No heavy infra to babysit.
3. **NOT single-image AI 3D** (InstantMesh, Stable Fast 3D, etc.). Those
   hallucinate geometry from one photo — pretty, but not measurement-grade.
   Wrong tool for as-builts.

## Open decisions for Sam

1. **Pricing.** `SCAN_CREDIT_COST = 5` in `backend/scan.py` is a placeholder.
   Decide: flat credits per scan, per-photo, or Pro-only feature.
2. **Engine.** Pick path 1 or 2 above (or defer). Until then the tab is
   live but scans refund — consider hiding the card until an engine ships.
3. **Dust3r license.** If going the Dust3r route, get the non-commercial
   license question answered first.

## Testing

`backend/scan.py` was exercised end-to-end with a stubbed engine
(test-only, never shipped): 13 checks covering upload validation
(10–80 photos, auth), credit deduct (5) and refund-on-failure, job
lifecycle, PLY generation, set-scale math (4 units → 8 m = 2.0), scaled
PLY regeneration, share tokens, public viewer rendering, token auth
(including bogus-token rejection). All passed. `requirements.txt`
installs cleanly (adds `numpy` only).
