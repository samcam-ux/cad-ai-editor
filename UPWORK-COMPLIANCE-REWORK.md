# Upwork Tab — ToS Compliance Rework (DRAFT for Samuel's approval)

Date: 2026-10-16. Status: **not implemented** — needs Samuel's go-ahead before any code changes.

## Why this can't ship as built

Verified against Upwork's current terms on 2026-10-16:

1. **Storing/logging in with the user's Upwork credentials is explicitly banned.**
   Upwork API Terms of Use: *"Proxy, request, or use Upwork account user names or
   passwords in any fashion for any reason."*
   Source: https://upwork.pactsafe.io/versions/6a74df4bd345fd9b6c1d3b1e.pdf
   → The "Upwork credentials in Secure Vault" + browser-automation login design
   violates this directly.

2. **Scraping job listings via automation is explicitly banned.**
   Same terms: *"Download, scrape, post, or transmit, in any form or by any means,
   any part of the Site or Site Services, including data retrieved by web browser
   plugins."*
   → `SEARCH_TASK` (extract top-N job listings as JSON) violates this.

3. **Automated proposal submission / messaging is automated account activity.**
   Upwork actively fights automation (anti-bot measures; crackdowns on AI-assisted
   proposal flooding). Automated submits from the app = ban risk for the account
   holder. "Written permission from Upwork" is the only clean path, and Upwork's
   API program is enterprise-gated — slow and unlikely for a $29 tool.

4. **There is no compliant monitoring feed.** Upwork discontinued RSS job feeds in
   August 2024. Upwork's own guidance: use saved searches + notifications + their API.
   Sources: https://upwex.io/blog/alternatives-to-upwork-rss-feeds-how-to-continue-receiving-job-updates/ ,
   https://feeder.co/knowledge-base/rss-content/feeder-for-freelancers-finding-remote-work/

## Personal stake for Samuel

He hires structural engineers on Upwork as a **client** (James Broderick — $400
milestone open on the Daly garage; Brenden B. — Stokes deck redwood revision).
If he demos the automation on his own account and it gets flagged, those active
engineering relationships are disrupted. Also: selling "auto-apply" as a headline
feature and then having buyers' accounts banned = refunds + chargebacks +
reputation damage.

## Rework plan: "copilot" model — the app never touches Upwork

Keep ~80% of the value (proposal drafting, bid math), drop 100% of the ban risk.
The human does all clicking on Upwork; the app only drafts.

| Current (violates ToS) | Reworked (compliant) |
|---|---|
| `SEARCH_TASK`: browser automation scrapes job listings | **Search-link builder**: app generates a pre-filled Upwork search URL (keywords + Engineering & Architecture category). User opens it in their own browser, turns on Upwork's saved-search notifications. User pastes interesting job URLs back into the app. Delete `SEARCH_TASK`. |
| `APPLY_TASK`: automation fills + submits the proposal | **Proposal studio** (keep `build_proposal` + `calculate_bid`): app drafts the tailored cover letter + suggests the bid (30%-below logic stays as a *suggestion*). UI shows copy-paste blocks + "Submit manually on Upwork" checklist. Delete the auto-submit task. |
| `DOWNLOAD_MARKUPS_TASK`: automation pulls files from contract messages | **Manual upload**: user downloads markups from Upwork messages themselves and drops them into the app's redline flow (which already exists). Delete the task. |
| `SEND_DELIVERABLE_TASK`: automation uploads file + sends client message | **Message drafts**: app generates the client message as a copy-paste draft; user uploads the file and sends it in Upwork themselves. Delete the task. |
| Upwork username/password in Secure Vault | **Remove entirely.** No credential storage, no logged-in automation. |

### UI / copy changes
- Tab header: "💼 Upwork Jobs — Find CAD jobs → AI proposals → deliver via Upwork"
  → "✉️ Proposal Assistant — draft winning proposals in 60 seconds; you submit"
- Buttons "Get search task" / "Get send task" → "Open Upwork search" (link),
  "Copy proposal draft", "Copy client message"
- Status copy must never imply the app submits anything.

### Docs / marketing changes (README.md, LAUNCH.md, landing page)
- Remove "auto-apply", "submit proposals", "Upwork job search/apply/delivery",
  "30%-below-offer auto-bid pricing" as shipped features.
- Replace with: "AI proposal drafts + smart bid suggestions for Upwork jobs —
  you stay in control, your account stays safe."

### Optional later path
Apply for Upwork API access / written automation permission through Upwork's
developer program. Enterprise-gated, slow — revisit only if the product scales.

## Effort estimate
~1–2 hours: delete 4 task templates + credential handling, add search-URL
builder, reword UI/docs. No changes to the core redline→CAD product.
