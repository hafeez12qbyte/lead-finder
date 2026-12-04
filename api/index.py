"""
Lead Finder — FastAPI backend
Data sources (all free, no API key):
  - OpenStreetMap Nominatim: geocode a US city to lat/lon + bounding box
  - OpenStreetMap Overpass API: businesses by category around that city

Opportunity Score (0-100) — computed ONLY from OSM source data, same logic
everywhere (backend returns it, frontend only displays it):
  +50  no website listed          (business is hardest to find / book online)
  +20  no phone listed            (harder to contact -> likely needs help,
                                    but also lowers reachability; kept small)
  +15  no email listed
  +15  no opening hours listed    (incomplete online presence)
  Score is capped at 100. A business with website+phone+email+hours scores 0.

Website Weakness Score (0-100) — computed ONLY from the /api/audit checks:
  +40  site not reachable
  +25  no HTTPS (only when reachable and URL is http)
  +15  no mobile viewport meta tag
  +10  no phone visible on page
  +10  no email visible on page
  Slow response (>3000 ms) adds +0 — response time is reported, not scored,
  to keep the score reproducible. If unreachable, score is 100 by definition
  (40 unreachable + we treat all other checks as failed: 25+15+10+10 = 100).
"""
import os
import re
import time
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

USER_AGENT = "LeadFinder/1.0 (local dev tool; contact: local user)"
# Respect a standard HTTPS proxy from the environment when one is set
# (some networks/VMs require it); on a normal home/office machine this is
# unset and httpx connects directly. Passed explicitly because httpx's
# automatic env parsing can fail on unusual NO_PROXY entries.
PROXY = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or None
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# (url, max_attempts) — main instance first, then public mirrors.
# Mirrors can return an HTML error page with HTTP 200; a failed JSON
# parse is treated as an error and falls through to the next attempt.
# Vercel serverless functions have a 60s execution budget, so the live
# version keeps the attempt list short: Nominatim (10s) + at most two
# Overpass attempts (22s each) stays inside the limit, and a slow source
# surfaces as the plain-English timeout error below instead of a crash.
OVERPASS_URLS = [
    ("https://overpass-api.de/api/interpreter", 1),
    ("https://overpass.private.coffee/api/interpreter", 1),
]

app = FastAPI(title="Lead Finder API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173",
                   "http://localhost:4173", "http://127.0.0.1:4173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Niche -> list of Overpass tag filters (key=value). Multiple filters are OR'd.
NICHE_TAGS: dict[str, list[tuple[str, str]]] = {
    "Plumber": [("craft", "plumber"), ("shop", "plumber"), ("trade", "plumber")],
    "Electrician": [("craft", "electrician"), ("trade", "electrician")],
    "HVAC": [("craft", "hvac"), ("trade", "hvac"), ("shop", "hvac")],
    "Dentist": [("amenity", "dentist"), ("healthcare", "dentist")],
    "Restaurant": [("amenity", "restaurant")],
    "Cafe": [("amenity", "cafe")],
    "Hair Salon": [("shop", "hairdresser"), ("amenity", "hairdresser")],
    "Lawyer": [("office", "lawyer"), ("amenity", "lawyer")],
    "Gym": [("leisure", "fitness_centre"), ("amenity", "gym")],
    "Auto Repair": [("shop", "car_repair"), ("amenity", "car_repair"), ("craft", "car_repair")],
    "Bakery": [("shop", "bakery"), ("amenity", "bakery")],
    "Hotel": [("tourism", "hotel")],
}
NICHES = sorted(NICHE_TAGS.keys()) + ["Custom"]


class SearchRequest(BaseModel):
    niche: str = Field(min_length=1)
    city: str = Field(min_length=1)
    state: str = Field(min_length=2, max_length=2)
    limit: int = Field(default=25, ge=1, le=100)
    keyword: str | None = None  # used when niche == "Custom"


class AuditRequest(BaseModel):
    url: str = Field(min_length=1)


def opportunity_score(tags: dict) -> int:
    score = 0
    if not (tags.get("website") or tags.get("contact:website")):
        score += 50
    if not (tags.get("phone") or tags.get("contact:phone")):
        score += 20
    if not (tags.get("email") or tags.get("contact:email")):
        score += 15
    if not tags.get("opening_hours"):
        score += 15
    return min(score, 100)


def normalize_lead(el: dict, niche: str) -> dict | None:
    tags = el.get("tags") or {}
    name = tags.get("name")
    if not name:
        return None
    website = tags.get("website") or tags.get("contact:website") or ""
    if website and not website.startswith(("http://", "https://")):
        website = "https://" + website
    phone = tags.get("phone") or tags.get("contact:phone") or ""
    email = tags.get("email") or tags.get("contact:email") or ""
    street_line = " ".join(p for p in [tags.get("addr:housenumber", ""), tags.get("addr:street", "")] if p).strip()
    if tags.get("addr:unit"):
        street_line = (street_line + " " + tags["addr:unit"]).strip()
    addr_parts = [
        street_line,
        tags.get("addr:city", ""),
        tags.get("addr:state", ""),
        tags.get("addr:postcode", ""),
    ]
    address = ", ".join(p for p in addr_parts if p)
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lon = el.get("lon") or (el.get("center") or {}).get("lon")
    return {
        "id": f"{el.get('type','node')}/{el.get('id')}",
        "name": name,
        "category": niche,
        "address": address,
        "phone": phone,
        "email": email,
        "website": website,
        "lat": lat,
        "lon": lon,
        "opportunity_score": opportunity_score(tags),
    }


def build_overpass_query(niche: str, keyword: str | None, lat: float, lon: float, limit: int, radius_m: int = 12000) -> str:
    """Query businesses within radius_m of the city centre using nwr
    (node/way/relation in one statement per tag — much lighter than a
    whole-city bounding box with separate node/way statements)."""
    around = f"(around:{radius_m},{lat},{lon})"
    filters = []
    if niche == "Custom":
        kw = (keyword or "").replace('"', "").strip()
        if not kw:
            raise ValueError("A keyword is required for a custom search.")
        filters.append(f'nwr["name"~"{re.escape(kw)}",i]{around};')
    else:
        for key, val in NICHE_TAGS.get(niche, []):
            filters.append(f'nwr["{key}"="{val}"]{around};')
    body = "\n".join(filters)
    # Ask for more than limit because unnamed elements get filtered out.
    return f"[out:json][timeout:25];\n(\n{body}\n);\nout center {limit * 4};"


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "lead-finder"}


@app.get("/api/niches")
def niches():
    return {"niches": NICHES}


@app.post("/api/search")
async def search(req: SearchRequest):
    niche = req.niche.strip()
    if niche != "Custom" and niche not in NICHE_TAGS:
        return {"ok": False, "error": f"Unknown niche '{niche}'.", "leads": [], "meta": {}}
    city = req.city.strip()
    if not city:
        return {"ok": False, "error": "City is required.", "leads": [], "meta": {}}
    query_place = f"{city}, {req.state.upper()}, USA"
    headers = {"User-Agent": USER_AGENT}
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=headers, proxy=PROXY) as client:
            r = await client.get(
                NOMINATIM_URL,
                params={"q": query_place, "format": "json", "limit": 1, "addressdetails": 1},
            )
            r.raise_for_status()
            results = r.json()
    except Exception:
        return {"ok": False, "error": "Location lookup failed. Check your connection and try again.", "leads": [], "meta": {}}
    if not results:
        return {"ok": False, "error": f"City not found: {city}, {req.state.upper()}. Check the spelling and try again.", "leads": [], "meta": {}}
    place = results[0]
    lat, lon = float(place["lat"]), float(place["lon"])
    try:
        ql = build_overpass_query(niche, req.keyword, lat, lon, req.limit)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "leads": [], "meta": {}}

    last_error = None
    data = None
    for url, attempts in OVERPASS_URLS:
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(timeout=22.0, headers=headers, proxy=PROXY) as client:
                    r = await client.post(url, data={"data": ql})
                    r.raise_for_status()
                    data = r.json()
                break
            except Exception as exc:  # retry once, then try mirror
                last_error = exc
                time.sleep(0.5)
        if data is not None:
            break
    if data is None:
        return {"ok": False, "error": "Business data service timed out. Please try again in a moment.", "leads": [], "meta": {}}

    leads, seen = [], set()
    for el in data.get("elements", []):
        lead = normalize_lead(el, niche if niche != "Custom" else (req.keyword or "Custom"))
        if lead and lead["id"] not in seen:
            seen.add(lead["id"])
            leads.append(lead)
    leads.sort(key=lambda x: x["opportunity_score"], reverse=True)
    leads = leads[: req.limit]
    return {
        "ok": True,
        "error": None,
        "leads": leads,
        "meta": {
            "city": place.get("display_name", query_place),
            "count": len(leads),
            "no_website": sum(1 for l in leads if not l["website"]),
            "has_phone": sum(1 for l in leads if l["phone"]),
            "avg_opportunity_score": round(sum(l["opportunity_score"] for l in leads) / len(leads), 1) if leads else 0,
        },
    }


PHONE_RE = re.compile(r"(\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
VIEWPORT_RE = re.compile(r'<meta[^>]+name=["\']viewport["\']', re.I)


@app.post("/api/audit")
async def audit(req: AuditRequest):
    raw = req.url.strip()
    parsed = urlparse(raw if raw.startswith(("http://", "https://")) else "https://" + raw)
    if not parsed.netloc or "." not in parsed.netloc:
        return {"ok": True, "reachable": False, "https": False, "response_time_ms": None,
                "title": "", "has_viewport": False, "has_phone": False, "has_email": False,
                "weakness_score": 100, "error": "That does not look like a valid website address."}
    url = parsed.geturl()
    started = time.time()
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, proxy=PROXY,
                                     headers={"User-Agent": USER_AGENT}) as client:
            r = await client.get(url)
        elapsed = int((time.time() - started) * 1000)
        html = r.text[:500_000]
        reachable = r.status_code < 500
    except Exception:
        return {"ok": True, "reachable": False, "https": parsed.scheme == "https",
                "response_time_ms": None, "title": "", "has_viewport": False,
                "has_phone": False, "has_email": False, "weakness_score": 100,
                "error": "This website could not be reached."}
    if not reachable:
        return {"ok": True, "reachable": False, "https": parsed.scheme == "https",
                "response_time_ms": elapsed, "title": "", "has_viewport": False,
                "has_phone": False, "has_email": False, "weakness_score": 100,
                "error": "This website returned a server error."}
    is_https = (str(r.url).startswith("https://"))
    title_m = TITLE_RE.search(html)
    title = re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else ""
    has_viewport = bool(VIEWPORT_RE.search(html))
    has_phone = bool(PHONE_RE.search(html))
    has_email = bool(EMAIL_RE.search(html))
    score = 0
    if not is_https:
        score += 25
    if not has_viewport:
        score += 15
    if not has_phone:
        score += 10
    if not has_email:
        score += 10
    return {"ok": True, "reachable": True, "https": is_https, "response_time_ms": elapsed,
            "title": title, "has_viewport": has_viewport, "has_phone": has_phone,
            "has_email": has_email, "weakness_score": score, "error": None}
