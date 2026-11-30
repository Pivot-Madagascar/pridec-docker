"""Test mode: a fetch_* job's file gets the pass's imports (Redis) laid over it, as if they had been posted."""
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from etlhub.application.use_cases import etl_use_cases
from etlhub.core.job_context import pipeline_test_mode

DHIS2 = [{"orgUnit": "fkt1", "period": "202609", "dataElement": "pridec_historic_COMMalaria", "value": 4.0},
         {"orgUnit": "fkt1", "period": "202610", "dataElement": "pridec_historic_COMMalaria", "value": 7.0}]


class _Store:  # the FetchedImports port, in memory
    def __init__(self, data):
        self.data = data

    def save(self, task, items):
        self.data[task] = items

    def load(self, task):
        return self.data.get(task, [])


class _Sink:  # the job store and the live events: the job's log
    def __init__(self):
        self.text = ""

    def append_logs(self, job_id, text):
        self.text += text

    def publish_log(self, *args):
        pass


@pytest.fixture
def run(tmp_path, monkeypatch):
    """run_etl_job of a fetch_* job whose fetch writes DHIS2's rows; returns (file in test/input, production's, log)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(etl_use_cases, "get_settings", lambda: SimpleNamespace(data_dir=str(tmp_path)))
    # As etl's setup_logging, without its LOG_LEVEL read: the root handler into the job's (redirected) stderr.
    monkeypatch.setattr(etl_use_cases, "setup_logging", lambda: logging.basicConfig(level=logging.INFO, force=True))
    (tmp_path / "input").mkdir()

    def go(task, store, disease="pridec_historic_COMMalaria", level="6", test=True, rows=DHIS2):
        name = etl_use_cases.FETCH_OUTPUTS[task]
        (tmp_path / "input" / name).write_text("production")
        fetch = lambda: Path("input", name).write_text(json.dumps({"dataValues": rows}))  # noqa: E731
        monkeypatch.setitem(etl_use_cases.ETL_JOBS, task, (fetch, task))
        monkeypatch.setattr(etl_use_cases, "get_disease_code", lambda: disease)
        monkeypatch.setattr(etl_use_cases, "get_ou_level", lambda: level)
        pipeline_test_mode.set(test)
        sink = _Sink()
        etl_use_cases.run_etl_job(task, sink, "job_1", sink, store)
        written = (tmp_path / "test" / "input" / name) if test else (tmp_path / "input" / name)
        return json.loads(written.read_text())["dataValues"], (tmp_path / "input" / name).read_text(), sink.text
    return go


def _values(rows):
    return {(r["orgUnit"], r["period"]): r["value"] for r in rows}


def test_the_runs_pivot_element_replaces_and_adds_dhis2_values(run):
    store = _Store({"import_pivot_com": [
        {"dataElement": "pridec_historic_COMMalaria", "fetched_data": [
            {"orgUnit": "fkt1", "period": 202610, "dataElement": "pridec_historic_COMMalaria", "value": 9,
             "categoryOptionCombo": "pridec_COC_u5"},
            {"orgUnit": "fkt2", "period": "202610", "dataElement": "pridec_historic_COMMalaria", "value": 0}]},
        {"dataElement": "pridec_historic_COMRespinf", "fetched_data": [
            {"orgUnit": "fkt1", "period": "202610", "dataElement": "pridec_historic_COMRespinf", "value": 99}]}]})

    rows, production, log = run("fetch_disease", store)

    assert _values(rows) == {("fkt1", "202609"): 4.0, ("fkt1", "202610"): 9.0, ("fkt2", "202610"): 0.0}
    assert set(rows[0]) == {"orgUnit", "period", "dataElement", "value"}  # the fetch's format, as DHIS2's analytics
    assert production == "production"
    assert "1 replaced, 1 added" in log


def test_adj_is_left_as_dhis2_gives_it(run):
    adj = [{**r, "dataElement": "pridec_historic_ADJMalaria"} for r in DHIS2]
    rows, _, log = run("fetch_disease", _Store({}), disease="pridec_historic_ADJMalaria", rows=adj)

    assert rows == adj
    assert "not imported from Pivot" in log


def test_gee_values_go_over_a_level_6_run_only(run):
    gee = [{"orgUnit": "fkt1", "period": "202610", "dataElement": "pridec_climate_rain", "value": 12.5}]
    dhis2 = [{"orgUnit": "fkt1", "period": "202610", "dataElement": "pridec_climate_rain", "value": 1.0}]
    store = _Store({"import_gee_values": gee})

    assert run("fetch_climate", store, rows=dhis2)[0] == gee
    rows, _, log = run("fetch_climate", store, level="5", rows=dhis2)  # a CSB run: DHIS2 aggregates them (owner, 1a)
    assert rows == dhis2
    assert "not laid over a level 5 run" in log


def test_production_and_a_pass_without_imports_keep_dhis2s_values(run):
    store = _Store({"import_pivot_com": [{"dataElement": "pridec_historic_COMMalaria", "fetched_data": [
        {"orgUnit": "fkt1", "period": "202610", "dataElement": "pridec_historic_COMMalaria", "value": 9}]}]})

    assert run("fetch_disease", store, test=False)[0] == DHIS2  # production reads what build_analytics built
    rows, _, log = run("fetch_disease", _Store({}))
    assert rows == DHIS2
    assert "no Pivot pridec_historic_COMMalaria import kept in this pass" in log
