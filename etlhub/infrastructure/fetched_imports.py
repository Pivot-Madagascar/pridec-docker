"""FetchedImports in Redis: the Pivot imports' last fetch, kept across logouts and forecast runs (opening a run empties
input/, where they were files until 2026-11-23)."""
import json

from etlhub.core.job_context import current_test_mode
from etlhub.infrastructure.checkpoint_store import get_checkpoint_store
from etlhub.infrastructure.redis_client import get_redis

KEY = "pivot_fetched:{mode}:{pass_id}:{task}"
ITEM = {"import_gee_values": "import_gee"}  # a task's pipeline item, when not its own name (carried with it)


class RedisFetchedImports:
    """One key per import, pass and mode, never expiring: a resumed pass finds its fetch again.
    A pass that carried an import over (cycle-passes.md § 11) reads it in the pass it came from until it saves its
    own: the data stays in one key, nothing is copied (since 2026-11-30).

    ponytail: the keys of abandoned or old passes stay (a few hundred kB each); delete them with their pass if Redis grows.
    A pass carrying data over keeps its source's keys alive: delete only keys no carried_over event points to.
    """

    def _key(self, pass_id: str, task: str) -> str:
        mode = "test" if current_test_mode() else "production"
        return KEY.format(mode=mode, pass_id=pass_id, task=task)

    @staticmethod
    def _pass_id() -> str:
        p = get_checkpoint_store().progress()["pass"]  # the pass shown: during a job, its active one
        return p["id"] if p else "-"

    def save(self, task: str, items: list[dict]) -> None:
        get_redis().set(self._key(self._pass_id(), task), json.dumps(items, default=str))

    def _find(self, task: str) -> tuple[str | None, str | None]:
        """(the pass a carried-over import is read from, else None; the task's JSON, else None)."""
        pass_id = self._pass_id()
        if (raw := get_redis().get(self._key(pass_id, task))) is not None or pass_id == "-":
            return None, raw
        for source in get_checkpoint_store().carried_from(pass_id, ITEM.get(task, task)):
            if (raw := get_redis().get(self._key(source, task))) is not None:
                return source, raw
        return None, None

    def load(self, task: str) -> list[dict]:
        raw = self._find(task)[1]
        return json.loads(raw) if raw else []

    def source(self, task: str) -> str | None:
        return self._find(task)[0]
