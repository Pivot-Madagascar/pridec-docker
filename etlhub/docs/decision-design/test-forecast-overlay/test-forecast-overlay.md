# Test forecast on the imported data (test mode)

> **Status: implemented 2026-11-30.** Owner's choices of 2026-11-30 in § 3.

## 1. Need

In test mode every job is a dry run (DRYRUN = TEST MODE, [../dry-run/dry-run.md](../dry-run/dry-run.md)): the imports
(Pivot approval, GEE) post nothing and `build_analytics` is skipped. `fetch_disease` and `fetch_climate` read DHIS2's
analytics, so before this change a test forecast ran on what DHIS2 already held (the last production imports), never
on the data imported in the test pass. The need: the test forecast uses the imported data, kept in Redis, merged with
the history read from the target DHIS2, with no POST to DHIS2.

## 2. What happens

| Job (test mode) | Change |
|---|---|
| `import_gee` | After its dry-run posts, keeps the values of each variable `imported` in `FetchedImports` under `import_gee_values` (per pass and mode). A new import replaces its own variables' values and keeps the others' (as `CREATE_AND_UPDATE` keeps them in DHIS2). Production keeps no values. |
| `import_pivot_com` / `_csb` | Nothing: their fetch is already in Redis (`pivot_fetched:test:<pass>:<task>`). |
| `fetch_disease` | After the fetch from DHIS2, `etl_use_cases.overlay_test_imports` lays the Pivot element of the run's `DISEASE_CODE` over the file: a Redis value replaces DHIS2's for its `(orgUnit, period, dataElement)`, the others are added. Every element fetched counts, approved or not (§ 3). |
| `fetch_climate` | Same with the GEE values, for a level-6 run (ADJ, COM) only. |
| everything else | Unchanged. Production is unchanged. |

The merged file is then moved to `test/input` (`_into_mode_folder`), where `validate_inputs` and the forecast read it.
The job's log says how many values were replaced and added, or why nothing was laid over.

## 3. Owner's choices (2026-11-30)

1. **CSB runs (level 5): no GEE overlay.** DHIS2 aggregates the level-6 GEE values to level 5 by each element's
   aggregation type; not reproduced. A CSB run's climate is DHIS2's only, with a warning in the job's log.
2. **Pivot: the elements in Redis replace DHIS2's**, whether approved or not.
3. **`pridec_historic_ADJ*`: not changed.** No import fills them; DHIS2's values only.

## 4. Limits

- The overlay puts raw values over analytics values. It is exact while each `pridec_historic_*` element has one
  category option combo (Pivot posts `pridec_COC_u5`) and its zeros are stored (`zeroIsSignificant`). If either is
  false, DHIS2's analytics after a real post would differ (a total over several combos; a 0 not stored, so absent).
  Not checked on a DHIS2 (`ponytail:` in `overlay_test_imports`).
- `import_gee_values` stays in Redis with its pass, as the Pivot keys do (`fetched_imports.py`).

## 5. Carried-over imports (2026-11-30)

A pass whose imports were **carried over** from another pass (`cycle-passes.md` § 11) has no Redis key of its own for
them. `RedisFetchedImports.load` then reads the key of the pass the import came from: `CheckpointStore.carried_from`
follows the `carried_over` events (`from_pass`) back, through a pass that carried it itself, to the first pass holding
the data. `import_gee_values` follows its item, `import_gee`. Nothing is copied: once the pass saves its own (a
relaunch, the approval marking its elements), its key wins. This also fills the approval table of a carried pass.
Same mode only (each mode has its own store and keys).

Owner's choices of 2026-11-30:
- **A failed relaunch keeps the link and says so (option C).** A relaunch that fails before saving leaves the pass
  reading the source's data, as DHIS2 still holds it; the gate blocks `approve_imports` and every forecast job until
  the import succeeds, so the data can only be shown. `GET /pipeline/imports/fetched` gives `from_pass` per import
  (`FetchedImports.source`), and etlui's approval dialog shows "Carried over from pass X" under the import's title.
  GEE needs nothing: an import_gee relaunch saves its own states at once; only its values may still come from the
  source pass (kept for the variables not imported again, as in DHIS2).
- **No Redis cleanup (option A)**: measure first. A cleanup, if one is needed, must keep the keys a `carried_over`
  event points to; carry-over stays inside a cycle, so deleting by old cycle is safe for it.

## 6. Check

`tests/test_test_overlay.py` (overlay, ADJ, level 5, production, empty pass) and `tests/test_gee_import.py` (values
kept in a dry run only), `test_fetched_imports.py` and `test_checkpoint_store.py` (carried-over imports).
