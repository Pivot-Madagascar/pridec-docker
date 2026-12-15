"""In-process tests of every ETL CLI script (etl/scripts/*.py), with no Docker and no network.

Each script parses --help, reads its settings through config.py, checks required env vars and
calls one or two library functions. The library functions are swapped for autospec mocks, so a
call with arguments the real function does not accept still fails. What the libraries do with
the arguments is tested in their own repos; the container tests run them against a mock API.
"""
import json
from datetime import date
from unittest.mock import MagicMock

import pytest
import requests

from helpers.tasks import FULL_ENV, TASKS

CLI_TASKS = [t for t in TASKS if t != "validate_inputs"]  # validate_inputs: test_validate_inputs.py
DRYRUN_TASKS = ["import_gee", "import_pivot_com", "import_pivot_csb", "post_forecast",
                "calc_CSB_alerts", "update_key"]
URL = FULL_ENV["DHIS_URL"].rstrip("/")
PIVOT = FULL_ENV["PIVOT_URL"].rstrip("/")
TOKEN = FULL_ENV["DHIS_TOKEN"]

FORECAST = {"dataValues": [{"dataElement": "pridec_forecast_CSBMalariaAvg", "orgUnit": "OU1",
                            "period": "202607", "value": 3.0}]}
ALERTS = {"dataValues": [{"dataElement": "pridec_alert_CSBMalariaVigilance", "orgUnit": "ROOT",
                          "period": "202607", "value": 1}]}
DISEASE = {"dataValues": [{"dataElement": "pridec_historic_CSBMalaria", "orgUnit": "OU1",
                           "period": "202507", "value": 2.0}]}
CLIMATE_ROWS = [{"orgUnit": "OU1", "period": "202501", "dataElement": "pridec_climate_evi",
                 "value": 0.4}]
GEOJSON = {"type": "FeatureCollection", "features": []}
DATE_RANGE = {"start_date_gee": "2026-09-01", "end_date_gee": "2026-11-30"}

# what each library mock returns when called
RETURNS = {
    "pivot_dhis_tools.pridec_fetch_climate": CLIMATE_ROWS,
    "pivot_dhis_tools.pridec_fetch_disease": CLIMATE_ROWS,
    "pridec_gee.get_dhis_geojson": GEOJSON,
    "pivot_dhis_tools.pridec_calc_CSB_alerts": ALERTS,
    "pivot_dhis_tools.pridec_calc_orgUnit_alerts": ALERTS,
}


def expected_calls(task, dry_run=True, gee_variables=None):
    """The kwargs each library function should receive when the env is FULL_ENV."""
    env = FULL_ENV
    return {
        "import_gee": {"pridec_gee.import_pridec_climate": dict(
            dhis_url=URL, dhis_token=TOKEN, date_range=DATE_RANGE, orgUnit=None,
            parent_ou=env["PARENT_OU"], ou_level=6, variables=gee_variables,
            rice_features="RICE_FC", dryRun=dry_run)},
        "import_pivot_com": {"pivot_dhis_tools.import_pivot_com": dict(
            dhis_url=URL, dhis_token=TOKEN, pivot_url=PIVOT, pivot_token=env["PIVOT_TOKEN"],
            dryRun=dry_run)},
        "import_pivot_csb": {"pivot_dhis_tools.import_pivot_csb": dict(
            dhis_url=URL, dhis_token=TOKEN, pivot_url=PIVOT, pivot_token=env["PIVOT_TOKEN"],
            dryRun=dry_run)},
        "fetch_climate": {"pivot_dhis_tools.pridec_fetch_climate": dict(
            dhis_url=URL, ou_level=env["OU_LEVEL"], ou_parent=env["PARENT_OU"], token=TOKEN,
            past_years=8)},
        "fetch_disease": {"pivot_dhis_tools.pridec_fetch_disease": dict(
            dhis_url=URL, ou_level=env["OU_LEVEL"], ou_parent=env["PARENT_OU"],
            disease_code=env["DISEASE_CODE"], token=TOKEN, past_years=6)},
        "fetch_geojson": {"pridec_gee.get_dhis_geojson": dict(
            parent_ou=env["PARENT_OU"], ou_level=env["OU_LEVEL"], dhis_url=URL,
            dhis_token=TOKEN)},
        "build_analytics": {"pivot_dhis_tools.launch_analytics": dict(dhis_url=URL, token=TOKEN)},
        "post_forecast": {"pivot_dhis_tools.post_dataElements": dict(
            dhis_url=URL, payload=FORECAST, token=TOKEN, dryRun=dry_run)},
        "calc_CSB_alerts": {
            "pivot_dhis_tools.pridec_calc_CSB_alerts": dict(dhis_url=URL, token=TOKEN),
            "pivot_dhis_tools.post_dataElements": dict(dhis_url=URL, payload=ALERTS, token=TOKEN,
                                                       dryRun=dry_run)},
        "calc_orgUnit_alerts": {"pivot_dhis_tools.pridec_calc_orgUnit_alerts": dict(
            dhis_url=URL, parent_ou=env["PARENT_OU"], ou_level=env["OU_LEVEL"],
            disease_code="CSBMalaria", forecast_json=FORECAST, historic_json=DISEASE,
            alert_name=env["ALERT_NAME"], token=TOKEN, focal_date=date(2026, 7, 1))},
        "update_key": {"pivot_dhis_tools.pridec_update_key": dict(dhis_url=URL, token=TOKEN,
                                                                  dryRun=dry_run)},
    }[task]


@pytest.fixture
def script(etl_script, monkeypatch):
    """etl_script plus: every library call of every task mocked, input files in place, and the
    Earth Engine client replaced (it would otherwise try to authenticate with Google)."""
    mocks = {}
    for task in TASKS.values():
        for dotted in task.calls:
            if dotted not in mocks:
                mocks[dotted] = etl_script.patch(dotted, return_value=RETURNS.get(dotted))
    etl_script.patch("pridec_gee.calc_date_range", return_value=DATE_RANGE)

    import ee
    gee = MagicMock()
    for name in ("ServiceAccountCredentials", "Initialize"):
        monkeypatch.setattr(ee, name, getattr(gee, name))
    monkeypatch.setattr(ee, "FeatureCollection", MagicMock(return_value="RICE_FC"))

    files = {"output/forecast.json": json.dumps(FORECAST),
             "input/disease_data.json": json.dumps(DISEASE)}

    def run(task, *argv, env=None, without=()):
        """Write the input files `task` reads (except those in `without`), then run it."""
        for f in TASKS[task].needs_files if task in TASKS else ():
            if f in files and f not in without:
                (etl_script.workdir / f).write_text(files[f])
        if ".gee-private-key.json" in without:
            (etl_script.workdir / ".gee-private-key.json").unlink()
        return etl_script(task, *argv, env=env)

    run.workdir = etl_script.workdir
    run.mocks = mocks
    run.gee = gee
    run.called = lambda: {k for k, m in mocks.items() if m.called}
    return run


def full_env(**extra):
    return {**FULL_ENV, "ALERT_FOCAL_DATE": "202607", **extra}


# --- --help -----------------------------------------------------------------------------------

@pytest.mark.parametrize("task", list(TASKS))
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_exits_zero_without_env(script, capsys, task, flag):
    with pytest.raises(SystemExit) as exc:
        script(task, flag)  # no env vars at all
    assert exc.value.code in (0, None)
    assert f"Task: {TASKS[task].help_title}" in capsys.readouterr().out
    assert script.called() == set()


# --- required env vars ------------------------------------------------------------------------

MISSING = [(t, v) for t in CLI_TASKS for v in TASKS[t].required_env]


@pytest.mark.parametrize("task, var", MISSING, ids=[f"{t}-{v}" for t, v in MISSING])
@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_missing_env_var_stops_before_library_call(script, task, var, value):
    env = full_env()
    if value is None:
        env.pop(var)
    else:
        env[var] = value
    with pytest.raises(EnvironmentError, match=f"'{var}' is missing"):
        script(task, env=env)
    assert script.called() == set()
    assert not script.gee.Initialize.called
    for f in TASKS[task].writes_files:
        assert not (script.workdir / f).exists()


# --- settings reach the library ---------------------------------------------------------------

@pytest.mark.parametrize("task", CLI_TASKS)
def test_config_forwarded_to_library(script, task):
    script(task, env=full_env())
    expected = expected_calls(task, gee_variables=_all_gee_variables())
    assert script.called() == set(expected)
    for dotted, kwargs in expected.items():
        assert script.mocks[dotted].call_args.kwargs == kwargs, dotted


@pytest.mark.parametrize("task", DRYRUN_TASKS)
@pytest.mark.parametrize("dryrun, expected", [(None, True), ("true", True), ("False", False)])
def test_dryrun_forwarded(script, task, dryrun, expected):
    script(task, env=full_env(**({} if dryrun is None else {"DRYRUN": dryrun})))
    for dotted, kwargs in expected_calls(task, dry_run=expected,
                                         gee_variables=_all_gee_variables()).items():
        if "dryRun" in kwargs:
            assert script.mocks[dotted].call_args.kwargs["dryRun"] is expected


def _all_gee_variables():
    from pridec_gee import AVAILABLE_VARIABLES
    return AVAILABLE_VARIABLES


# --- library errors ---------------------------------------------------------------------------

@pytest.mark.parametrize("task", CLI_TASKS)
@pytest.mark.parametrize("error", [requests.HTTPError("500 Server Error"),
                                   requests.ConnectionError("connection refused"),
                                   ValueError("bad data")],
                         ids=["http-500", "no-connection", "value-error"])
def test_library_error_fails_task_and_writes_nothing(script, task, error):
    first = TASKS[task].calls[0]
    script.mocks[first].side_effect = error
    with pytest.raises(type(error)):
        script(task, env=full_env())
    assert script.called() == {first}  # nothing after the failing call runs
    for f in TASKS[task].writes_files:
        assert not (script.workdir / f).exists()


# --- outputs ----------------------------------------------------------------------------------

@pytest.mark.parametrize("task, path, content", [
    ("fetch_climate", "input/climate_data.json", {"dataValues": CLIMATE_ROWS}),
    ("fetch_disease", "input/disease_data.json", {"dataValues": CLIMATE_ROWS}),
    ("fetch_geojson", "input/orgUnit_poly.geojson", GEOJSON),
    ("calc_orgUnit_alerts", "output/alerts.json", ALERTS),
])
def test_writes_library_result(script, task, path, content):
    script(task, env=full_env())
    assert json.loads((script.workdir / path).read_text()) == content


# --- task-specific behaviour ------------------------------------------------------------------

@pytest.mark.parametrize("task", ["fetch_climate", "fetch_disease"])
def test_fetch_without_input_dir(script, task):
    (script.workdir / "input").rmdir()
    with pytest.raises(NotADirectoryError):
        script(task, env=full_env())
    assert script.called() == set()


def test_gee_variables_forwarded_as_list(script):
    script("import_gee", env=full_env(GEE_VARIABLES="pridec_climate_evi,pridec_climate_mndwi"))
    kwargs = script.mocks["pridec_gee.import_pridec_climate"].call_args.kwargs
    assert kwargs["variables"] == ["pridec_climate_evi", "pridec_climate_mndwi"]


def test_gee_uses_service_account_and_key_file(script):
    script("import_gee", env=full_env())
    script.gee.ServiceAccountCredentials.assert_called_once_with(
        FULL_ENV["GEE_SERVICE_ACCOUNT"], ".gee-private-key.json")
    script.gee.Initialize.assert_called_once()


def test_gee_without_key_file(script):
    with pytest.raises(FileNotFoundError, match="gee-private-key"):
        script("import_gee", env=full_env(), without=[".gee-private-key.json"])
    assert not script.gee.Initialize.called
    assert script.called() == set()


def test_post_forecast_without_forecast_file(script, capsys):
    with pytest.raises(SystemExit) as exc:
        script("post_forecast", env=full_env(), without=["output/forecast.json"])
    assert exc.value.code == 1
    assert "output/forecast.json' was not found" in capsys.readouterr().err
    assert script.called() == set()


def test_post_forecast_also_posts_alerts(script):
    (script.workdir / "output" / "alerts.json").write_text(json.dumps(ALERTS))
    script("post_forecast", env=full_env())
    payloads = [c.kwargs["payload"] for c in
                script.mocks["pivot_dhis_tools.post_dataElements"].call_args_list]
    assert payloads == [FORECAST, ALERTS]


def test_post_forecast_warns_without_alerts(script, capsys):
    script("post_forecast", env=full_env())
    assert script.mocks["pivot_dhis_tools.post_dataElements"].call_count == 1
    assert "alerts.json' was not found" in capsys.readouterr().err


def test_calc_orgUnit_alerts_defaults_to_this_month(script):
    env = full_env()
    env.pop("ALERT_FOCAL_DATE")
    script("calc_orgUnit_alerts", env=env)
    kwargs = script.mocks["pivot_dhis_tools.pridec_calc_orgUnit_alerts"].call_args.kwargs
    assert kwargs["focal_date"] == date.today()


@pytest.mark.parametrize("bad", ["2026-07", "July", "202613"])
def test_calc_orgUnit_alerts_bad_focal_date(script, bad):
    with pytest.raises(ValueError):
        script("calc_orgUnit_alerts", env=full_env(ALERT_FOCAL_DATE=bad))
    assert script.called() == set()


@pytest.mark.parametrize("missing", ["input/disease_data.json", "output/forecast.json"])
def test_calc_orgUnit_alerts_missing_input_file(script, missing):
    with pytest.raises(FileNotFoundError):
        script("calc_orgUnit_alerts", env=full_env(), without=[missing])
    assert script.called() == set()
    assert not (script.workdir / "output" / "alerts.json").exists()
