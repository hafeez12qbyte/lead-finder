from index import opportunity_score, normalize_lead, build_overpass_query, NICHE_TAGS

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
    assert "craft" in q and "plumber" in q and "around:12000,32.75,-97.33" in q

def test_custom_query_requires_keyword():
    import pytest
    with pytest.raises(ValueError):
        build_overpass_query("Custom", "", 0, 0, 10)
