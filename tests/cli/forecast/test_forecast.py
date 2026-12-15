"""`docker compose run forecast forecast` and `report_only` on the simulated inputs in
assets/test/inputs. Needs --docker. These run the full statistical model, so they are the slowest
container tests; the validated inputs are produced once per module and copied into each test.
"""
import json
import shutil
from pathlib import Path

import pytest

from helpers import docker

pytestmark = pytest.mark.docker

TEST_INPUTS = Path(__file__).resolve().parents[3] / "assets" / "test" / "inputs"


@pytest.fixture(scope="module")
def forecast_dir(tmp_path_factory, docker_images):
    """Run R validate_inputs then forecast once; tests read the resulting work dir."""
    work = docker.prepare_workdir(tmp_path_factory.mktemp("forecast"))
    for f in TEST_INPUTS.iterdir():
        shutil.copy(f, work / "input" / f.name)
    validate = docker.run_task(work, "forecast", "validate_inputs")
    assert validate.returncode == 0, validate.stdout + validate.stderr
    run = docker.run_task(work, "forecast", "forecast", timeout=3600)
    return work, run


def test_forecast_succeeds(forecast_dir):
    work, run = forecast_dir
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    assert "SUCCESS: Forecast created" in run.stdout + run.stderr


def test_forecast_outputs(forecast_dir):
    work, run = forecast_dir
    forecast = json.loads((work / "output/forecast.json").read_text())
    values = forecast["dataValues"] if isinstance(forecast, dict) else forecast
    assert values, "forecast.json is empty"
    assert {"dataElement", "orgUnit", "period", "value"} <= set(values[0])
    # what report_only needs, per forecast/cli_r.sh usage
    for f in ["config.json", "forecast.json", "input_data.json", "polygon.geojson"]:
        assert (work / "output" / f).exists(), f


def test_report_only_after_forecast(forecast_dir, tmp_path):
    work, _ = forecast_dir
    report_work = docker.prepare_workdir(tmp_path)
    shutil.copytree(work / "output", report_work / "output", dirs_exist_ok=True)
    (report_work / "output/forecast_report.html").unlink(missing_ok=True)
    proc = docker.run_task(report_work, "forecast", "report_only", timeout=1800)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
    assert (report_work / "output/forecast_report.html").exists()


def test_forecast_without_validated_inputs(run_task, test_inputs):
    proc = run_task("forecast", "forecast", defaults=False)
    assert proc.returncode != 0
    out = proc.stdout + proc.stderr
    assert "Input data missing" in out
    assert not (test_inputs / "output/forecast.json").exists()


def test_forecast_from_python_validated_inputs(run_task, test_inputs):
    """The documented workflow validates with `etl validate_inputs` (Python) and forecasts with
    the R image: check the R forecast accepts what the Python validator writes."""
    proc = run_task("etl", "validate_inputs", defaults=False)
    assert proc.returncode == 0, proc.stderr
    proc = run_task("forecast", "forecast", defaults=False, timeout=3600)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
    assert (test_inputs / "output/forecast.json").exists()
