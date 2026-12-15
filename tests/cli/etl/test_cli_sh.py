"""etl/cli.sh: the container entrypoint that maps `etl <task>` to a script.

The help / unknown-task paths never reach Python, so they also run in the default tier with the
host's /bin/sh. The docker tests check the same thing inside the built image, and that every
task's script is in the image and answers --help.
"""
import re
import subprocess
from pathlib import Path

import pytest

from helpers.tasks import TASKS

ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / "etl" / "cli.sh"


def cli_cases():
    """{task: script} from the case statement in cli.sh."""
    text = CLI.read_text()
    return dict(re.findall(r"^(\w+)\)\s*\n\s*python scripts/(\S+)", text, flags=re.M))


def test_task_table_matches_cli_sh():
    assert cli_cases() == {name: t.script for name, t in TASKS.items()}


def test_every_task_has_a_script():
    for task in TASKS.values():
        assert (ROOT / "etl" / "scripts" / task.script).exists(), task.script


def test_usage_lists_every_task():
    usage = CLI.read_text().split("Examples:")[0]
    for name in TASKS:
        assert re.search(rf"^\s*echo \"  {name}\b", usage, flags=re.M), name


def run_local(*args):
    return subprocess.run(["sh", str(CLI), *args], capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("args", [(), ("-h",), ("--help",)], ids=["none", "-h", "--help"])
def test_usage_local(args):
    proc = run_local(*args)
    assert proc.returncode == 0
    assert "Available tasks:" in proc.stdout


def test_unknown_task_local():
    proc = run_local("not_a_task")
    assert proc.returncode == 1
    assert "Unknown etl task: not_a_task" in proc.stdout


# --- inside the image -------------------------------------------------------------------------

@pytest.mark.docker
@pytest.mark.parametrize("args", [(), ("-h",), ("--help",)], ids=["none", "-h", "--help"])
def test_usage_in_image(run_task, args):
    proc = run_task("etl", *args, defaults=False)
    assert proc.returncode == 0, proc.stderr
    assert "Available tasks:" in proc.stdout


@pytest.mark.docker
def test_unknown_task_in_image(run_task):
    proc = run_task("etl", "not_a_task", defaults=False)
    assert proc.returncode == 1
    assert "Unknown etl task: not_a_task" in proc.stdout


@pytest.mark.docker
@pytest.mark.parametrize("task", list(TASKS))
def test_each_task_dispatches_in_image(run_task, task):
    proc = run_task("etl", task, "--help", defaults=False)
    assert proc.returncode == 0, proc.stderr
    assert f"Task: {TASKS[task].help_title}" in proc.stdout
