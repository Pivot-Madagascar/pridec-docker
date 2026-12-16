"""Re-record the mock API fixtures (tests/fixtures/mock_api) from real instances.

    test-venv/bin/python tests/tools/record_fixtures.py [--env-file .env.testcli] [--keep 5]

Runs the ETL tasks in their containers with DHIS_URL / PIVOT_URL pointed at a recording proxy
(helpers.mock_api.MockAPI in upstream mode), so the fixtures hold exactly the requests the
libraries really make. Responses are then made small and safe to commit:

* analytics / geojson responses keep only `--keep` orgUnits, and analytics `metaData` (names)
  is dropped;
* numeric analytics values are scrambled (x0.5-1.5, fixed seed) unless --no-scramble, so no
  real case counts are committed;
* e-mail addresses are replaced; request headers (tokens) are never written.

Tasks run with DRYRUN=true. update_key still writes to DHIS2 (its library ignores dryRun), so
point DHIS_URL at a local instance. build_analytics is not recorded (10-15 min): its existing
routes are kept, as are routes for any other endpoint that was not recorded this time.
"""
import argparse
import json
import random
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/ for `helpers`

from helpers import docker  # noqa: E402
from helpers.mock_api import MockAPI  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "tests" / "fixtures" / "mock_api"
FORECAST_STUB = {"dataValues": []}

# (task, needs Pivot) recorded in this order
DHIS_TASKS = ["fetch_geojson", "fetch_climate", "fetch_disease", "calc_CSB_alerts", "update_key",
              "post_forecast"]
PIVOT_TASKS = ["import_pivot_com", "import_pivot_csb"]
RECORDED_ENV = ["PARENT_OU", "OU_LEVEL", "DISEASE_CODE"]
VALUE_COLUMNS = {"value", "numerator", "denominator"}
EMAIL = re.compile(rb"[\w.+-]+@[\w-]+(\.[\w-]+)+")


# --- shrinking and scrubbing ------------------------------------------------------------------

class Shrinker:
    """Keeps the same `keep` orgUnits across all responses from one instance."""

    def __init__(self, keep=5, scramble=True, seed=8675309):
        self.keep = keep
        self.scramble = scramble
        self.rng = random.Random(seed)
        self.orgunits = None

    def _choose(self, ids):
        ids = sorted(set(ids))
        if self.orgunits is None or not (self.orgunits & set(ids)):
            self.orgunits = set(ids[: self.keep])
        return self.orgunits

    def geojson(self, data):
        features = data.get("features", [])
        polygons = [f for f in features
                    if (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")]
        keep = self._choose([f["id"] for f in polygons])
        others = [f for f in features if f not in polygons][:2]  # keeps the filter path tested
        return {**data, "features": [f for f in polygons if f["id"] in keep] + others}

    def analytics(self, data):
        names = [h["name"] for h in data.get("headers", [])]
        rows = data.get("rows", [])
        if "ou" in names and rows:
            i = names.index("ou")
            keep = self._choose([r[i] for r in rows])
            rows = [r for r in rows if r[i] in keep]
        if self.scramble:
            cols = [names.index(c) for c in VALUE_COLUMNS if c in names]
            rows = [[self._scramble(v) if j in cols else v for j, v in enumerate(r)] for r in rows]
        return {"headers": data.get("headers", []), "rows": rows}

    def _scramble(self, value):
        try:
            x = float(value)
        except (TypeError, ValueError):
            return value
        y = x * self.rng.uniform(0.5, 1.5)
        return str(round(y)) if x == int(x) else str(round(y, 4))


def shrink_body(path, body, shrinker):
    if path.endswith(".geojson") or path.endswith("/analytics.json"):
        try:
            data = json.loads(body)
        except ValueError:
            return body
        data = shrinker.geojson(data) if path.endswith(".geojson") else shrinker.analytics(data)
        body = json.dumps(data, indent=1).encode()
    return EMAIL.sub(b"user@example.org", body)


# --- requests -> routes -----------------------------------------------------------------------

def route_key(method, path, query):
    """(match dict, file name) identifying a request the way the replay server matches it."""
    stem = f"{method}_{path.strip('/').replace('/', '_')}"
    if path.endswith("/analytics.json"):
        dx = next((d for d in query.get("dimension", []) if d.startswith("dx:")), None)
        if dx:
            first = dx[3:].split(";")[0]
            return {"dimension": f"dx:{first}"}, f"{stem}__{first}.json"
    if path.rstrip("/").endswith(("/dataElements", "/dataElements.json", "/indicators.json")):
        flt = query.get("filter", [None])[0]
        if flt:
            slug = re.sub(r"[^A-Za-z0-9_]+", "_", flt.split(":")[-1])[:60]
            return {"filter": flt}, f"{stem}__{slug}.json"
    return {}, f"{stem}.json"


def write_fixtures(requests_log, out_dir, shrinker, recorded_with=None):
    """Turn a recording proxy's request log into routes.json + body files in out_dir.

    Routes recorded now replace earlier ones for the same path; routes for paths not recorded
    this time (e.g. build_analytics) are kept. Body files no longer referenced are removed.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    old = {"routes": []}
    if (out_dir / "routes.json").exists():
        old = json.loads((out_dir / "routes.json").read_text())

    new_routes, seen = {}, set()
    for r in requests_log:
        match, name = route_key(r["method"], r["path"], r["query"])
        body = shrink_body(r["path"], r["response"], shrinker)
        (out_dir / name).write_bytes(body)
        ctype = (r.get("content_type") or "application/json").split(";")[0]
        new_routes[(r["method"], r["path"], json.dumps(match, sort_keys=True))] = {
            "method": r["method"], "path": r["path"], **({"match": match} if match else {}),
            "status": r["status"], "body": name, "content_type": ctype}
        seen.add((r["method"], r["path"]))

    kept = [rt for rt in old["routes"] if (rt["method"], rt["path"]) not in seen]
    routes = kept + list(new_routes.values())
    spec = {"_note": "Recorded by tests/tools/record_fixtures.py; values are scrambled.",
            "_recorded_with": recorded_with or old.get("_recorded_with", {}),
            "routes": routes}
    (out_dir / "routes.json").write_text(json.dumps(spec, indent=1) + "\n")

    used = {rt["body"] for rt in routes if rt.get("body")} | {"routes.json"}
    for f in out_dir.iterdir():
        if f.is_file() and f.name not in used:
            f.unlink()
    return spec


# --- recording --------------------------------------------------------------------------------

def record(env, workdir, build=True, log=print):
    if build:
        log("building pridec_*:test images ...")
        docker.build_images(workdir)
    dhis = MockAPI(upstream=env["DHIS_URL"]).start()
    pivot = MockAPI(upstream=env["PIVOT_URL"]).start() if env.get("PIVOT_URL") else None
    try:
        base = {k: env[k] for k in ["DHIS_TOKEN", "PIVOT_TOKEN", *RECORDED_ENV] if env.get(k)}
        base.update(DHIS_URL=dhis.url, DRYRUN="true", LOG_LEVEL="INFO")
        if pivot:
            base["PIVOT_URL"] = pivot.url
        tasks = DHIS_TASKS + (PIVOT_TASKS if pivot else [])
        for task in tasks:
            if task == "post_forecast":
                (Path(workdir) / "output").mkdir(exist_ok=True)
                (Path(workdir) / "output/forecast.json").write_text(json.dumps(FORECAST_STUB))
            log(f"recording {task} ...")
            proc = docker.run_task(workdir, "etl", task, env=base, timeout=3600)
            if proc.returncode != 0:
                log(f"  {task} failed (exit {proc.returncode}); its responses are still kept:\n"
                    + proc.stderr[-2000:])
        return dhis.requests, (pivot.requests if pivot else [])
    finally:
        dhis.stop()
        if pivot:
            pivot.stop()


def main(argv=None):
    from dotenv import dotenv_values
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env-file", default=str(ROOT / ".env.testcli"))
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--keep", type=int, default=5, help="orgUnits to keep per instance")
    parser.add_argument("--no-scramble", action="store_true",
                        help="keep real values (do not commit the result)")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args(argv)

    env = {k: v for k, v in dotenv_values(args.env_file).items() if v}
    missing = [k for k in ["DHIS_URL", "DHIS_TOKEN", *RECORDED_ENV] if not env.get(k)]
    if missing:
        parser.error(f"{args.env_file} is missing {missing}")

    with tempfile.TemporaryDirectory() as tmp:
        dhis_log, pivot_log = record(env, tmp, build=not args.no_build)
    out = Path(args.out)
    recorded_with = {k: env[k] for k in RECORDED_ENV}
    write_fixtures(dhis_log, out / "dhis2", Shrinker(args.keep, not args.no_scramble),
                   recorded_with)
    if pivot_log:
        write_fixtures(pivot_log, out / "pivot", Shrinker(args.keep, not args.no_scramble))
    print(f"wrote {len(dhis_log)} DHIS2 and {len(pivot_log)} Pivot responses to {out}")
    print("Review the diff before committing; then run `pytest --docker`.")


if __name__ == "__main__":
    main()
