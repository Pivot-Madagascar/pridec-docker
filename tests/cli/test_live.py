"""One live run of every CLI task, against the instances in .env.testcli. Needs --live.

The tests run in file order and share one work dir, following the monthly workflow
(tests/cli/manual_end2end.sh): fetch -> validate -> forecast -> alerts -> post, then the
instance-maintenance tasks. A step whose input an earlier step failed to produce is skipped,
not failed, so one real failure is not reported a dozen times.

They WRITE to DHIS2 unless DRYRUN=true in the env file, so the live_env fixture refuses any
DHIS_URL that is not localhost. The Pivot instance (PIVOT_URL) is only read from.
"""
import json
import shutil
from datetime import date
from pathlib import Path

import pytest
import requests

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]
LONG = 3600  # forecast and build_analytics can take 10-15+ minutes


def ok(proc):
    assert proc.returncode == 0, (proc.stdout[-4000:] + "\n" + proc.stderr[-4000:])
    return proc


def require(run_live, *files):
    missing = [f for f in files if not (run_live.workdir / f).exists()]
    if missing:
        pytest.skip(f"needs {missing} from an earlier step")


def require_env(live_env, *names):
    missing = [n for n in names if not live_env.get(n)]
    if missing:
        pytest.skip(f"set {missing} in the env file to run this test")


def load(run_live, path):
    return json.loads((run_live.workdir / path).read_text())


# --- monthly forecast workflow ----------------------------------------------------------------

def test_fetch_geojson(run_live):
    ok(run_live("etl", "fetch_geojson"))
    features = load(run_live, "input/orgUnit_poly.geojson")["features"]
    assert features and all(f["properties"]["orgUnit"] for f in features)


def test_fetch_climate(run_live):
    ok(run_live("etl", "fetch_climate", timeout=LONG))
    values = load(run_live, "input/climate_data.json")["dataValues"]
    assert values
    assert all(v["dataElement"].startswith("pridec_climate") for v in values)


def test_fetch_disease(run_live, live_env):
    ok(run_live("etl", "fetch_disease", timeout=LONG))
    values = load(run_live, "input/disease_data.json")["dataValues"]
    assert values
    assert {v["dataElement"] for v in values} == {live_env["DISEASE_CODE"]}


def test_validate_inputs(run_live, live_env):
    require(run_live, "input/orgUnit_poly.geojson", "input/climate_data.json",
            "input/disease_data.json")
    for var, name in [("TEST_FORECAST_CONFIG", "config.json"),
                      ("TEST_EXTERNAL_DATA", "external_data.csv")]:
        require_env(live_env, var)
        shutil.copy(ROOT / live_env[var], run_live.workdir / "input" / name)
    ok(run_live("etl", "validate_inputs"))
    for f in ["config_valid.json", "input_valid.json", "polygon_valid.geojson"]:
        assert (run_live.workdir / "input" / f).exists(), f


def test_forecast(run_live):
    require(run_live, "input/config_valid.json", "input/input_valid.json",
            "input/polygon_valid.geojson")
    ok(run_live("forecast", "forecast", timeout=LONG))
    assert load(run_live, "output/forecast.json")


def test_calc_orgUnit_alerts(run_live, live_env):
    require(run_live, "input/disease_data.json", "output/forecast.json")
    require_env(live_env, "ALERT_NAME")
    ok(run_live("etl", "calc_orgUnit_alerts"))
    alerts = load(run_live, "output/alerts.json")["dataValues"]
    assert [a["dataElement"] for a in alerts] == [f"pridec_alert_{live_env['ALERT_NAME']}"]


def test_post_forecast(run_live):
    require(run_live, "output/forecast.json")
    proc = ok(run_live("etl", "post_forecast", timeout=LONG))
    assert "dataElements imported" in proc.stderr


# --- instance maintenance ---------------------------------------------------------------------

def test_calc_CSB_alerts(run_live):
    ok(run_live("etl", "calc_CSB_alerts"))


def test_build_analytics(run_live):
    proc = ok(run_live("etl", "build_analytics", timeout=LONG))
    assert "Analytics table build completed" in proc.stderr


def test_update_key(run_live, live_env):
    ok(run_live("etl", "update_key"))
    resp = requests.get(f"{live_env['DHIS_URL'].rstrip('/')}/api/33/dataStore/pridec/pridec_update",
                        headers={"Authorization": f"ApiToken {live_env['DHIS_TOKEN']}"}, timeout=60)
    resp.raise_for_status()
    assert f"_updated_{date.today():%Y-%m-%d}" in resp.text


@pytest.mark.parametrize("task", ["import_pivot_com", "import_pivot_csb"])
def test_import_pivot(run_live, live_env, task):
    require_env(live_env, "PIVOT_URL", "PIVOT_TOKEN")
    proc = ok(run_live("etl", task, timeout=LONG))
    assert "Failed to import" not in proc.stderr
    # elements that fail the value check are skipped (no terminal to approve them): report, not fail
    skipped = [line for line in proc.stderr.splitlines() if "Skipping import" in line]
    if skipped:
        print("\n".join(skipped))


def test_import_gee(run_live, live_env):
    require_env(live_env, "GEE_SERVICE_ACCOUNT")
    if not run_live.has_gee_key:
        pytest.skip("no GEE key file: set GEE_KEY_FILE or put .gee-private-key.json in the repo")
    proc = ok(run_live("etl", "import_gee", timeout=LONG))
    assert "Failed Import" not in proc.stderr
