"""etl/scripts/validate_inputs.py: the Python input validator, as a function and as the CLI task.

Uses the simulated inputs in assets/test/inputs (no real health data). Each invalid case
mutates one thing in the valid set and checks the validator names it.
"""
import copy
import importlib
import json
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "etl" / "scripts"
INPUTS = ROOT / "assets" / "test" / "inputs"
OUTPUTS = ["input/config_valid.json", "input/input_valid.json", "input/polygon_valid.geojson"]


@pytest.fixture(scope="module")
def raw_inputs():
    return dict(
        config=json.loads((INPUTS / "config.json").read_text()),
        external_data=pd.read_csv(INPUTS / "external_data.csv"),
        disease_data=pd.DataFrame(json.loads((INPUTS / "disease_data.json").read_text())["dataValues"]),
        climate_data=pd.DataFrame(json.loads((INPUTS / "climate_data.json").read_text())["dataValues"]),
        orgunit_poly=gpd.read_file(INPUTS / "orgUnit_poly.geojson"),
    )


@pytest.fixture
def inputs(raw_inputs):
    return {k: copy.deepcopy(v) if isinstance(v, dict) else v.copy() for k, v in raw_inputs.items()}


@pytest.fixture
def vi(monkeypatch):
    """The validate_inputs module, imported the way the CLI imports it."""
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    for name in ("config", "validate_inputs"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module("validate_inputs")
    yield module
    sys.modules.pop("validate_inputs", None)
    sys.modules.pop("config", None)


# --- function ---------------------------------------------------------------------------------

def test_valid_inputs(vi, inputs):
    result = vi.validate_inputs(**inputs)
    assert result.success
    cfg = result.config
    assert cfg["month_lag"] == 3                        # default filled in
    assert cfg["disease_dataElement"] == inputs["disease_data"]["dataElement"].unique().tolist()
    expected_cols = {"orgUnit", "period", *cfg["disease_dataElement"], *cfg["pred_vars"]}
    assert set(result.input_data.columns) == expected_cols
    assert set(result.input_data["orgUnit"]) == set(inputs["disease_data"]["orgUnit"])
    assert list(result.graph_poly["org_ID"]) == list(range(1, len(inputs["orgunit_poly"]) + 1))


def test_defaults_reported_as_messages(vi, inputs):
    inputs["config"].pop("forecast_start", None)
    result = vi.validate_inputs(**inputs)
    assert any("inla_hyper" in m for m in result.messages)
    assert any("forecast_start" in m for m in result.messages)
    assert len(result.config["forecast_start"]) == 6


def _drop_model(i):
    i["config"]["model_weights"] = [m for m in i["config"]["model_weights"] if m["model"] != "naive"]


def _set(key, value):
    def f(i):
        i["config"][key] = value
    return f


def _drop_col(name, col):
    def f(i):
        i[name] = i[name].drop(columns=[col])
    return f


def _two_diseases(i):
    extra = i["disease_data"].head(3).assign(dataElement="pridec_historic_other")
    i["disease_data"] = pd.concat([i["disease_data"], extra], ignore_index=True)


def _text_values(i):
    i["disease_data"]["value"] = i["disease_data"]["value"].astype(str)


def _external_na(i):
    i["external_data"].loc[0, "wealth_index"] = None


def _drop_polygon(i):
    i["orgunit_poly"] = i["orgunit_poly"].iloc[1:]


INVALID = {
    "missing model weight": (_drop_model, "missing the following model weights: naive"),
    "bad inla_hyper": (_set("inla_hyper", {"prec.spatial": [1]}), "inla_hyper` poorly specified"),
    "bad ranger_hyper": (_set("ranger_hyper", {"mtry": 2}), "ranger_hyper` poorly specified"),
    "two quantiles": (_set("quantile_levels", [0.1, 0.9]), "Quantile levels"),
    "month_analysis text": (_set("month_analysis", "60"), "month_analysis must be an integer"),
    "month_assess missing": (_set("month_assess", None), "month_assess must be an integer"),
    "forecast_start format": (_set("forecast_start", "2026-01"), "forecast_start is not a valid date"),
    "unknown pred var": (_set("pred_vars", ["not_a_var"]), "missing from the input datasets:not_a_var"),
    "external NA": (_external_na, "`NA` in the following columns: wealth_index"),
    "two disease elements": (_two_diseases, "should contain one dataElement"),
    "text disease values": (_text_values, "column `value` should be numeric"),
    "climate missing column": (_drop_col("climate_data", "orgUnit"), "Columns missing from climate_data: orgUnit"),
    "external missing period": (_drop_col("external_data", "period"), "Columns missing from external_data: period"),
    "climate missing period": (_drop_col("climate_data", "period"), "Columns missing from climate_data: period"),
    "disease missing value": (_drop_col("disease_data", "value"), "Columns missing from disease_data: value"),
    "disease missing dataElement": (_drop_col("disease_data", "dataElement"), "Columns missing from disease_data: dataElement"),
    "polygon missing orgUnit": (_drop_col("orgunit_poly", "orgUnit"), "Columns missing from orgunit_poly: orgUnit"),
    "orgUnit without polygon": (_drop_polygon, "missing corresponding polygons"),
}


@pytest.mark.parametrize("case", INVALID)
def test_invalid_inputs(vi, inputs, case):
    mutate, message = INVALID[case]
    mutate(inputs)
    try:
        vi.validate_inputs(**inputs)
    except vi.ValidationError as e:
        assert any(message in err for err in e.errors), e.errors
    except (KeyError, ValueError, AttributeError) as e:
        pytest.fail(f"validator crashed with {type(e).__name__}: {e} instead of reporting {message!r}")
    else:
        pytest.fail("invalid inputs passed validation")


# --- CLI --------------------------------------------------------------------------------------

def _copy_inputs(workdir):
    for f in INPUTS.iterdir():
        (workdir / "input" / f.name).write_bytes(f.read_bytes())


def test_cli_writes_validated_inputs(etl_script):
    _copy_inputs(etl_script.workdir)
    etl_script("validate_inputs")
    for out in OUTPUTS:
        assert (etl_script.workdir / out).exists(), out
    records = json.loads((etl_script.workdir / "input/input_valid.json").read_text())
    assert records and {"orgUnit", "period"} <= set(records[0])


def test_cli_invalid_exits_2_and_removes_stale_outputs(etl_script, capsys):
    _copy_inputs(etl_script.workdir)
    for out in OUTPUTS:  # left over from an earlier successful run
        (etl_script.workdir / out).write_text("stale")
    cfg = etl_script.workdir / "input/config.json"
    cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "quantile_levels": [0.5]}))

    with pytest.raises(SystemExit) as exc:
        etl_script("validate_inputs")
    assert exc.value.code == 2
    assert "Quantile levels" in capsys.readouterr().err
    for out in OUTPUTS:
        assert not (etl_script.workdir / out).exists(), out


def test_cli_custom_paths(etl_script):
    alt = etl_script.workdir / "alt"
    alt.mkdir()
    for f in INPUTS.iterdir():
        (alt / f.name).write_bytes(f.read_bytes())
    etl_script("validate_inputs", "--config", "alt/config.json",
               "--external_data", "alt/external_data.csv",
               "--disease_data", "alt/disease_data.json",
               "--climate_data", "alt/climate_data.json",
               "--orgunit_poly", "alt/orgUnit_poly.geojson")
    assert (etl_script.workdir / "input/config_valid.json").exists()


def test_cli_missing_input_file(etl_script):
    _copy_inputs(etl_script.workdir)
    (etl_script.workdir / "input/climate_data.json").unlink()
    with pytest.raises(FileNotFoundError):
        etl_script("validate_inputs")
    for out in OUTPUTS:
        assert not (etl_script.workdir / out).exists()
