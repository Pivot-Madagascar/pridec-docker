"""Top-level pytest options and test selection.

    pytest                          in-process tests only (no Docker, no network)
    pytest --docker                 + container tests against mock APIs
    pytest --live                   + live tests against the instances in .env.testcli
    pytest --docker --no-build      reuse the existing :test images instead of rebuilding
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def pytest_addoption(parser):
    group = parser.getgroup("pridec")
    group.addoption("--docker", action="store_true",
                    help="run tests marked `docker` (docker compose + mock APIs)")
    group.addoption("--live", action="store_true",
                    help="run tests marked `live` (real DHIS2/Pivot from --env-file)")
    group.addoption("--env-file", default=str(ROOT / ".env.testcli"),
                    help="env file for live tests and fixture recording (default: .env.testcli)")
    group.addoption("--no-build", action="store_true",
                    help="do not rebuild the pridec_*:test images before container tests")


def pytest_collection_modifyitems(config, items):
    # live tests also run containers, so --live implies the docker tier
    run_docker = config.getoption("--docker") or config.getoption("--live")
    run_live = config.getoption("--live")
    skip_docker = pytest.mark.skip(reason="container test: pass --docker to run")
    skip_live = pytest.mark.skip(reason="live test: pass --live to run")
    for item in items:
        if "live" in item.keywords and not run_live:
            item.add_marker(skip_live)
        elif "docker" in item.keywords and not run_docker:
            item.add_marker(skip_docker)
