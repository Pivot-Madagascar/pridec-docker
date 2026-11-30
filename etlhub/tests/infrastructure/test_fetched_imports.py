"""The Pivot imports' last fetch in Redis: one key per import, pass and mode (Redis and the store faked)."""
from types import SimpleNamespace

from etlhub.core.job_context import pipeline_test_mode
from etlhub.infrastructure import fetched_imports as module


def test_one_key_per_import_pass_and_mode(monkeypatch):
    data = {}
    monkeypatch.setattr(module, "get_redis", lambda: SimpleNamespace(get=data.get, set=data.__setitem__))
    shown = {"pass": {"id": "p1"}}
    monkeypatch.setattr(module, "get_checkpoint_store",
                        lambda: SimpleNamespace(progress=lambda: shown, carried_from=lambda p, item: []))
    store = module.RedisFetchedImports()
    token = pipeline_test_mode.set(False)
    try:
        store.save("import_pivot_com", [{"dataElement": "x", "fetched_data": [{"period": "202601"}]}])
        assert store.load("import_pivot_com") == [{"dataElement": "x", "fetched_data": [{"period": "202601"}]}]
        assert store.load("import_pivot_csb") == []  # never fetched in this pass
        shown["pass"] = {"id": "p2"}
        assert store.load("import_pivot_com") == []  # a new pass starts empty
        shown["pass"] = {"id": "p1"}
        assert store.load("import_pivot_com")  # back to that pass (resumed): its fetch is still there
        pipeline_test_mode.set(True)
        assert store.load("import_pivot_com") == []  # the other mode never sees it
    finally:
        pipeline_test_mode.reset(token)
    assert list(data) == ["pivot_fetched:production:p1:import_pivot_com"]


def test_a_pass_reads_a_carried_import_in_the_pass_it_came_from_until_it_saves_its_own(monkeypatch):
    data = {"pivot_fetched:test:p1:import_pivot_com": '[{"dataElement": "x"}]',
            "pivot_fetched:test:p1:import_gee_values": '[{"dataElement": "rain"}]'}
    monkeypatch.setattr(module, "get_redis", lambda: SimpleNamespace(get=data.get, set=data.__setitem__))
    carried = {("p3", "import_pivot_com"): ["p2", "p1"], ("p3", "import_gee"): ["p1"]}  # p2 carried it too, saved nothing
    monkeypatch.setattr(module, "get_checkpoint_store", lambda: SimpleNamespace(
        progress=lambda: {"pass": {"id": "p3"}}, carried_from=lambda p, item: carried.get((p, item), [])))
    store = module.RedisFetchedImports()
    token = pipeline_test_mode.set(True)
    try:
        assert store.load("import_pivot_com") == [{"dataElement": "x"}]
        assert store.source("import_pivot_com") == "p1"  # shown in the approval table (from_pass)
        assert store.load("import_gee_values") == [{"dataElement": "rain"}]  # carried with its item, import_gee
        assert store.load("import_pivot_csb") == [] and store.source("import_pivot_csb") is None  # never fetched
        store.save("import_pivot_com", [{"dataElement": "y"}])  # relaunched in p3: its own from now on
        assert store.load("import_pivot_com") == [{"dataElement": "y"}]
        assert store.source("import_pivot_com") is None
    finally:
        pipeline_test_mode.reset(token)
    assert data["pivot_fetched:test:p1:import_pivot_com"] == '[{"dataElement": "x"}]'  # the source is never touched
