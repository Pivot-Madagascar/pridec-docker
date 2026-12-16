"""One table of every ETL CLI task, shared by the in-process, Docker and live tests.

Keep it in step with etl/cli.sh: test_cli_sh.py fails if a task is added there and not here.
The *_etlhub.py scripts are run by etlhub, not the CLI, and are deliberately not listed.
"""
from dataclasses import dataclass, field

# every env var etl/scripts/config.py reads; tests clear all of them before each run
CONFIG_ENV_VARS = [
    "DRYRUN", "LOG_LEVEL", "DHIS_URL", "DHIS_TOKEN", "DHIS_USER", "DHIS_PWD",
    "PIVOT_URL", "PIVOT_TOKEN", "PARENT_OU", "OU_LEVEL", "DISEASE_CODE",
    "ALERT_NAME", "ALERT_FOCAL_DATE", "GEE_PROJECT", "GEE_SERVICE_ACCOUNT", "GEE_VARIABLES",
]


@dataclass(frozen=True)
class Task:
    cli: str                     # name passed to `docker compose run etl <cli>`
    script: str                  # file in etl/scripts/
    help_title: str              # "Task: <help_title>" printed by --help
    required_env: tuple = ()     # must make the script fail with EnvironmentError when missing
    calls: tuple = ()            # "module.function" library calls the script makes, in order
    needs_files: tuple = ()      # input files (relative to the work dir) the script reads
    writes_files: tuple = ()     # files the script writes on success
    dhis_writes: bool = False    # sends POST/PUT to DHIS2
    extra: dict = field(default_factory=dict)


TASKS = {t.cli: t for t in [
    Task("import_gee", "import_gee.py", "import_gee",
         required_env=("DHIS_TOKEN", "DHIS_URL", "PARENT_OU", "GEE_SERVICE_ACCOUNT"),
         calls=("pridec_gee.import_pridec_climate",),
         needs_files=(".gee-private-key.json",), dhis_writes=True),
    Task("import_pivot_com", "import_pivot_COM.py", "import_pivot_COM",
         required_env=("DHIS_TOKEN", "DHIS_URL", "PIVOT_TOKEN", "PIVOT_URL"),
         calls=("pivot_dhis_tools.import_pivot_com",), dhis_writes=True),
    Task("import_pivot_csb", "import_pivot_CSB.py", "import_pivot_CSB",
         required_env=("DHIS_TOKEN", "DHIS_URL", "PIVOT_TOKEN", "PIVOT_URL"),
         calls=("pivot_dhis_tools.import_pivot_csb",), dhis_writes=True),
    Task("fetch_climate", "fetch_pridec_climate.py", "fetch_pridec_climate",
         required_env=("DHIS_TOKEN", "DHIS_URL", "PARENT_OU", "OU_LEVEL"),
         calls=("pivot_dhis_tools.pridec_fetch_climate",),
         writes_files=("input/climate_data.json",)),
    Task("fetch_disease", "fetch_pridec_disease.py", "fetch_pridec_disease",
         required_env=("DHIS_TOKEN", "DHIS_URL", "PARENT_OU", "OU_LEVEL", "DISEASE_CODE"),
         calls=("pivot_dhis_tools.pridec_fetch_disease",),
         writes_files=("input/disease_data.json",)),
    Task("fetch_geojson", "fetch_pridec_geojson.py", "fetch_pridec_geojson",
         required_env=("DHIS_TOKEN", "DHIS_URL", "PARENT_OU", "OU_LEVEL"),
         calls=("pridec_gee.get_dhis_geojson",),
         writes_files=("input/orgUnit_poly.geojson",)),
    Task("build_analytics", "build_analytics.py", "build_analytics",
         required_env=("DHIS_TOKEN", "DHIS_URL"),
         calls=("pivot_dhis_tools.launch_analytics",), dhis_writes=True),
    Task("validate_inputs", "validate_inputs.py", "validate_inputs",
         needs_files=("input/config.json", "input/external_data.csv", "input/disease_data.json",
                      "input/climate_data.json", "input/orgUnit_poly.geojson"),
         writes_files=("input/config_valid.json", "input/input_valid.json",
                       "input/polygon_valid.geojson")),
    Task("post_forecast", "post_forecast.py", "post_forecast",
         required_env=("DHIS_TOKEN", "DHIS_URL"),
         calls=("pivot_dhis_tools.post_dataElements",),
         needs_files=("output/forecast.json",), dhis_writes=True),
    Task("calc_CSB_alerts", "calc_CSB_alerts.py", "calc_CSB_alerts",
         required_env=("DHIS_TOKEN", "DHIS_URL"),
         calls=("pivot_dhis_tools.pridec_calc_CSB_alerts", "pivot_dhis_tools.post_dataElements"),
         dhis_writes=True),
    Task("calc_orgUnit_alerts", "calc_orgUnit_alerts.py", "calc_orgUnit_alerts",
         required_env=("PARENT_OU", "OU_LEVEL", "DISEASE_CODE", "ALERT_NAME"),
         calls=("pivot_dhis_tools.pridec_calc_orgUnit_alerts",),
         needs_files=("input/disease_data.json", "output/forecast.json"),
         writes_files=("output/alerts.json",)),
    Task("update_key", "update_pridec_key.py", "update_pridec_key",
         required_env=("DHIS_TOKEN", "DHIS_URL"),
         calls=("pivot_dhis_tools.pridec_update_key",), dhis_writes=True),
]}

# a value for every env var any task needs; tests drop one at a time to check the error path
FULL_ENV = {
    "DHIS_URL": "http://dhis.test/",          # trailing slash: config.py should strip it
    "DHIS_TOKEN": "d2pat_dhis",
    "PIVOT_URL": "http://pivot.test/",
    "PIVOT_TOKEN": "d2pat_pivot",
    "PARENT_OU": "ROOT0000001",
    "OU_LEVEL": "5",
    "DISEASE_CODE": "pridec_historic_CSBMalaria",
    "ALERT_NAME": "CSBMalariaVigilance",
    "GEE_SERVICE_ACCOUNT": "sa@project.iam.gserviceaccount.com",
}
