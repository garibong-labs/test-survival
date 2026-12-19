# Importing and replaying

Reuse generated tests, developer baselines, or developer results from another experiment.

## Replaying archived generation

Create a separate replay experiment and edit its YAML to match the archived inputs and generator group names:

```sh
survival init /absolute/path/to/target-fork/experiments/replay
```

Import generated artifacts to replay them without new model calls:

```sh
survival import /absolute/path/to/target-fork/experiments/replay --from /absolute/path/to/reference --what generated
```

Optionally import the archived developer baseline:

```sh
survival import /absolute/path/to/target-fork/experiments/replay --from /absolute/path/to/reference --what dev-baseline
```

Run the replay:

```sh
survival run /absolute/path/to/target-fork/experiments/replay
```

Imports record copied-file hashes and synthesize round manifests from archived directories and funnels. See the [reference replay configuration](../examples/jsv-run2/experiment.yaml) for a complete example.

Both developer import modes preserve and checksum `dev/dev-unmapped-excluded.csv`
when present, remove a stale destination audit when the source has none, and refresh
anchor exclusion counts and notes immediately. Dependent scope, funnel, and report
outputs are invalidated so their disclosures are rebuilt even when prepare is reused.

## Reusing developer results

For weekly reruns, reuse completed developer measurements while regenerating LLM tests.
Prepare the destination first so both experiments have resolved anchors, commit
sequences, and frozen test snapshots, then import:

```sh
survival run /absolute/path/to/target-fork/experiments/weekly --until prepare
survival import /absolute/path/to/target-fork/experiments/weekly --from /absolute/path/to/previous-experiment --what dev-results
survival run /absolute/path/to/target-fork/experiments/weekly
```

For batch baselines, run the destination through `--until scope` before the
import instead of `--until prepare`. Batch evidence contains only the resolved
scope's lines, so both experiments must select the same classes and source
files. Legacy imports still require only preparation.

Before copying evidence, `dev-results` requires identical project repo paths,
anchor SHAs, ordered commit SHAs in `results/commits.csv`, `skip_untouched`, and
`dev/src-test-t` tree hashes (relative file paths and contents). It refuses an
incompatible import with the differing field named in the error. Result-affecting
runner/runtime settings, project module and test framework, baseline stability runs, `dev.unmapped`, and `dev.discovery`,
survival rules, and coverage settings must also match. Scheduling and host wiring
may differ. Archived generation/report options are not validated; unknown measurement
options are refused instead of silently assuming compatibility.
Saved compatibility manifests without `dev.unmapped` are treated as `error`; omitted `dev.discovery` is treated as `source`.
Batch manifests also record the resolved coverage scope; older batch manifests
without that proof must be reimported. Scope order and survey statistics may
differ. Scope changes after import, including reselection by the scope stage,
refuse reuse before imported denominators or coverage are used.
Changing the policy after import also refuses reuse until compatible evidence is imported
or the import is detached.

Every Dev group with the same name and denominator rule is reused. The import
retains the already-identical frozen test tree, copies shared baselines, maps each
matching group's denominator by name, and copies its raw survival, derived survival, coverage XML/line maps,
raw coverage, and anchor records (`results/raw/0-<group>.json`; a source measured with the removed `control` stage keeps them in `results/control/`, and the import moves them). Unmatched groups retain their denominators.
Scope and the counting at the end of generate retain the imported frozen populations. Survive and
cover skip imported Dev groups and run the remaining groups; report recomputes
aggregates from both imported and newly measured records.

`state/import.json` records the source experiment, compatibility values, groups,
file mappings, and checksums of the destination bytes. `state/prepare.json` records
the imported baseline, which prepare reuses after validating its compatibility and
checksum. Digest caches use file identity, size, mtime, and ctime, so unchanged files
are not repeatedly read during validation or progress refreshes. The source is
read-only and is not needed after the copy. Imported evidence is checked before reuse; missing, changed, or incompatible
records are refused instead of silently skipping a measurement. Use a completed
source with all records needed by the destination. `results/final-summary.json`
records the source under `imported_dev_results`. The import invalidates scope
and all later stage state so population summaries, LLM subsampling, funnels, and
reports are rebuilt using the imported baseline and denominators.
