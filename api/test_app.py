from index import (opportunity_score, normalize_lead, normalize_nominatim,
                   build_overpass_query, find_duplicate, NICHE_TAGS, NOMINATIM_TERMS)

def test_score_no_contact_at_all():
    assert opportunity_score({}) == 100  # 50+20+15+15

def test_score_complete_listing():
    tags = {"website": "https://x.com", "phone": "123", "email": "a@b.com", "opening_hours": "Mo-Fr"}
    assert opportunity_score(tags) == 0

def test_score_website_only():
    assert opportunity_score({"website": "https://x.com"}) == 50  # 20+15+15

def test_score_contact_prefix_variants():
    tags = {"contact:website": "x.com", "contact:phone": "1", "contact:email": "a@b.com", "opening_hours": "24/7"}
    assert opportunity_score(tags) == 0

def test_normalize_adds_https_and_address():
    el = {"type": "node", "id": 1, "lat": 32.7, "lon": -97.3,
          "tags": {"name": "Joe's Plumbing", "website": "joes.com", "phone": "817-555-0100",
                   "addr:housenumber": "100", "addr:street": "Main St", "addr:city": "Fort Worth",
                   "addr:state": "TX", "addr:postcode": "76102"}}
    lead = normalize_lead(el, "Plumber")
    assert lead["website"] == "https://joes.com"
    assert lead["address"] == "100 Main St, Fort Worth, TX, 76102"
    assert lead["opportunity_score"] == 30  # no email (15) + no hours (15)

def test_normalize_skips_unnamed():
    assert normalize_lead({"type": "node", "id": 2, "tags": {}}, "Plumber") is None

def test_normalize_way_center():
    el = {"type": "way", "id": 3, "center": {"lat": 1.0, "lon": 2.0}, "tags": {"name": "Cafe A"}}
    lead = normalize_lead(el, "Cafe")
    assert lead["lat"] == 1.0 and lead["lon"] == 2.0

def test_at_least_10_niches():
    assert len(NICHE_TAGS) >= 10

def test_query_contains_radius_and_tags():
    q = build_overpass_query("Plumber", None, 32.75, -97.33, 25)
    assert "craft" in q and "plumber" in q and "around:8000,32.75,-97.33" in q
    assert "node[" in q and "nwr" not in q  # node-only fallback query

def test_trades_not_served_by_nominatim():
    # Nominatim does not index craft= trades (measured live: 0 results).
    for trade in ("Plumber", "Electrician", "HVAC"):
        assert trade not in NOMINATIM_TERMS
    assert "Restaurant" in NOMINATIM_TERMS

def test_normalize_nominatim_maps_extratags_and_address():
    item = {"osm_type": "node", "osm_id": 7, "lat": "32.7", "lon": "-97.3",
            "name": "Reata Restaurant",
            "extratags": {"website": "reata.net", "phone": "817-555-0100"},
            "address": {"house_number": "310", "road": "Houston St",
                        "city": "Fort Worth", "state": "Texas", "postcode": "76102"}}
    lead = normalize_nominatim(item, "Restaurant")
    assert lead["lat"] == 32.7 and isinstance(lead["lat"], float)  # strings converted
    assert lead["website"] == "https://reata.net"
    assert lead["phone"] == "817-555-0100"
    assert lead["address"] == "310 Houston St, Fort Worth, Texas, 76102"
    assert lead["opportunity_score"] == 30  # no email (15) + no hours (15)

def test_normalize_nominatim_skips_unnamed():
    assert normalize_nominatim({"osm_type": "node", "osm_id": 8, "name": ""}, "Cafe") is None

def test_find_duplicate_similar_name_nearby():
    a = {"name": "Reata Restaurant", "lat": 32.7548, "lon": -97.3327}
    b = {"name": "Reata", "lat": 32.7549, "lon": -97.3326}
    far = {"name": "Reata", "lat": 33.1000, "lon": -97.1000}
    assert find_duplicate([a], b) == 0
    assert find_duplicate([a], far) is None

def test_custom_query_requires_keyword():
    import pytest
    with pytest.raises(ValueError):
        build_overpass_query("Custom", "", 0, 0, 10)
