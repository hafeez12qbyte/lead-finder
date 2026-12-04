# Lead Finder

Find US small-business leads from free OpenStreetMap data: pick a trade and a
city, get businesses sorted by how much they need a better online presence,
audit their websites, save the good ones, and export them to CSV.

Built for a $0 budget — **no paid APIs, no API keys.**

## Data sources (all free, no key)

| Source | Used for |
|---|---|
| OpenStreetMap **Nominatim** | Turning "Fort Worth, TX" into coordinates + a bounding box |
| OpenStreetMap **Overpass API** | Finding businesses by category inside that box |
| The business's own website | The optional per-lead website audit |

## How to run it locally

You need two terminals.

**1. Backend (FastAPI, port 8000)**

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app:app --port 8000
```

Check it: open http://localhost:8000/api/health → `{"status":"ok",...}`

**2. Frontend (React + Vite, port 5173)**

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173

The dev server proxies `/api` calls to the backend. If your backend runs
somewhere else, set `VITE_API_BASE` (see `frontend/src/App.jsx`).

**Tests**

```bash
cd backend
.venv/bin/python -m pytest test_app.py -q
```

## How the scores work

**Opportunity Score (0–100)** — from OpenStreetMap data only:

- No website listed: **+50**
- No phone listed: **+20**
- No email listed: **+15**
- No opening hours listed: **+15**

Higher = the business is harder to find/contact online = a better lead for
website services.

**Website Weakness Score (0–100)** — from the audit checks only:

- Site not reachable: **100** (by definition)
- No HTTPS: **+25**
- No mobile viewport tag: **+15**
- No phone visible on the page: **+10**
- No email visible on the page: **+10**

Response time is shown but not scored, so the score is reproducible.

## Features

- 12 business types (Plumber, Electrician, HVAC, Dentist, Restaurant, Cafe,
  Hair Salon, Lawyer, Gym, Auto Repair, Bakery, Hotel) plus a custom
  keyword search
- Stats header that is computed from the same rows shown in the results
- Filters: All / No website / Weak website (audited, score ≥ 25) / Has phone,
  plus a name/address text filter
- Per-lead website audit, save leads (stored in your browser's
  localStorage), and CSV export of exactly the currently filtered rows

## Known limits — read this

- **OpenStreetMap data is incomplete and noisy.** Many real businesses are
  missing, some listings are out of date, and phone/website fields are often
  blank in OSM even when the business has them. Coverage is much better for
  restaurants/cafes than for trades like plumbers. **Always verify a lead on
  its own website before contacting it.**
- The public Overpass API is shared and can be slow (a search can take
  30–90 seconds) or occasionally at capacity; the backend retries and falls
  back to mirror servers, and shows a plain-English error if all fail.
- The audit reads only the site's homepage HTML (up to 500 KB) — a phone
  number loaded by JavaScript or shown only on a contact page will be
  reported as "not visible".
- Saved leads live in one browser's localStorage; they are not synced or
  backed up.

## Live deployment (Vercel)

This repo root is the deployable copy: the Vite app builds from the root and
`api/index.py` is the same FastAPI app running as a Vercel Python serverless
function, so the frontend calls same-origin relative `/api` in production.
The function is capped at 60s (free plan); Overpass searches are therefore
kept light (12 km radius, short timeouts) and a slow source returns a
plain-English "timed out, try again" message. Local development stays as
described above in the original two-process layout.
