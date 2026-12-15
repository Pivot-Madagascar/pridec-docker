# Tests for the ETL and forecast CLI

Tests for the scripts behind `docker compose run etl <task>` and `docker compose run forecast <task>`
(`etl/cli.sh`, `forecast/cli_r.sh`). There are no tests for `etlhub/`, `etlui/` or the `*_etlhub.py` scripts.

## Running

One-time setup, from the repo root:

```sh
python -m venv test-venv
test-venv/bin/pip install -r tests/requirements.txt   # also installs etl/requirements.txt
```

| Command | What runs | Needs | Time |
|---|---|---|---|
| `test-venv/bin/pytest` | in-process tests | nothing (no Docker, no network) | seconds |
| `test-venv/bin/pytest --docker` | + containers against mock APIs | Docker, `mvevans89/geolight` base image | ~3 min |
| `test-venv/bin/pytest --live` | + every task against real instances | `.env.testcli`, local DHIS2 | 15-30 min |

`--docker` first builds `pridec_etl:test` and `pridec_forecast:test` from the current source
(`tests/compose.test.yaml`), so the tests never run a stale image or touch the release tags.
Add `--no-build` to reuse the existing images.

GitHub Actions (`.github/workflows/tests.yml`) runs the default tier on every push and pull request.

## The three tiers

**In-process** (`tests/cli/etl/test_config.py`, `test_scripts.py`, `test_validate_inputs.py`,
plus the non-Docker parts of `test_cli_sh.py` / `forecast/test_cli_r.py`)

- `config.py`: how each environment variable becomes a setting (`DRYRUN`, URL slashes,
  `GEE_VARIABLES`, `.env` precedence, logging).
- Every ETL script, driven from one table (`tests/helpers/tasks.py`): `--help` needs no env vars;
  each missing or empty required variable stops the script before any API call; settings reach
  the library function with the right arguments; library errors fail the task and write no output.
  The library functions are replaced with `autospec` mocks, so a call with arguments the real
  `pivot_dhis_tools` / `pridec_gee` function does not accept still fails.
- The Python input validator, on the simulated data in `assets/test/inputs`.

**Containers** (`--docker`): `test_docker_tasks.py`, `forecast/test_*.py`

- Each task runs through `docker compose run`, as a user runs it, against mock DHIS2 and Pivot
  servers (`tests/helpers/mock_api.py`). The mocks replay `tests/fixtures/mock_api/` and log every
  request, so tests check the endpoints, the token sent, the `dryRun` flag, and that a read-only
  task never writes.
- Environment passing through compose: `HOST_PWD/.env`, `-e` overriding it, and missing variables.
- Failures: 401/500 responses, an unreachable server, missing input files.
- Forecast: R `validate_inputs`, `forecast` and `report_only` on `assets/test/inputs`, and a
  forecast run from inputs validated by the Python `etl validate_inputs`.

**Live** (`--live`): `tests/cli/test_live.py`

One run of every CLI task against the instances in `.env.testcli`, in workflow order:
fetch → validate → forecast → alerts → post, then `calc_CSB_alerts`, `build_analytics`,
`update_key`, `import_pivot_*` and `import_gee`. A step whose input an earlier step did not
produce is skipped, not failed.

Live tests **write to DHIS2** (`DRYRUN=false` in the template) and refuse to run unless
`DHIS_URL` is `localhost`. Set `LIVE_ALLOW_REMOTE_DHIS=true` to override. `PIVOT_URL` is only
read from.

```sh
cp tests/env.testcli.example .env.testcli   # then fill in tokens and URLs
d2 cluster up pridec_202607                 # or any local PRIDE-C instance
test-venv/bin/pytest --live tests/cli/test_live.py
```

## Mock API fixtures

`tests/fixtures/mock_api/{dhis2,pivot}/routes.json` maps requests to response files. A route can
require a query parameter to contain some text (e.g. `"match": {"dimension": "dx:abc"}`); the
most specific match wins and unmatched requests get a 404. `_recorded_with` holds the
`PARENT_OU` / `OU_LEVEL` / `DISEASE_CODE` the fixtures belong to, and the container tests use those values.

The fixtures in the repo now are hand-written seeds. To replace them with responses recorded from
your local instance:

```sh
test-venv/bin/python tests/tools/record_fixtures.py   # reads .env.testcli
git diff tests/fixtures/mock_api                       # review before committing
test-venv/bin/pytest --docker
```

The recorder runs the tasks with `DRYRUN=true` through a recording proxy. It keeps 5 orgUnits
(`--keep`), drops analytics `metaData` (names), scrambles numeric values (`--no-scramble` to
keep the real ones, but don't commit that), and replaces e-mail addresses. Tokens are never written.
`update_key` still writes to DHIS2 (see known issues below). `build_analytics` is not recorded;
its seed routes are kept.

In a test, `mock_dhis2.fail("GET", "/api/analytics.json", status=500)` makes one endpoint fail,
and `mock_dhis2.add_route(...)` adds a one-off response.

## Adding a CLI task

1. Add it to `etl/cli.sh` (both the `case` and the usage text). `test_cli_sh.py` fails until step 2 is done.
2. Add a `Task(...)` to `tests/helpers/tasks.py`: its required env vars, library calls and files.
3. Add its expected library arguments to `expected_calls()` in `test_scripts.py`.
4. Add a container test in `test_docker_tasks.py` (record fixtures if it calls new endpoints), and
   a live test in `test_live.py`.

## Known issues the tests record

These are marked `xfail(strict=True)`. They are reported but don't fail the run, and they start
failing as soon as the bug is fixed, so the marker gets removed.

- `etl/scripts/validate_inputs.py`: a missing column (e.g. `period` in `external_data`) is
  recorded as an error, but validation carries on and crashes with a `KeyError`. The CLI then exits 1
  with a traceback instead of 2 with the message.
- `pivot_dhis_tools.update_dataStoreKey` (`update_key`) ignores `dryRun` and always sends the PUT,
  and it logs HTTP errors without raising, so a failed update exits 0. Both need fixing in
  `pivot_dhis_tools`.
