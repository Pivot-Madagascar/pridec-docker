"""tests/tools/record_fixtures.py, offline: record through the proxy from a mock "instance" and
check that replaying the result gives the libraries the same answers."""
import json
from pathlib import Path

import pytest

from helpers.mock_api import MockAPI
from tools.record_fixtures import Shrinker, route_key, shrink_body, write_fixtures

SEED = Path(__file__).resolve().parents[1] / "fixtures" / "mock_api" / "dhis2"


def analytics(rows, cols=("dx", "ou", "pe", "value")):
    return {"headers": [{"name": c} for c in cols], "rows": rows,
            "metaData": {"items": {"OU1": {"name": "Real place name"}}}}


def test_analytics_keeps_same_orgunits_and_drops_metadata():
    s = Shrinker(keep=2, scramble=False)
    first = s.analytics(analytics([["d", ou, "202501", "1"] for ou in ["C", "A", "B"]]))
    assert [r[1] for r in first["rows"]] == ["A", "B"]
    assert "metaData" not in first
    second = s.analytics(analytics([["d", ou, "202501", "1"] for ou in ["B", "C", "D"]]))
    assert [r[1] for r in second["rows"]] == ["B"]  # same orgUnit set across responses


def test_scramble_changes_numbers_only():
    s = Shrinker(keep=5, scramble=True)
    rows = [["d", "A", "202501", "100", "100", "x"]]
    out = s.analytics(analytics(rows, ("dx", "ou", "pe", "value", "numerator", "other")))["rows"][0]
    assert out[:3] == ["d", "A", "202501"] and out[5] == "x"
    assert 50 <= float(out[3]) <= 150 and 50 <= float(out[4]) <= 150
    assert out[3].isdigit()  # integers stay integers
    assert (Shrinker(seed=1).analytics(analytics([["d", "A", "1", "100"]]))
            == Shrinker(seed=1).analytics(analytics([["d", "A", "1", "100"]])))


def test_geojson_keeps_polygons_and_a_non_polygon():
    s = Shrinker(keep=1, scramble=False)
    poly = {"type": "Polygon", "coordinates": []}
    data = {"features": [{"id": "B", "geometry": poly}, {"id": "A", "geometry": poly},
                         {"id": "N", "geometry": None}]}
    assert [f["id"] for f in s.geojson(data)["features"]] == ["A", "N"]


def test_emails_scrubbed():
    body = shrink_body("/api/33/userGroups", b'{"email": "jane.doe@pivotworks.org"}', Shrinker())
    assert body == b'{"email": "user@example.org"}'


@pytest.mark.parametrize("path, query, match", [
    ("/api/analytics.json", {"dimension": ["dx:AAA;BBB", "ou:X"]}, {"dimension": "dx:AAA"}),
    ("/api/dataElements", {"filter": ["code:like:pridec_climate"]},
     {"filter": "code:like:pridec_climate"}),
    ("/api/organisationUnits.geojson", {"parent": ["X"]}, {}),
])
def test_route_key(path, query, match):
    assert route_key("GET", path, query)[0] == match


def test_record_then_replay_gives_same_library_results(tmp_path):
    from pivot_dhis_tools import pridec_fetch_climate
    from pridec_gee import get_dhis_geojson

    def fetch(url):
        return (pridec_fetch_climate(dhis_url=url, ou_level="5", ou_parent="ROOT0000001",
                                     token="t", past_years=1),
                get_dhis_geojson(parent_ou="ROOT0000001", ou_level="5", dhis_url=url,
                                 dhis_token="t"))

    upstream = MockAPI(SEED).start()
    proxy = MockAPI(upstream=upstream.url).start()
    try:
        direct = fetch(upstream.url)
        via_proxy = fetch(proxy.url)
        log = proxy.requests
    finally:
        proxy.stop()
        upstream.stop()
    assert via_proxy == direct
    assert all(r["authorization"] == "ApiToken t" for r in log)

    spec = write_fixtures(log, tmp_path, Shrinker(keep=10, scramble=False),
                          recorded_with={"PARENT_OU": "ROOT0000001"})
    assert spec["_recorded_with"] == {"PARENT_OU": "ROOT0000001"}
    assert "d2pat" not in "".join(f.read_text() for f in tmp_path.iterdir())

    replay = MockAPI(tmp_path).start()
    try:
        assert fetch(replay.url) == direct
    finally:
        replay.stop()


def test_unrecorded_routes_are_kept(tmp_path):
    (tmp_path / "routes.json").write_text(json.dumps({"routes": [
        {"method": "POST", "path": "/api/33/resourceTables/analytics", "body": "keep.json"},
        {"method": "GET", "path": "/api/analytics.json", "body": "stale.json"}]}))
    (tmp_path / "keep.json").write_text("{}")
    (tmp_path / "stale.json").write_text("{}")
    log = [{"method": "GET", "path": "/api/analytics.json", "query": {"dimension": ["dx:A"]},
            "status": 200, "response": json.dumps(analytics([])).encode()}]
    spec = write_fixtures(log, tmp_path, Shrinker())
    assert {r["body"] for r in spec["routes"]} == {"keep.json", "GET_api_analytics.json__A.json"}
    assert not (tmp_path / "stale.json").exists()
