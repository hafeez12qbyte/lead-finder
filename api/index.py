"""
Lead Finder — FastAPI backend
Data sources (all free, no API key):
  - OpenStreetMap Nominatim: geocode a US city, AND — for amenity/shop-type
    niches — a fast POI search (extratags carry website/phone for many
    results; measured ~2-4s vs 60-90s for Overpass). Nominatim does not
    index craft= trades, so it returns nothing for plumbers etc.
  - OpenStreetMap Overpass API: node-only fallback — the only free source
    that finds craft= trades (plumber/electrician/HVAC). Mirrors are raced
    in parallel under a strict time budget because Overpass is often slow
    or overloaded; when it is down the search returns a plain-English
    timeout message instead of crashing.
  Hard budget: a single /api/search never exceeds ~45s end to end, safely
  inside Vercel's 60s serverless cap. Geocodes and identical searches are
  cached in memory per warm instance.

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
import asyncio
import os
import re
import time
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

USER_AGENT = "LeadFinder/1.0 (lead-finder.vercel.app; small-business lead tool)"
# Respect a standard HTTPS proxy from the environment when one is set
# (some networks/VMs require it); on a normal home/office machine this is
# unset and httpx connects directly. Passed explicitly because httpx's
# automatic env parsing can fail on unusual NO_PROXY entries.
PROXY = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or None
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Public Overpass mirrors, raced in parallel (first valid JSON wins).
# Mirrors can return an HTML error page with HTTP 200; a failed JSON
# parse is treated as an error for that mirror.
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.nchc.org.tw/api/interpreter",
]
SEARCH_BUDGET_S = 45.0        # hard cap for one /api/search, end to end
OVERPASS_TIMEOUT_S = 16.0     # per-mirror request timeout in the race
GEOCODE_CACHE: dict[str, dict] = {}
SEARCH_CACHE: dict[str, tuple[float, dict]] = {}
SEARCH_CACHE_TTL_S = 600.0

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

# Niches Nominatim's POI search can serve (amenity/shop/tourism/leisure
# classes). The trades (Plumber, Electrician, HVAC) are deliberately NOT
# here: Nominatim does not index craft= tags (measured: 0 plumber results
# in Fort Worth), so trades go straight to the Overpass fallback.
NOMINATIM_TERMS: dict[str, str] = {
    "Restaurant": "restaurant",
    "Cafe": "cafe",
    "Bakery": "bakery",
    "Hotel": "hotel",
    "Gym": "gym",
    "Hair Salon": "hair salon",
    "Dentist": "dentist",
    "Lawyer": "lawyer",
    "Auto Repair": "auto repair",
}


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


def build_overpass_query(niche: str, keyword: str | None, lat: float, lon: float, limit: int, radius_m: int = 8000) -> str:
    """Node-only query within radius_m of the city centre. Nodes only
    (no ways/relations) is dramatically lighter for Overpass than the old
    nwr query; it misses businesses mapped only as building outlines,
    which is the accepted cost of answering inside the time budget."""
    around = f"(around:{radius_m},{lat},{lon})"
    filters = []
    if niche == "Custom":
        kw = (keyword or "").replace('"', "").strip()
        if not kw:
            raise ValueError("A keyword is required for a custom search.")
        filters.append(f'node["name"~"{re.escape(kw)}",i]{around};')
    else:
        for key, val in NICHE_TAGS.get(niche, []):
            filters.append(f'node["{key}"="{val}"]{around};')
    body = "\n".join(filters)
    # Ask for more than limit because unnamed elements get filtered out.
    return f"[out:json][timeout:15];\n(\n{body}\n);\nout tags {limit * 4};"


def normalize_nominatim(item: dict, niche: str) -> dict | None:
    """Map a Nominatim POI result (extratags + addressdetails) into the
    same lead schema as normalize_lead, reusing its scoring exactly."""
    name = item.get("name") or ""
    if not name:
        return None
    extra = item.get("extratags") or {}
    addr = item.get("address") or {}
    tags = {
        "name": name,
        "website": extra.get("website") or extra.get("contact:website") or "",
        "phone": extra.get("phone") or extra.get("contact:phone") or "",
        "email": extra.get("email") or extra.get("contact:email") or "",
        "opening_hours": extra.get("opening_hours") or "",
        "addr:housenumber": addr.get("house_number", ""),
        "addr:street": addr.get("road", ""),
        "addr:city": addr.get("city") or addr.get("town") or addr.get("village") or "",
        "addr:state": addr.get("state", ""),
        "addr:postcode": addr.get("postcode", ""),
    }
    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    el = {
        "type": item.get("osm_type", "node"),
        "id": item.get("osm_id"),
        "lat": _f(item.get("lat")),   # Nominatim returns lat/lon as strings
        "lon": _f(item.get("lon")),
        "tags": tags,
    }
    return normalize_lead(el, niche)


_GENERIC_NAME_WORDS = {"restaurant", "cafe", "bakery", "hotel", "gym",
                       "salon", "bar", "grill", "kitchen", "the"}


def _norm_name(name: str) -> str:
    words = re.sub(r"[^a-z0-9 ]", "", name.lower()).split()
    while words and words[-1] in _GENERIC_NAME_WORDS:
        words.pop()
    return " ".join(words)


def _contact_richness(lead: dict) -> int:
    return sum(1 for k in ("phone", "website", "email") if lead.get(k))


def find_duplicate(leads: list[dict], lead: dict) -> int | None:
    """OSM often maps one business twice (a node + a building outline, or
    'Reata' vs 'Reata Restaurant' ~20m apart). Treat same/similar name
    within ~400m as the same business."""
    if lead["lat"] is None or lead["lon"] is None:
        return None
    key = _norm_name(lead["name"])
    for i, other in enumerate(leads):
        if other["lat"] is None or other["lon"] is None:
            continue
        if abs(other["lat"] - lead["lat"]) > 0.004 or abs(other["lon"] - lead["lon"]) > 0.004:
            continue
        okey = _norm_name(other["name"])
        if key and okey and (key == okey or key.startswith(okey) or okey.startswith(key)):
            return i
    return None


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "lead-finder"}


@app.get("/api/niches")
def niches():
    return {"niches": NICHES}


async def _geocode(client: httpx.AsyncClient, query_place: str) -> dict | None:
    if query_place in GEOCODE_CACHE:
        return GEOCODE_CACHE[query_place]
    r = await client.get(
        NOMINATIM_URL,
        params={"q": query_place, "format": "json", "limit": 1, "addressdetails": 1},
    )
    r.raise_for_status()
    results = r.json()
    if not results:
        return None
    GEOCODE_CACHE[query_place] = results[0]
    return results[0]


async def _nominatim_poi(client: httpx.AsyncClient, term: str, city: str, state: str,
                         place: dict, limit: int) -> list[dict]:
    """Fast POI search. The viewbox (city bounding box, widened a little)
    plus bounded=1 keeps results local; measured 2-4s for restaurants."""
    params = {
        "q": f"{term} in {city}, {state}",
        "format": "json",
        "limit": max(limit * 2, 50),
        "addressdetails": 1,
        "extratags": 1,
        "dedupe": 1,
    }
    bb = place.get("boundingbox")
    if bb and len(bb) == 4:
        s, n, w, e = (float(x) for x in bb)
        pad_lat, pad_lon = (n - s) * 0.25, (e - w) * 0.25
        params["viewbox"] = f"{w - pad_lon},{n + pad_lat},{e + pad_lon},{s - pad_lat}"
        params["bounded"] = 1
    r = await client.get(NOMINATIM_URL, params=params)
    r.raise_for_status()
    return r.json()


async def _overpass_race(ql: str, budget_s: float) -> dict | None:
    """Race all Overpass mirrors in parallel; first valid JSON wins.
    Returns None if every mirror fails or the budget runs out."""
    headers = {"User-Agent": USER_AGENT}
    timeout = max(1.0, min(OVERPASS_TIMEOUT_S, budget_s))

    async def fetch(url: str) -> dict:
        async with httpx.AsyncClient(timeout=timeout, headers=headers, proxy=PROXY) as c:
            r = await c.post(url, data={"data": ql})
            r.raise_for_status()
            return r.json()  # HTML error pages raise here -> mirror loses

    tasks = [asyncio.ensure_future(fetch(u)) for u in OVERPASS_URLS]
    try:
        pending = set(tasks)
        while pending:
            done, pending = await asyncio.wait(
                pending, timeout=budget_s, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                break
            for t in done:
                if t.exception() is None:
                    return t.result()
        return None
    finally:
        for t in tasks:
            t.cancel()


@app.post("/api/search")
async def search(req: SearchRequest):
    started = time.monotonic()

    def remaining() -> float:
        return SEARCH_BUDGET_S - (time.monotonic() - started)

    niche = req.niche.strip()
    if niche != "Custom" and niche not in NICHE_TAGS:
        return {"ok": False, "error": f"Unknown niche '{niche}'.", "leads": [], "meta": {}}
    city = req.city.strip()
    if not city:
        return {"ok": False, "error": "City is required.", "leads": [], "meta": {}}
    state = req.state.upper()
    label = niche if niche != "Custom" else (req.keyword or "Custom")
    cache_key = f"{niche}|{(req.keyword or '').lower()}|{city.lower()}|{state}|{req.limit}"
    cached = SEARCH_CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] < SEARCH_CACHE_TTL_S:
        return cached[1]

    query_place = f"{city}, {state}, USA"
    headers = {"User-Agent": USER_AGENT}
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=headers, proxy=PROXY) as client:
            place = await _geocode(client, query_place)
    except Exception:
        return {"ok": False, "error": "Location lookup failed. Check your connection and try again.", "leads": [], "meta": {}}
    if not place:
        return {"ok": False, "error": f"City not found: {city}, {state}. Check the spelling and try again.", "leads": [], "meta": {}}
    lat, lon = float(place["lat"]), float(place["lon"])

    leads, seen = [], set()

    def add_lead(lead: dict | None):
        if not lead or lead["id"] in seen:
            return
        dup = find_duplicate(leads, lead)
        if dup is not None:
            # Keep whichever copy carries more contact details.
            if _contact_richness(lead) > _contact_richness(leads[dup]):
                seen.discard(leads[dup]["id"])
                leads[dup] = lead
                seen.add(lead["id"])
            return
        seen.add(lead["id"])
        leads.append(lead)

    # Primary path: Nominatim POI search (amenity/shop niches + Custom).
    term = NOMINATIM_TERMS.get(niche)
    if niche == "Custom" and (req.keyword or "").strip():
        term = req.keyword.strip()
    source_failed = False
    if term:
        try:
            async with httpx.AsyncClient(timeout=15.0, headers=headers, proxy=PROXY) as client:
                items = await _nominatim_poi(client, term, city, state, place, req.limit)
            for item in items:
                add_lead(normalize_nominatim(item, label))
        except Exception:
            source_failed = True  # fall through to Overpass

    # Fallback/supplement: Overpass node-only race. Runs for trades
    # (their only source) and whenever Nominatim returned too few.
    if len(leads) < req.limit and remaining() > 5:
        try:
            ql = build_overpass_query(niche, req.keyword, lat, lon, req.limit)
        except ValueError as exc:
            if not leads:
                return {"ok": False, "error": str(exc), "leads": [], "meta": {}}
            ql = None
        if ql:
            data = await _overpass_race(ql, remaining() - 2)
            if data:
                for el in data.get("elements", []):
                    add_lead(normalize_lead(el, label))
            else:
                source_failed = True

    if not leads and source_failed:
        # Every source we tried is down/slow: graceful message, no crash.
        return {"ok": False, "error": "Business data service timed out. Please try again in a moment.", "leads": [], "meta": {}}

    leads.sort(key=lambda x: x["opportunity_score"], reverse=True)
    leads = leads[: req.limit]
    response = {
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
    SEARCH_CACHE[cache_key] = (time.monotonic(), response)
    return response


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
