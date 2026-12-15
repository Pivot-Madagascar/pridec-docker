"""`docker compose run forecast validate_inputs` (forecast/01_validate-inputs.R) on the simulated
inputs in assets/test/inputs. Needs --docker."""
import json

import pytest

pytestmark = pytest.mark.docker

OUTPUTS = ["input/config_valid.json", "input/input_valid.json", "input/polygon_valid.geojson"]


def test_valid_inputs_write_the_files_forecast_reads(run_task, test_inputs):
    proc = run_task("forecast", "validate_inputs", defaults=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # regression: input data was written to input/input_valid_.json, which `forecast` never reads
    for f in OUTPUTS:
        assert (test_inputs / f).exists(), f
    assert not (test_inputs / "input/input_valid_.json").exists()
    assert json.loads((test_inputs / "input/input_valid.json").read_text())


def test_missing_input_file(run_task, test_inputs):
    (test_inputs / "input/climate_data.json").unlink()
    proc = run_task("forecast", "validate_inputs", defaults=False)
    assert proc.returncode != 0
    out = proc.stdout + proc.stderr
    assert "climate_data" in out and "Input data missing" in out
    for f in OUTPUTS:
        assert not (test_inputs / f).exists(), f


def test_invalid_config(run_task, test_inputs):
    cfg = test_inputs / "input/config.json"
    config = json.loads(cfg.read_text())
    # a predictor that is in neither climate_data nor external_data. (Not a missing model
    # weight: PRIDEC::validate_inputs accepts that, unlike the Python validator.)
    config["pred_vars"] = config["pred_vars"] + ["not_a_variable"]
    cfg.write_text(json.dumps(config))
    proc = run_task("forecast", "validate_inputs", defaults=False)
    assert proc.returncode != 0
    assert "Invalid inputs" in proc.stdout + proc.stderr
    for f in OUTPUTS:
        assert not (test_inputs / f).exists(), f


def test_custom_paths(run_task, test_inputs):
    (test_inputs / "input/config.json").rename(test_inputs / "input/my_config.json")
    proc = run_task("forecast", "validate_inputs", "--config", "input/my_config.json",
                    defaults=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (test_inputs / "input/config_valid.json").exists()
