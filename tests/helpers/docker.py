"""Run pridec CLI tasks exactly as a user would: `docker compose run <service> <task>`.

Each run gets its own work directory (HOST_PWD) with input/ and output/, so compose's bind
mounts point at the test's tmp dir and never at the repo's real input/output folders. The
repo's .env is not read: an empty --env-file replaces it, and HOST_PWD/.env does not exist, so
a container only sees the variables a test passes explicitly.
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILES = [ROOT / "compose.yaml", ROOT / "tests" / "compose.test.yaml"]


def compose_cmd(workdir):
    empty_env = Path(workdir) / ".compose-empty.env"
    empty_env.touch()
    cmd = ["docker", "compose", "--env-file", str(empty_env)]
    for f in COMPOSE_FILES:
        cmd += ["-f", str(f)]
    return cmd


def build_images(workdir, services=("etl", "forecast")):
    proc = subprocess.run([*compose_cmd(workdir), "build", *services],
                          capture_output=True, text=True, timeout=3600)
    if proc.returncode != 0:
        raise RuntimeError(f"docker compose build failed:\n{proc.stdout}\n{proc.stderr}")


def prepare_workdir(workdir):
    workdir = Path(workdir)
    (workdir / "input").mkdir(parents=True, exist_ok=True)
    (workdir / "output").mkdir(parents=True, exist_ok=True)
    key = workdir / ".gee-private-key.json"
    if not key.exists():
        key.write_text("{}")  # compose bind-mounts it with create_host_path: false, so it must exist
    return workdir


def run_task(workdir, service, task=None, args=(), env=None, timeout=900, stdin=None):
    """Return the CompletedProcess of `docker compose run --rm <service> <task> <args>`.

    Values in `env` reach the container as `-e NAME` with the value taken from this process's
    environment, so tokens are not visible in the process list.

    `stdin` is text typed at the task's prompts, e.g. "y\\n". By default there is no input, as in
    an unattended run.
    """
    workdir = prepare_workdir(workdir)
    env = {k: str(v) for k, v in (env or {}).items()}
    cmd = [*compose_cmd(workdir), "run", "--rm", "-T", "--user", f"{os.getuid()}:{os.getgid()}",
           "-e", "HOME=/tmp"]  # non-root user has no writable home; R/quarto need one
    for k in env:
        cmd += ["-e", k]
    cmd += [service]
    if task is not None:
        cmd += [task]
    cmd += list(args)
    proc_env = {**os.environ, **env, "HOST_PWD": str(workdir)}
    stdin_arg = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
    return subprocess.run(cmd, cwd=workdir, env=proc_env, **stdin_arg,
                          capture_output=True, text=True, timeout=timeout)
