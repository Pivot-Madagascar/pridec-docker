"""etl/scripts/config.py: how environment variables become the values every ETL script uses."""
import importlib
import logging
import sys
from pathlib import Path

import pytest

from helpers.tasks import CONFIG_ENV_VARS

SCRIPTS = Path(__file__).resolve().parents[3] / "etl" / "scripts"


@pytest.fixture
def load_config(monkeypatch):
    """load_config(env) -> a freshly imported config module that saw only `env`."""
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    monkeypatch.syspath_prepend(str(SCRIPTS))

    def load(env=None):
        for k in CONFIG_ENV_VARS:
            monkeypatch.delenv(k, raising=False)
        for k, v in (env or {}).items():
            monkeypatch.setenv(k, v)
        monkeypatch.delitem(sys.modules, "config", raising=False)
        return importlib.import_module("config")

    yield load
    sys.modules.pop("config", None)


# --- DRYRUN: anything but "false" must stay a dry run ---------------------------------------

@pytest.mark.parametrize("value, expected", [
    (None, True), ("true", True), ("True", True), ("", True),
    ("0", True), ("no", True),            # only the word "false" turns dry run off
    ("false", False), ("FALSE", False), ("False", False),
])
def test_dryrun(load_config, value, expected):
    config = load_config({} if value is None else {"DRYRUN": value})
    assert config.dryRun is expected


def test_lowercase_dryrun_name_is_ignored(load_config):
    # env var names are case-sensitive: `dryRun=false` (as the old .env.example had) does nothing
    config = load_config({"dryRun": "false"})
    assert config.dryRun is True


# --- URLs and pass-through values -----------------------------------------------------------

@pytest.mark.parametrize("name, attr", [("DHIS_URL", "DHIS_URL"), ("PIVOT_URL", "PIVOT_URL")])
@pytest.mark.parametrize("raw, expected", [
    ("http://x.test", "http://x.test"),
    ("http://x.test/", "http://x.test"),
    ("http://x.test/dhis//", "http://x.test/dhis"),
])
def test_url_trailing_slash_stripped(load_config, name, attr, raw, expected):
    assert getattr(load_config({name: raw}), attr) == expected


def test_unset_values_are_none(load_config):
    config = load_config()
    for attr in ["DHIS_URL", "DHIS_TOKEN", "DHIS_USER", "DHIS_PWD", "PIVOT_URL", "PIVOT_TOKEN",
                 "PARENT_OU", "OU_LEVEL", "DISEASE_CODE", "ALERT_NAME", "ALERT_FOCAL_DATE",
                 "GEE_PROJECT", "GEE_SERVICE_ACCOUNT"]:
        assert getattr(config, attr) is None, attr


def test_values_passed_through_unchanged(load_config):
    env = {"DHIS_TOKEN": "d2pat_x", "DHIS_USER": "u", "DHIS_PWD": "p", "PIVOT_TOKEN": "d2pat_y",
           "PARENT_OU": "VtP4BdCeXIo", "OU_LEVEL": "6", "DISEASE_CODE": "pridec_historic_COMMalaria",
           "ALERT_NAME": "COMRespinfVigilance", "ALERT_FOCAL_DATE": "202607",
           "GEE_PROJECT": "proj", "GEE_SERVICE_ACCOUNT": "sa@proj.iam.gserviceaccount.com"}
    config = load_config(env)
    for k, v in env.items():
        assert getattr(config, k) == v, k


@pytest.mark.parametrize("raw, expected", [("debug", "DEBUG"), ("Warning", "WARNING"),
                                           (None, "INFO")])
def test_log_level(load_config, raw, expected):
    assert load_config({} if raw is None else {"LOG_LEVEL": raw}).LOG_LEVEL == expected


# --- GEE_VARIABLES ----------------------------------------------------------------------------

def test_gee_variables_split_and_trimmed(load_config):
    config = load_config({"GEE_VARIABLES": " pridec_climate_evi, pridec_climate_mndwi ,,"})
    assert config.GEE_VARIABLES == ["pridec_climate_evi", "pridec_climate_mndwi"]


@pytest.mark.parametrize("raw", [None, "", " , "])
def test_gee_variables_default_to_all(load_config, raw):
    from pridec_gee import AVAILABLE_VARIABLES
    config = load_config({} if raw is None else {"GEE_VARIABLES": raw})
    assert config.GEE_VARIABLES == AVAILABLE_VARIABLES


# --- check_envvars ----------------------------------------------------------------------------

def test_check_envvars_passes_when_all_set(load_config):
    assert load_config().check_envvars({"A": "x", "B": "0"}) is None


@pytest.mark.parametrize("bad", [None, ""])
def test_check_envvars_names_the_missing_variable(load_config, bad):
    with pytest.raises(EnvironmentError, match="'B' is missing"):
        load_config().check_envvars({"A": "x", "B": bad})


# --- .env file loading ------------------------------------------------------------------------

def test_real_environment_wins_over_env_file(monkeypatch, tmp_path):
    """config.py calls load_dotenv(override=False): values from `docker run -e` / the shell
    must not be replaced by a stale .env, but missing ones are filled from it."""
    import dotenv
    real_load = dotenv.load_dotenv
    env_file = tmp_path / ".env"
    env_file.write_text("DHIS_URL=http://from-file.test\nPARENT_OU=FROMFILE\n")
    calls = []

    def load_from_tmp(*args, **kwargs):
        calls.append(kwargs)
        return real_load(env_file, **kwargs)

    monkeypatch.setattr(dotenv, "load_dotenv", load_from_tmp)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    for k in CONFIG_ENV_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DHIS_URL", "http://from-shell.test")
    monkeypatch.delitem(sys.modules, "config", raising=False)
    try:
        config = importlib.import_module("config")
        assert calls == [{"override": False}]
        assert config.DHIS_URL == "http://from-shell.test"
        assert config.PARENT_OU == "FROMFILE"
    finally:
        sys.modules.pop("config", None)
        monkeypatch.delenv("PARENT_OU", raising=False)  # load_dotenv set it in os.environ


# --- setup_logging ----------------------------------------------------------------------------

@pytest.mark.parametrize("raw, level", [("DEBUG", logging.DEBUG), ("ERROR", logging.ERROR),
                                        ("NOT_A_LEVEL", logging.INFO)])
def test_setup_logging_uses_log_level(load_config, raw, level):
    root = logging.getLogger()
    saved = root.level, root.handlers[:]
    try:
        load_config({"LOG_LEVEL": raw}).setup_logging()
        assert root.level == level
    finally:
        root.setLevel(saved[0])
        root.handlers[:] = saved[1]
