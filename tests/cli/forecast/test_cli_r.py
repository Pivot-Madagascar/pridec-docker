"""forecast/cli_r.sh: the forecast container entrypoint.

Help / unknown-task paths never reach R, so they also run in the default tier with host bash.
"""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / "forecast" / "cli_r.sh"
TASKS = {"validate_inputs": "01_validate-inputs.R", "forecast": "02_forecast.R",
         "report_only": "03_create-report.R"}


def test_task_table_matches_cli_r_sh():
    cases = dict(re.findall(r'^\s*"(\w+)"\)\s*\n\s*exec Rscript /app/(\S+)', CLI.read_text(),
                            flags=re.M))
    assert cases == TASKS


def test_scripts_exist_and_are_copied_into_image():
    dockerfile = (ROOT / "forecast" / "Dockerfile").read_text()
    for script in TASKS.values():
        assert (ROOT / "forecast" / script).exists()
        assert f"COPY {script}" in dockerfile


def run_local(*args):
    return subprocess.run(["bash", str(CLI), *args], capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("args", [(), ("-h",), ("--help",)], ids=["none", "-h", "--help"])
def test_usage_local(args):
    # regression: with no task, a bare `shift` under `set -e` exited 1 before printing usage
    proc = run_local(*args)
    assert proc.returncode == 0, proc.stderr
    assert "Available tasks:" in proc.stdout


def test_unknown_task_local():
    proc = run_local("not_a_task")
    assert proc.returncode == 1
    assert "Unknown forecast task 'not_a_task'" in proc.stdout


@pytest.mark.docker
@pytest.mark.parametrize("args", [(), ("-h",), ("--help",)], ids=["none", "-h", "--help"])
def test_usage_in_image(run_task, args):
    proc = run_task("forecast", *args, defaults=False)
    assert proc.returncode == 0, proc.stderr
    assert "Available tasks:" in proc.stdout


@pytest.mark.docker
def test_unknown_task_in_image(run_task):
    proc = run_task("forecast", "not_a_task", defaults=False)
    assert proc.returncode == 1


@pytest.mark.docker
@pytest.mark.parametrize("task", list(TASKS))
def test_task_help_in_image(run_task, task):
    if task == "report_only":
        pytest.skip("03_create-report.R takes no arguments, so it has no --help")
    proc = run_task("forecast", task, "--help", defaults=False)
    assert proc.returncode == 0, proc.stderr
    assert "Usage:" in proc.stdout
