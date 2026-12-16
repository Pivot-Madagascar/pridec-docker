"""ETL tasks run as a user runs them, `docker compose run etl <task>`, against mock DHIS2/Pivot
servers (tests/fixtures/mock_api). Needs --docker.

These check what the in-process tests cannot: that compose passes the environment into the
container, that the real pivot_dhis_tools/pridec_gee code in the image talks to DHIS2 as
expected (endpoints, credentials, dry-run flag), and what a user sees when something fails.

Expected values are computed from the fixture files, or the test supplies its own responses where
the result depends on the values, so re-recording fixtures keeps these valid.
"""
import json
from pathlib import Path

import pytest

from helpers.mock_api import MockAPI
from helpers.tasks import FULL_ENV, TASKS

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[3]
DHIS_FIXTURES = ROOT / "tests" / "fixtures" / "mock_api" / "dhis2"
TEST_INPUTS = ROOT / "assets" / "test" / "inputs"
TOKEN_HEADER = "ApiToken d2pat_mock"
# the settings the DHIS2 fixtures were recorded with (the mock only knows those orgUnits/codes)
ENV = json.loads((DHIS_FIXTURES / "routes.json").read_text())["_recorded_with"]
_FIXTURE_SERVER = MockAPI(DHIS_FIXTURES)  # not started: used only to look up fixture bodies


def fixture_json(method, path, **query):
    """The body the mock returns for a request, e.g. fixture_json("GET", "/api/x", filter="a")."""
    route = _FIXTURE_SERVER._resolve(method, path, {k: [v] for k, v in query.items()})
    assert route is not None, f"no fixture route for {method} {path} {query}"
    return json.loads(route.body)


def analytics_rows(dx):
    return fixture_json("GET", "/api/analytics.json", dimension=f"dx:{dx}")["rows"]


def analytics_body(columns, rows):
    """An analytics.json response body; every value is a string, as DHIS2 returns them."""
    return {"headers": [{"name": c} for c in columns], "rows": [[str(v) for v in r] for r in rows]}


def assert_all_authenticated(mock, header=TOKEN_HEADER):
    assert mock.requests, "task made no requests"
    assert {r["authorization"] for r in mock.requests} == {header}


def dry_run_flags(mock):
    return [r["query"]["dryRun"][0] for r in mock.requests
            if r["method"] == "POST" and r["path"] == "/api/dataValueSets"]


# --- fetch tasks (read only) ------------------------------------------------------------------

@pytest.mark.parametrize("dryrun", ["true", "false"])
def test_fetch_geojson(run_task, mock_dhis2, dryrun):
    proc = run_task("etl", "fetch_geojson", env={**ENV, "DRYRUN": dryrun})
    assert proc.returncode == 0, proc.stderr

    out = json.loads((run_task.workdir / "input/orgUnit_poly.geojson").read_text())
    fixture = fixture_json("GET", "/api/organisationUnits.geojson")["features"]
    polygons = [f["id"] for f in fixture
                if (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")]
    assert [f["properties"]["orgUnit"] for f in out["features"]] == polygons

    assert [(r["method"], r["path"]) for r in mock_dhis2.requests] == [
        ("GET", "/api/organisationUnits.geojson")]
    assert mock_dhis2.requests[0]["query"]["parent"] == [ENV["PARENT_OU"]]
    assert mock_dhis2.requests[0]["query"]["level"] == [ENV["OU_LEVEL"]]
    assert_all_authenticated(mock_dhis2)


def test_fetch_climate(run_task, mock_dhis2):
    proc = run_task("etl", "fetch_climate", env=ENV)
    assert proc.returncode == 0, proc.stderr

    elements = fixture_json("GET", "/api/dataElements",
                            filter="code:like:pridec_climate")["dataElements"]
    out = json.loads((run_task.workdir / "input/climate_data.json").read_text())["dataValues"]
    assert len(out) == sum(len(analytics_rows(e["id"])) for e in elements)
    # an element can exist in DHIS2 without having any data yet
    with_data = {e["code"] for e in elements if analytics_rows(e["id"])}
    assert with_data, "no climate data in the fixtures"
    assert {r["dataElement"] for r in out} == with_data

    analytics = [r for r in mock_dhis2.requests if r["path"] == "/api/analytics.json"]
    assert len(analytics) == len(elements)
    for r in analytics:
        assert f"ou:LEVEL-{ENV['OU_LEVEL']};{ENV['PARENT_OU']}" in r["query"]["dimension"]
    assert not mock_dhis2.writes()
    assert_all_authenticated(mock_dhis2)


def test_fetch_disease(run_task, mock_dhis2):
    proc = run_task("etl", "fetch_disease", env=ENV)
    assert proc.returncode == 0, proc.stderr

    out = json.loads((run_task.workdir / "input/disease_data.json").read_text())["dataValues"]
    uid = fixture_json("GET", "/api/dataElements",
                       filter=f"code:like:{ENV['DISEASE_CODE']}")["dataElements"][0]["id"]
    assert len(out) == len(analytics_rows(uid))
    assert {r["dataElement"] for r in out} == {ENV["DISEASE_CODE"]}
    lookup = mock_dhis2.requests[0]
    assert lookup["query"]["filter"] == [f"code:like:{ENV['DISEASE_CODE']}"]
    assert not mock_dhis2.writes()


# --- tasks that write to DHIS2 ----------------------------------------------------------------

FORECAST = {"dataValues": [{"dataElement": "pridec_forecast_CSBMalariaAvg",
                            "orgUnit": "OU000000001", "period": "202607", "value": 3.5}]}


@pytest.mark.parametrize("dryrun, flag", [(None, "true"), ("true", "true"), ("false", "false")])
def test_post_forecast_dryrun_reaches_dhis2(run_task, mock_dhis2, dryrun, flag):
    (run_task.workdir / "output/forecast.json").write_text(json.dumps(FORECAST))
    env = {} if dryrun is None else {"DRYRUN": dryrun}
    proc = run_task("etl", "post_forecast", env=env)
    assert proc.returncode == 0, proc.stderr
    assert dry_run_flags(mock_dhis2) == [flag]
    assert mock_dhis2.writes()[0]["body"] == FORECAST
    assert_all_authenticated(mock_dhis2)


def test_post_forecast_with_alerts(run_task, mock_dhis2):
    alerts = {"dataValues": [{"dataElement": "pridec_alert_X", "orgUnit": "ROOT0000001",
                              "period": "202607", "value": 1}]}
    (run_task.workdir / "output/forecast.json").write_text(json.dumps(FORECAST))
    (run_task.workdir / "output/alerts.json").write_text(json.dumps(alerts))
    proc = run_task("etl", "post_forecast")
    assert proc.returncode == 0, proc.stderr
    assert [r["body"] for r in mock_dhis2.writes()] == [FORECAST, alerts]


def test_post_forecast_without_forecast(run_task, mock_dhis2):
    proc = run_task("etl", "post_forecast")
    assert proc.returncode == 1
    assert "output/forecast.json' was not found" in proc.stderr
    assert mock_dhis2.requests == []


def test_calc_CSB_alerts(run_task, mock_dhis2):
    # own data: a disease without forecasts gets no alert, so recorded data may not cover all three
    cols = ["dx", "ou", "pe", "value"]
    ous = ["OU1", "OU2", "OU3"]
    hist = {"fxlyV7TBKHn": 10, "nlqM0kFSov2": 10, "PVomHTNt4FR": 10}  # malaria, diarrhea, respinf
    forecast = {"Kho6sN2pCZP": [20, 20, 5], "IqGEQ8eMi9H": [20, 5, 5], "xSg8GomKjHJ": [5, 5, 5]}
    mock_dhis2.add_route("GET", "/api/analytics.json", match={"dimension": "dx:fxlyV7TBKHn"},
                         body=analytics_body(cols, [(dx, ou, "202501", v)
                                                    for dx, v in hist.items() for ou in ous]))
    mock_dhis2.add_route("GET", "/api/analytics.json", match={"dimension": "dx:Kho6sN2pCZP"},
                         body=analytics_body(cols, [(dx, ou, "202601", v)
                                                    for dx, vals in forecast.items()
                                                    for ou, v in zip(ous, vals)]))
    proc = run_task("etl", "calc_CSB_alerts")
    assert proc.returncode == 0, proc.stderr
    assert dry_run_flags(mock_dhis2) == ["true"]
    posted = mock_dhis2.writes()[0]["body"]["dataValues"]
    # number of CSBs whose forecast is above their historical mean
    assert {v["dataElement"]: v["value"] for v in posted} == {
        "pridec_alert_CSBMalariaVigilance": 2, "pridec_alert_CSBDiarrheaVigilance": 1,
        "pridec_alert_CSBRespinfVigilance": 0}
    assert_all_authenticated(mock_dhis2)


def test_update_key(run_task, mock_dhis2):
    proc = run_task("etl", "update_key", env={"DRYRUN": "false"})
    assert proc.returncode == 0, proc.stderr
    puts = [r for r in mock_dhis2.requests if r["method"] == "PUT"]
    assert [r["path"] for r in puts] == ["/api/33/dataStore/pridec/pridec_update"]
    assert "_updated_" in puts[0]["body"]
    assert_all_authenticated(mock_dhis2)


@pytest.mark.xfail(strict=True, reason="pivot_dhis_tools.update_dataStoreKey ignores dryRun and "
                                       "always sends the PUT (fix belongs in pivot_dhis_tools)")
def test_update_key_dryrun_writes_nothing(run_task, mock_dhis2):
    proc = run_task("etl", "update_key", env={"DRYRUN": "true"})
    assert proc.returncode == 0, proc.stderr
    assert mock_dhis2.writes() == []


def test_build_analytics_waits_for_completion(run_task, mock_dhis2):
    # launch_analytics polls every 30 s, so this test takes ~30 s
    proc = run_task("etl", "build_analytics")
    assert proc.returncode == 0, proc.stderr
    assert [(r["method"], r["path"]) for r in mock_dhis2.requests] == [
        ("POST", "/api/33/resourceTables/analytics"),
        ("GET", "/api/system/tasks/ANALYTICS_TABLE/mockjob0001")]
    assert "Analytics table build completed" in proc.stderr


# the library's highest accepted value: cases per fokontany (COM) or CSB, per month
IMPORT_LIMIT = {"import_pivot_com": 100, "import_pivot_csb": 500}


@pytest.mark.parametrize("stdin, malaria_posted, outcome", [
    ("y\n", True, "Continuing to post {} despite failed check"),
    ("n\n", False, "Skipping import of {}: failed the value check and not approved at the prompt"),
    (None, False, "Skipping import of {}: failed the value check and no interactive terminal"),
], ids=["yes", "no", "no_input"])
@pytest.mark.parametrize("task", ["import_pivot_com", "import_pivot_csb"])
def test_import_pivot(run_task, mock_dhis2, mock_pivot, task, stdin, malaria_posted, outcome):
    """A value above the limit is flagged, and that element is posted only if the user agrees."""
    over_limit = IMPORT_LIMIT[task] + 1
    # own data, so that only malaria is above the limit: {first dx of each request: value}
    values = {"import_pivot_com": {"lq38tLcfEi7": 200,  # all consultations, not imported
                                   "vduU8d1GZbW": over_limit, "hJ5pa6wO4nJ": 5, "DjsQEzPDAoN": 5},
              "import_pivot_csb": {"NU6LJrW5OtP": over_limit, "eHrqdPNZW6m": 5, "uw5yUgtSYfQ": 5},
              }[task]
    for dx, value in values.items():
        mock_pivot.add_route("GET", "/api/analytics.json", match={"dimension": f"dx:{dx}"},
                             body=analytics_body(["dx", "ou", "pe", "value"],
                                                 [(dx, "OU1", "202601", value)]))
    env = {"PIVOT_URL": mock_pivot.url, "PIVOT_TOKEN": "d2pat_pivot"}
    proc = run_task("etl", task, env=env, stdin=stdin)
    assert proc.returncode == 0, proc.stderr

    # only malaria is flagged, and the user is asked about it
    prefix = "pridec_historic_" + ("COM" if task.endswith("com") else "CSB")
    malaria = f"{prefix}Malaria"
    flagged = [line for line in proc.stderr.splitlines() if "failed the import value check" in line]
    assert len(flagged) == 1, proc.stderr
    assert malaria in flagged[0]
    assert f"exceed case threshold of {IMPORT_LIMIT[task]}" in flagged[0]
    assert f"{malaria} failed the value check. Continue to post step anyway? [y/N]" in proc.stdout
    assert outcome.format(malaria) in proc.stderr

    # the other elements are always posted; an approved value is posted unchanged
    expected = {f"{prefix}Respinf": 5, f"{prefix}Diarrhea": 5}
    if malaria_posted:
        expected[malaria] = over_limit
    posted = {v["dataElement"]: v["value"]
              for r in mock_dhis2.writes() for v in r["body"]["dataValues"]}
    assert posted == expected
    assert dry_run_flags(mock_dhis2) == ["true"] * len(expected)

    # reads only from Pivot, with the Pivot token; writes only to DHIS2, with the DHIS2 token
    assert not mock_pivot.writes()
    assert_all_authenticated(mock_pivot, "ApiToken d2pat_pivot")
    assert_all_authenticated(mock_dhis2)


def test_calc_orgUnit_alerts_uses_local_files(run_task, mock_dhis2):
    hist = [{"dataElement": "pridec_historic_CSBMalaria", "orgUnit": ou, "period": f"{y}0{m}",
             "value": v} for ou, v in [("OU1", 5), ("OU2", 10)]
            for y in (2023, 2024, 2025) for m in (7, 8, 9)]
    fc = [{"dataElement": "pridec_forecast_CSBMalariaAvg", "orgUnit": ou, "period": f"20260{m}",
           "value": v} for ou, v in [("OU1", 10), ("OU2", 2)] for m in (7, 8, 9)]
    (run_task.workdir / "input/disease_data.json").write_text(json.dumps({"dataValues": hist}))
    (run_task.workdir / "output/forecast.json").write_text(json.dumps({"dataValues": fc}))

    proc = run_task("etl", "calc_orgUnit_alerts",
                    env={"PARENT_OU": "ROOT0000001", "OU_LEVEL": "5",
                         "DISEASE_CODE": "pridec_historic_CSBMalaria",
                         "ALERT_NAME": "CSBMalariaVigilance", "ALERT_FOCAL_DATE": "202607"})
    assert proc.returncode == 0, proc.stderr
    out = json.loads((run_task.workdir / "output/alerts.json").read_text())
    assert out == {"dataValues": [{"dataElement": "pridec_alert_CSBMalariaVigilance",
                                   "orgUnit": "ROOT0000001", "period": "202607", "value": 1}]}
    assert mock_dhis2.requests == []  # both inputs were local


# --- environment passing through compose ------------------------------------------------------

def test_env_file_in_workdir_is_used(run_task, mock_dhis2):
    """compose.yaml reads ${HOST_PWD}/.env: the normal way users configure the CLI."""
    (run_task.workdir / ".env").write_text(
        f"DHIS_URL={mock_dhis2.url}/\nDHIS_TOKEN=d2pat_mock\nPARENT_OU=FROMFILE001\nOU_LEVEL=6\n")
    proc = run_task("etl", "fetch_geojson", defaults=False)
    assert proc.returncode == 0, proc.stderr
    assert mock_dhis2.requests[0]["query"]["parent"] == ["FROMFILE001"]
    assert mock_dhis2.requests[0]["query"]["level"] == ["6"]
    assert_all_authenticated(mock_dhis2)


def test_cli_env_overrides_env_file(run_task, mock_dhis2):
    (run_task.workdir / ".env").write_text("PARENT_OU=FROMFILE001\nOU_LEVEL=6\n")
    proc = run_task("etl", "fetch_geojson", env={"PARENT_OU": "FROMCLI0001"})
    assert proc.returncode == 0, proc.stderr
    assert mock_dhis2.requests[0]["query"]["parent"] == ["FROMCLI0001"]


def test_lowercase_dryrun_in_env_file_stays_dry(run_task, mock_dhis2):
    # the old .env.example used `dryRun=...`, which config.py never read
    (run_task.workdir / ".env").write_text("dryRun=false\n")
    (run_task.workdir / "output/forecast.json").write_text(json.dumps(FORECAST))
    proc = run_task("etl", "post_forecast")
    assert proc.returncode == 0, proc.stderr
    assert dry_run_flags(mock_dhis2) == ["true"]


ENV_TASKS = [t for t in TASKS if TASKS[t].required_env]


@pytest.mark.parametrize("task", ENV_TASKS)
def test_missing_env_var_message(run_task, mock_dhis2, task):
    var = TASKS[task].required_env[-1]
    env = {**FULL_ENV, "DHIS_URL": mock_dhis2.url, "PIVOT_URL": mock_dhis2.url}
    env.pop(var)
    proc = run_task("etl", task, env=env, defaults=(var not in ("DHIS_URL", "DHIS_TOKEN")))
    assert proc.returncode == 1
    assert f"Required environment variable '{var}' is missing" in proc.stderr
    assert mock_dhis2.requests == []


# --- failures ---------------------------------------------------------------------------------

FAILURES = [
    # task, mock, method, path, extra env, files to create
    ("fetch_geojson", "dhis2", "GET", "/api/organisationUnits.geojson", ENV, {}),
    ("fetch_climate", "dhis2", "GET", "/api/dataElements", ENV, {}),
    ("fetch_disease", "dhis2", "GET", "/api/analytics.json", ENV, {}),
    ("build_analytics", "dhis2", "POST", "/api/33/resourceTables/analytics", {}, {}),
    ("post_forecast", "dhis2", "POST", "/api/dataValueSets", {},
     {"output/forecast.json": FORECAST}),
    ("calc_CSB_alerts", "dhis2", "GET", "/api/analytics.json", {}, {}),
    ("calc_CSB_alerts", "dhis2", "POST", "/api/dataValueSets", {}, {}),
    ("import_pivot_com", "pivot", "GET", "/api/analytics.json", {}, {}),
    ("import_pivot_csb", "dhis2", "POST", "/api/dataValueSets", {}, {}),
    pytest.param("update_key", "dhis2", "PUT", "/api/33/dataStore/pridec/pridec_update", {}, {},
                 marks=pytest.mark.xfail(strict=True, reason=(
                     "pivot_dhis_tools.update_dataStoreKey logs HTTP errors but does not raise, "
                     "so the task exits 0"))),
]


@pytest.mark.parametrize("task, which, method, path, env, files", FAILURES)
@pytest.mark.parametrize("status", [401, 500])
def test_http_error_fails_task(run_task, mock_dhis2, mock_pivot, task, which, method, path, env,
                               files, status):
    mock = mock_dhis2 if which == "dhis2" else mock_pivot
    mock.fail(method, path, status=status)
    for name, content in files.items():
        (run_task.workdir / name).write_text(json.dumps(content))
    full_env = {**env, "PIVOT_URL": mock_pivot.url, "PIVOT_TOKEN": "d2pat_pivot"}
    proc = run_task("etl", task, env=full_env)

    assert proc.returncode != 0
    assert str(status) in proc.stderr
    for f in TASKS[task].writes_files:
        assert not (run_task.workdir / f).exists()
    if method == "GET":
        assert not mock_dhis2.writes()  # a failed read must not lead to a write


def test_unreachable_dhis2(run_task):
    proc = run_task("etl", "fetch_geojson", env={**ENV, "DHIS_URL": "http://127.0.0.1:9"})
    assert proc.returncode != 0
    assert "ConnectionError" in proc.stderr or "Connection refused" in proc.stderr
    assert not (run_task.workdir / "input/orgUnit_poly.geojson").exists()


# --- import_gee: offline, only the paths before Earth Engine is reached ------------------------

def test_import_gee_missing_service_account(run_task, mock_dhis2):
    proc = run_task("etl", "import_gee", env={"PARENT_OU": "ROOT0000001"})
    assert proc.returncode == 1
    assert "'GEE_SERVICE_ACCOUNT' is missing" in proc.stderr
    assert mock_dhis2.requests == []


def test_import_gee_invalid_key_file(run_task, mock_dhis2):
    # run_task's work dir has an empty `{}` key file; Earth Engine must reject it before any
    # DHIS2 request is made
    proc = run_task("etl", "import_gee", env={"PARENT_OU": "ROOT0000001",
                                               "GEE_SERVICE_ACCOUNT": "sa@x.iam.gserviceaccount.com"})
    assert proc.returncode != 0
    assert mock_dhis2.requests == []


# --- validate_inputs --------------------------------------------------------------------------

def _copy_test_inputs(workdir):
    for f in TEST_INPUTS.iterdir():
        (workdir / "input" / f.name).write_bytes(f.read_bytes())


def test_validate_inputs(run_task):
    _copy_test_inputs(run_task.workdir)
    proc = run_task("etl", "validate_inputs", defaults=False)
    assert proc.returncode == 0, proc.stderr
    for f in TASKS["validate_inputs"].writes_files:
        assert (run_task.workdir / f).exists(), f


def test_validate_inputs_invalid(run_task):
    _copy_test_inputs(run_task.workdir)
    cfg = run_task.workdir / "input/config.json"
    cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "month_assess": "3"}))
    proc = run_task("etl", "validate_inputs", defaults=False)
    assert proc.returncode == 2
    assert "month_assess must be an integer" in proc.stderr
    for f in TASKS["validate_inputs"].writes_files:
        assert not (run_task.workdir / f).exists(), f
