# Archiving and storage

Archive a finished experiment, and how the tool keeps, releases and compresses working files.

## Archiving finished experiments

Set `archive.destination` in the [user tool settings](tool-settings.md),
or pass an existing destination root with `--dest`:

```sh
survival archive /path/to/fork/experiments/finished --dest /path/to/Drive/archives --dry-run
survival archive /path/to/fork/experiments/finished --dest /path/to/Drive/archives --prune
```

The command writes one ZIP beside the fork, verifies its CRCs, entry count and
uncompressed size, then copies it in chunks through a `.partial` file into
`<dest>/<fork>/<fork>__<experiment>__<UTC-date>.zip`. Existing names get `-2`,
`-3`, etc. The destination SHA-256 must match before local pruning is allowed.
A manifest sidecar and `archive-index.csv` record the archive and its checksum.
The local temporary ZIP is removed after the operation.

By default, build caches, checkouts, top-level `work/`, and policy pool `work/`
directories are excluded. `--include-work` keeps the work directories while
still excluding regenerable caches inside them. All `generated/` contents,
including policy-pool outputs, are preserved. Pool group/index names are evidence
identities even when named `target` or `work`.
Archive creation prunes excluded directories without traversing them;
`--dry-run` scans them for exact per-entry file counts and bytes and writes nothing.

`--prune` asks you to type the experiment folder name; `--yes` skips that prompt.
With `--prune`, an archive already listed in `archive-index.csv` for the same
experiment is reused instead of writing a second ZIP when its contents are
identical: same exclusion rules, same member names, sizes and CRC-32 values, and a
destination SHA-256 matching the index and sidecar. The current files are read
once for the comparison; nothing is compressed or copied. Any difference, or a
damaged or missing earlier archive, writes a new ZIP as before. `--new-zip`
always writes a new one. The usual flow is a plain `survival archive` when the
run finishes and `--prune` after reporting.
Pruning removes untracked and ignored files, including excluded scratch, and
preserves every Git-tracked path and acquired run lock (with its parent directories).
Lock files remain permanently so another run cannot lock a replacement inode
while pruning is in progress. It leaves `ARCHIVED.json`, so
`survival status <experiment>` prints the archive destination even after state
and configuration files are removed. Restoring evidence, initializing, or resuming
supersedes that status when configuration/state files are added or changed.
Without `--prune`, all local evidence stays. Running experiments and held run
locks block archiving, including dry runs. Directly archiving a policy pool also
guards its coordinator through `state/run-owner.json`; invalid ownership records
or unavailable owner locks require archiving the owning experiment instead.
Present but invalid ownership records, including JSON `null`, are rejected.
Symlinks are stored as links without copying external JSON into manifests, and
descriptor-based pruning prevents directory-to-symlink swaps from redirecting deletion.

See [Archives](result-formats.md#archives) for the complete layout and
verification details. A verified file in Google Drive for desktop is verified
through the local filesystem; this command does not query remote upload status.

## Checkout lifetime

Prepare keeps successful per-index checkouts for survival and coverage. Each is
released after its last consumer validates the saved results: coverage (including
skipped-commit predecessor aliases), otherwise survival. Batch survival releases an index after its raw and scope-line
projections are validated; its cover stage needs no checkout. Policy indices wait for
their last window/regeneration batch. An uninterrupted run builds each index
once. Failed or interrupted work stays available. Restoration preserves the original build record/logs and
stops on a SHA, dependency or build-verdict disagreement. Changing build inputs
instead creates a new build record and preserves prior records in
`results/build-history/`, with separate logs for each replacement attempt.
Retained legacy checkouts keep their classpaths for later baseline inventory. See
[checkout lifetime and restoration](result-formats.md#checkout-lifetime-and-restoration).
Dependency verification stores JSON separately from command diagnostics, including
Docker Compose startup messages.

## Keeping work files

Use `survival run EXP_DIR --keep-work` or `survival policy run EXP_DIR --keep-work`
to retain successful working files for inspection. Default cleanup preserves
failed evidence, model outputs, compiler caches, force histories, and KTester
completion records. `results/work-cleanup.json` reports scratch bytes removed and
failed subtrees retained; see [scratch cleanup](result-formats.md#successful-stage-scratch-cleanup).

## KTester round reuse

After KTester cleanup, increasing `rounds.max` reuses completed archived rounds
without repeating model calls. Report regeneration refreshes the retained
completion record, including when an older cleanup removed dataset metadata.

Lowering `rounds.max` uses only archived rounds numbered at or below the new
maximum. Completed retained rounds are reused without model calls or credential
access; `rounds.json` is rebuilt with the active rounds and stopping reason.
Higher round archives stay untouched on disk as evidence and are left out of
screening, funnels, frozen denominators, policy pools, progress and reports.

## Compile history

Compiler history uses one append-only gzip journal per index instead of one
folder per javac call. Start/finish records preserve interrupted calls, failed
compiler output stays complete, and legacy event folders remain readable. See
[compile-event journals](result-formats.md#compressed-compile-event-journal).

## Compressed results

Large coverage XML/lines, raw measurement JSON and per-method developer coverage
are written as `.gz`, including inside policy pools. Logical record paths keep
their original names; built-in status, reports, imports and policy readers accept
both plain and compressed results. Use `gzip -dc FILE.gz` for external tools.
Summary CSV/JSON, state, report/Sheets inputs and `generated/` retain their formats.
