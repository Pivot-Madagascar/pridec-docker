"""Fixtures for the ETL and forecast CLI tests.

In-process (default tier)
    etl_script    run an etl/scripts/*.py file in this interpreter, in a tmp work dir, with a
                  clean environment; `etl_script.patch("pivot_dhis_tools.x")` swaps a library
                  function for an autospec mock (wrong arguments still fail).

Containers (--docker)
    mock_dhis2 / mock_pivot   MockAPI servers replaying tests/fixtures/mock_api/{dhis2,pivot}
    run_task                  `docker compose run` a task in a tmp work dir against the mocks

Live (--live)
    live_env      variables from .env.testcli (or --env-file), after a safety check
    run_live      `docker compose run` a task against the real instances
"""
import importlib
import runpy
import sys
from pathlib import Path
from unittest.mock import create_autospec
from urllib.parse import urlsplit

import pytest

from helpers import docker
from helpers.mock_api import MockAPI
from helpers.tasks import CONFIG_ENV_VARS, TASKS

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "etl" / "scripts"
FIXTURES = ROOT / "tests" / "fixtures"
MOCK_DIR = FIXTURES / "mock_api"
TEST_INPUTS = ROOT / "assets" / "test" / "inputs"   # simulated data, no real health data


# --------------------------------------------------------------------------------------------
# in-process
# --------------------------------------------------------------------------------------------

@pytest.fixture
def etl_script(tmp_path, monkeypatch):
    """etl_script("fetch_climate", "--help", env={...}) runs the script as __main__.

    Exceptions from the script propagate, so `pytest.raises` sees exactly what a user would get
    as a traceback (and a non-zero exit) from `python scripts/x.py`.
    """
    import dotenv
    # config.py's load_dotenv() would otherwise find the repo's real .env
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    for k in CONFIG_ENV_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.syspath_prepend(str(SCRIPTS))  # for `from config import ...`
    workdir = docker.prepare_workdir(tmp_path)
    monkeypatch.chdir(workdir)

    def run(task, *argv, env=None):
        script = SCRIPTS / (TASKS[task].script if task in TASKS else task)
        monkeypatch.delitem(sys.modules, "config", raising=False)  # config reads env at import
        for k, v in (env or {}).items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(sys, "argv", [str(script), *argv])
        return runpy.run_path(str(script), run_name="__main__")

    def patch(dotted, return_value=None, side_effect=None):
        module_name, name = dotted.rsplit(".", 1)
        module = importlib.import_module(module_name)
        mock = create_autospec(getattr(module, name), return_value=return_value,
                               side_effect=side_effect)
        monkeypatch.setattr(module, name, mock)
        return mock

    run.patch = patch
    run.workdir = workdir
    return run


@pytest.fixture
def test_inputs(tmp_path):
    """Copy the simulated forecast inputs from assets/test/inputs into <tmp>/input/."""
    import shutil
    workdir = docker.prepare_workdir(tmp_path)
    for f in TEST_INPUTS.iterdir():
        shutil.copy(f, workdir / "input" / f.name)
    return workdir


# --------------------------------------------------------------------------------------------
# containers against mock APIs
# --------------------------------------------------------------------------------------------

@pytest.fixture(scope="session")
def docker_images(request, tmp_path_factory):
    """Build pridec_etl:test and pridec_forecast:test once per session from the current source."""
    if not request.config.getoption("--no-build"):
        docker.build_images(tmp_path_factory.mktemp("build"))


@pytest.fixture
def mock_dhis2():
    server = MockAPI(MOCK_DIR / "dhis2").start()
    yield server
    server.stop()


@pytest.fixture
def mock_pivot():
    server = MockAPI(MOCK_DIR / "pivot").start()
    yield server
    server.stop()


@pytest.fixture
def run_task(tmp_path, docker_images, mock_dhis2):
    """run_task("etl", "fetch_geojson", env={...}) -> CompletedProcess. `run_task.workdir` is
    the dir mounted as /app (input/, output/). DHIS_URL/DHIS_TOKEN default to the mock.
    `stdin="y\\n"` answers a task's prompt; by default there is no input."""

    def run(service, task=None, *args, env=None, defaults=True, timeout=900, stdin=None):
        full_env = {"DHIS_URL": mock_dhis2.url, "DHIS_TOKEN": "d2pat_mock"} if defaults else {}
        full_env.update(env or {})
        return docker.run_task(tmp_path, service, task, args, full_env, timeout=timeout,
                               stdin=stdin)

    run.workdir = docker.prepare_workdir(tmp_path)
    return run


# --------------------------------------------------------------------------------------------
# live
# --------------------------------------------------------------------------------------------

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@pytest.fixture(scope="session")
def live_env(request):
    from dotenv import dotenv_values
    path = Path(request.config.getoption("--env-file"))
    if not path.exists():
        pytest.skip(f"{path} not found: copy tests/env.testcli.example to .env.testcli")
    env = {k: v for k, v in dotenv_values(path).items() if v is not None}
    host = urlsplit(env.get("DHIS_URL", "")).hostname
    # live tests write to DHIS2 (DRYRUN=false by default); refuse anything but a local instance
    # unless explicitly allowed
    if host not in LOCAL_HOSTS and env.get("LIVE_ALLOW_REMOTE_DHIS", "").lower() != "true":
        pytest.exit(f"Refusing live tests: DHIS_URL host {host!r} is not local. Set "
                    "LIVE_ALLOW_REMOTE_DHIS=true in the env file to allow it.", returncode=3)
    return env


@pytest.fixture(scope="module")
def run_live(tmp_path_factory, docker_images, live_env):
    """run_live("etl", "fetch_geojson", env={...overrides}) against the instances in live_env.

    Module-scoped: every live test in a file shares one work dir, so later steps (validate,
    forecast, post) use what earlier steps fetched. Copies the GEE key named by GEE_KEY_FILE
    (default: the repo's .gee-private-key.json) if it exists."""
    import shutil
    workdir = docker.prepare_workdir(tmp_path_factory.mktemp("live"))
    key = Path(live_env.get("GEE_KEY_FILE") or ROOT / ".gee-private-key.json")
    if not key.is_absolute():
        key = ROOT / key
    if key.exists():
        shutil.copy(key, workdir / ".gee-private-key.json")

    passthrough = set(CONFIG_ENV_VARS)

    def run(service, task=None, *args, env=None, timeout=1800):
        full_env = {k: v for k, v in live_env.items() if k in passthrough}
        full_env.update(env or {})
        return docker.run_task(workdir, service, task, args, full_env, timeout=timeout)

    run.workdir = workdir
    run.has_gee_key = key.exists()
    return run

