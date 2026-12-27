# Regeneration policies

Policies run after a completed baseline; both legacy and batch baselines are accepted. The baseline's survival and coverage must both come from the per-commit rule: a baseline whose `survival.csv` or `changed-lines.csv` has the columns of the removed cumulative rule, or whose cover stage is not completed for its current configuration, is refused. A baseline finished while the removed `control` stage measured `t` (up to tool commit `4cc0b43`, with its anchor records in `results/control/`) is accepted with the cover hash of that time, including one whose configuration wrote `survival.control_failures` before the key was removed from it. Row `#0` of the baseline must hold every member of a group: for a baseline of this tool the group's methods passing at `t`, all passing there; for a baseline finished while `screen` was a stage, its screened population, passing or broken (a method broken at `#0` recovers in segment 1 like at any other commit). Policy outputs use a separate
experiment directory from the read-only baseline. Add a `policies` section to a new experiment's
`experiment.yaml` (the ordinary experiment settings are still required). Paths in
`baseline` and `baseline_config` resolve relative to `project.repo`.

```yaml
policies:
  baseline: experiments/commit-survival
  baseline_config: null
  regenerate_developer: false   # default true for compatibility
  groups: [dev-scope, ktester, ouedraogo]
  releases: ["1.5.0", "2.0.0"]
  threshold: 0.5
  max_threshold_triggers: 1
  generator_overrides:
    ktester: {params: {fix_tries: 3}}
  concurrency: {ktester: 3, ouedraogo: 3, dev_selection: 1}
  fill_seed: 20261029
  set:
    - {name: release-reset, trigger: release, action: reset, developer: regenerate}
    - {name: half-reset, trigger: threshold, action: reset, developer: regenerate}
    - {name: half-fill, trigger: threshold, action: fill, developer: keep}
```

```sh
survival policy plan experiments/regen-policies
survival policy status experiments/regen-policies
survival policy status experiments/regen-policies --watch
# Run only when ready to generate and measure:
survival policy run experiments/regen-policies --background --until pools
survival policy run experiments/regen-policies --background --until report
```

Planning never builds or calls a model. A tag maps to the first indexed commit
containing that tag by Git ancestry, including tags on merged side branches.
Tags already contained in the baseline anchor are outside the observation window
and do not create a checkpoint.
Thresholds are detected from the baseline `survival.csv` with an inclusive
comparison: a threshold of 0.5 fires at the first index after `t` where the
number of baseline methods passing there is at most half of those passing at
`t` (row `#0`). The baseline follows only the methods passing at `t`
(`results/passing-at-t.json`), so a frozen method that does not pass at `t` is
not a member of segment 1 and never counts toward a threshold; a group with
none passing at `t` cannot trigger. The passing
count can rise again afterwards, so a group that is broken at a single commit
and recovers at the next one still triggers. With multiple threshold triggers,
the baseline population passing at the preceding trigger is the next *planning*
segment denominator; generated outcomes never change the precomputed schedule. A zero denominator cannot trigger.
Points move forward past skipped/build-failed commits. Points outside the range,
or without a later evaluable commit, are recorded without creating a pool.
Coincident triggers share one pool and one segment transition per policy/group.

`baseline_config` is used only when the baseline has no configuration. Missing
commit paths are reconstructed in the new experiment. A missing skip list is
accepted only when every selected baseline commit/group has raw evidence; a
selection-only project-wide developer group needs no raw records. `raw-derived`
is checked before `raw`. The baseline is never used as a checkout or output tree;
overlapping output directories and symlinks into it are rejected. Policy
containers also mount the baseline read-only, including when its parent
repository is mounted writable.

Each pool has an isolated checkout at its regeneration commit, fresh source
inventory, the baseline scope, and its own generation and counting evidence beneath
`results/policy/pools/<group>/<index>/`. Missing scope classes are omitted without
substituting other classes. KTester rebuilds its index and focal-method dataset;
Ouédraogo rebuilds class prompts and dependency signatures. Baseline settings plus
validated overrides drive generation. A generator pool counts its tests by
parsing, like the end of `generate`, and a developer pool keeps every selected
method, passing or not; neither is run before survival, and both drop exact
duplicate bodies. Survival judges every pool member from the regeneration commit,
so one that does not compile or pass there is broken at that point. Funnels of
pools built before the `screen` stage was removed keep `stable_runs` and
`stable_passed` (or `stable_3_of_3`) and remain readable. Matching targets use the Dev-scope pool at the same
point when available, otherwise the Dev-scope segment denominator in force for
the requesting policy (the maximum if a pool serves policies with different
targets). For `until_dev_matched` after multiple Dev fill checkpoints, a same-index
Dev pool is required so the target is known before the commit loop. Developer
pools are built before dependent generator pools, with one shared concurrency
limit for developer selection.

Each `policies.set` entry accepts `developer: regenerate | keep`. An omitted
value falls back to `policies.regenerate_developer` (default true). The example
above regenerates developers for both reset policies and keeps the baseline
reference for half-fill despite its LLM regeneration. A keep policy never opens
a developer segment; its developer curve and coverage remain the no-regeneration
baseline, labelled per policy in tables and coverage outputs.

Plans include developer release/threshold candidates whenever at least one
policy regenerates developers. Pools are shared only for requested triggers;
execution applies each point only to policies that regenerate that group.
If every policy keeps developers, no developer pools or full-suite selection run.
Existing developer artifacts remain on disk. Developer regeneration first runs
full-suite per-test coverage at the checkpoint, selects by the configured
denominator rule, and keeps every selected method.

For generator matching, a same-index developer pool takes precedence. Otherwise
use the requesting policy's current developer denominator: fixed at t for keep,
or the reset/fill segment denominator for regenerate. Shared pools use the
largest requesting target. The existing same-index-pool requirement for targets
after multiple developer fill checkpoints remains.

Switching per-policy behavior preserves completed pool identities and refreshes
composition, coverage and report revisions. Saved plan bytes remain unchanged.
Enabling regeneration when the saved plan lacks required points or pool entries reports that the
plan must be rebuilt with `--force`; it does not silently run an incomplete plan.

Policy survival and coverage share one execution pass. With `selection: all`,
between successive regeneration points, commit indices run concurrently with
`runner.workers.survive` workers. The coordinator aggregates those measurements
in commit order before deciding fill membership at the next transition. Each
evaluable index submits one worker job containing every method needed across
policies on segments after the first: every member of each active segment,
passing or not, including the methods a fill policy carries over from the
baseline. A member that does not pass stays in its segment's fixed denominator,
is run again at the next evaluable index, and counts again once it passes. A regeneration commit submits a
second job after all policies have evaluated it, for the new compositions of
every policy that regenerated there; its evidence is written beside the first
job's (`results/policy/batches/<index>-regenerate.json`,
`work/policy-survive/<index>-regenerate/`). A job executes only the required
members of a source that have no usable row in a current record (a
not-selected marker, or a row without lines); the other rows are kept. Members
that entered the regeneration commit keep the first job's rows even without
lines, because the policies evaluated the commit from them; the next run's
window measures those rows again. A batch baseline's current per-test lines can
seed matching shared source records at the same commit. Source, helper and
resource execution hashes must match; no test JVM is launched for imported
usable rows. Legacy baseline records and pool counting without reusable
per-index lines still require measurement for regenerated compositions.
The frozen snapshot a fill policy executes is subject to the same source
exclusions as a pool (scratch subtrees, rejected candidates), read from the
baseline experiment's records. The worker compiles each developer source root (snapshot) once,
with its own sourcepath and class output directory. A generated test file compiles
with the non-test helpers of its folder and without the folder's other test files,
with the folder as the sourcepath and a class output directory of its own:
generators put unrelated candidates in one folder (KTester puts a whole pool in one),
and a candidate that declares its own
stand-in for a production class must not fail or redirect the tests of its neighbours.
Different regeneration points
can therefore contain different versions of the same class without duplicate-class
errors or access to another snapshot's helpers. If compilation fails, every file
with a javac error is removed from a scratch copy and the remaining files compile
together again, until success or no files remain. A method is compile-fail only
when its own source was removed; healthy reflection-only helpers stay available. Counting
records exclude test files without a kept method (duplicates, excluded or
uncountable files) before snapshot inventory or compilation, and so do generator scratch subtrees beneath a kept test's source
root (`temp/`: KTester keeps every repair attempt under `<test_classes>/temp/`,
hundreds of files per pool, some unparsable). The pool snapshot copies every
sibling of a kept test, so without this exclusion the whole-root compile fails
at every index and polluted candidates can affect diagnostic removal. Other siblings (helpers, providers, package
subdirectories) remain available to javac and `SourceInventory` as before.
`results/policy/excluded-sources.json` counts kept, rejected and scratch sources
per pool. Scratch copies leave pool sources and stored execution hashes intact.

Compiled methods execute in bounded JVM chunks through `PerTestCoverage`, with isolated
class loaders for distinct snapshots. Each snapshot supplies its classpath and
filesystem resources. Before each group the helper puts back every system property
the JVM was launched with, at its launch value: a test that clears or changes them
(a test of a system-property reader does) cannot change a later group or stop the JVM.
Properties a test added stay. The helper dumps and resets JaCoCo after each test;
parameterized invocations are unioned by `class#method`. By default, policy survival persists coordinates from the anchor scope. A
production coverage baseline supplies the commit-specific production universe
for pools, survival and policy coverage.
The JaCoCo agent and CLI version follow the runner JDK (0.8.14 on JDK 22+, including
JDK 25), even when production classes were compiled with `--release 17`.

The new policy execution path deliberately uses only `pass`, `fail`, `absent`,
and `compile-fail`. Any non-successful observed JUnit result is `fail`; missing
observations are `absent`. There is no fail/error classification, flaky rerun,
or environment-error retry. Non-pass methods retain their failure message,
truncated to 4,000 characters. JUnit messages use `Throwable.toString()` with the
exception class name first, preserving the information needed for later
Assertion-family versus other-exception classification. This PR does not perform
that classification. Compilation failures retain compiler diagnostics.

If the batch test JVM exits unsuccessfully or times out, the worker reruns that
index through the existing per-file survival path, with both retry mechanisms
disabled. It records survival, marks coverage missing, and continues. The
per-policy `coverage-missing.csv` lists affected indices/groups, including failures
at indices with no changed executable scope lines. A fallback record keeps its
survival verdicts: a method the policies still need and that has no executed
lines is measured again by the next run (once per run, at the measuring sites;
reads of a record never launch anything), and that measurement refreshes the
row's lines only, never its state, so survival curves are reproducible across
resumes. A measurement that then succeeds clears the index from
`coverage-missing.csv`; one that fails again is listed as before. The outcome
of a remeasure is kept in `remeasured_state`; the record's reason notes every
disagreement among its final rows. A retry that did not execute the method
(`compile-fail` or `absent`) provides no usable coverage, even if its row has
`lines: []` and preserves a failing verdict. Such rows remain listed and retryable
until execution supplies lines. A verdict that is itself `compile-fail` or `absent` is different: the
method did not run, so the row holds no executed line and needs no retry, with
or without `lines`; a retry that did not run the method either confirms it.
The completeness audit of affected policies also refuses a carry from an
execution whose coverage retry disagreed with its pass. Batch-baseline seeds follow the same rule:
their recorded verdicts are imported, while missing or unusable coverage is
repaired. Previously seeded records are checked too. Valid empty line lists
remain reusable when they came from actual execution.
The coverage stage keeps every entry survival listed, whatever the reason and
whether or not the index changes scope lines, and adds its own. Repairs preserve
existing verdicts, including baseline seeds used by newly regenerated segments;
new entrants with no prior observation are measured afresh. Inside a prefetch
window the indices do not depend on one another, since every member is required
at every index, so they are measured in parallel.

Segment 1 is the baseline's methods passing at `t` and imports their baseline
raw evidence. A baseline aggregated before that rule (its `survive`, `cover`
and `report` are stale) has to be run again first. A segment opened by a
regeneration still holds every member of its pool selection, passing at the
regeneration commit or not: the rule that follows only the methods passing at
generation time is applied to the baseline only. At a regeneration commit the old segment
is evaluated first, then a second `regenerate` row opens the new segment. That
row counts the members of the new segment that pass at the regeneration commit,
from their measurement there, and reports no `broken` or `recovered`; a member
that does not pass there and passes at the next evaluated commit is a recovery.
Reset uses the entire pool. Fill keeps the members passing at the trigger commit and
replaces the others: a member that broke earlier and passes again at the trigger
is kept, and a member that does not pass there is replaced. LLM fill replaces
within a focal method (KTester) or target class (Ouédraogo), up to the number
not passing, using a stable seeded sample. Developer fill retains the sources of
the passing members and adds every pool `class#method` absent from them. `segments.json` records members, source hashes, replacement
units, and carried/new composition.

Shared survival runs are stored by execution hash and commit index. The execution
hash includes the test file, its frozen Java source tree, and resource/suite
contents using relative filenames; `file_hash` separately records the test source
content. Identical snapshots stored at different paths share runs, while changed
helpers or resources cannot overwrite a carried snapshot. A run contains the
union of methods needed from that snapshot across all policies; policy
rows select from that record. Baseline source records are also imported for
carried tests. Skips and build failures preserve the current verdicts. The cover step performs no Java execution. It counts changed executable lines covered by the
members of the active segment executed at each commit, passing or failing, and
uses the new composition at a regeneration boundary.
Totals sum line/commit pairs, rather than deduplicating a line across history.
Container teardown probes are reset separately and excluded from per-test hits,
so one class's cleanup cannot contribute coverage to the next class's tests.
The `none` policy imports baseline survival and coverage unchanged. Segment 1 and `none` import baseline evidence without test execution. For later
compositions, batch baseline hits are reused when identities match; otherwise
survival measures missing per-test hits. Failed measurements are listed in
`coverage-missing.csv`; missing hits are never treated as zero. Before a group's first regeneration,
its complete baseline coverage is used directly. Totals retain `executable` and
`groups` and add `group_executable` denominators for available observations,
`reference_groups`, and `missing_indices`. The report uses those denominators
so partially measured coverage is not presented as a complete total.

`state/policy-*.json` records configuration fingerprints and completion for pools,
shared runs, coverage jobs, and stages. Changed inputs require `--force`; completed
work is otherwise reused. `regenerate_developer` and per-policy `developer` switches are excluded from the pool digest;
changing it filters saved plans without invalidating any pool or measured-source
identity. Aggregate survival/coverage/report steps track their execution revision
separately. The coverage and report steps also record the digests of the baseline's
`changed-lines.csv` and `coverage-total.csv`, which reference groups and segments
before a regeneration copy from: when a baseline repair changes either file, the
two steps are aggregated again without rebuilding a pool or a run (evidence
completed before the digests were recorded is aggregated again once). Coverage schema version 2 records the isolated snapshot compilation
semantics; version 1 cross-root measurements must be upgraded as well. Completed
measured run records without the current coverage schema are
recomputed automatically, without `--force`, in every experiment. Import and
skip/build-failure records remain reusable; no pool is regenerated for this
upgrade. Completed records retain usable observations while missing coverage
remains retryable. Aggregate stages also resume when coverage remains missing,
and a survival repair invalidates coverage/report completion so those outputs
reflect the repaired evidence. Force archives policy artifacts under
`work/policy-history/` before rebuilding. Foreground and background policy runs
share the experiment's exclusive lock and run lifecycle with ordinary stages.
`survival stop <exp>` stops the coordinator and its nested pool workers/containers,
including cleanup after the coordinator dies. Before termination, stop allows
up to 300 seconds for native model calls across the active pools to finish.
Use `--wait SECONDS` to change this or `--no-wait` to stop immediately.
`survival policy run <exp> --resend-interrupted` archives interrupted native
attempts under the policy experiment's `interrupted-ledgers/` and sends them
again. The provider may already have answered and charged for the original request. Worker ownership is recorded at the
parent experiment; background startup publishes that identity before releasing
the child. Policy evidence uses schema version 3; earlier policy caches require
`--force` to rebuild snapshot dependencies and isolate container teardown coverage. Status reports
interrupted steps when their process is no longer alive.

Policy runs print each step's name, completed/total items, elapsed time, and
estimated finish, with a heartbeat every five seconds. Pool totals count completed
pools with saved evidence; cached pools count toward completion but not the current
attempt's rate. An estimate stays unknown until fresh work completes. Other steps
count their output artifacts. `policy status --watch` refreshes the same metrics
every five seconds until the run stops; Ctrl-C exits the watcher.
Use `survival policy run <exp> --no-progress` to omit the progress suffix from
step and pool logs and suppress the five-second heartbeats. Policy status and its
watch mode still calculate progress on each request.

The first pool failure stops new pool submissions, including the generator wave.
Already-running pools finish under the run lock before the command exits non-zero.
The failing step immediately saves its traceback in `state/policy-<step>-error.txt`
and prints that path. Completed pools remain reusable on retry. Developer source
snapshots already inside their destination pool are used in place; snapshots from
other workspaces are still copied.

Outputs under `results/policy/` include the plan, segment compositions, survival
and state changes, coverage per commit and totals, per-policy event tables,
`summary.csv`, `summary.md`, `consistency.md`, and a multi-panel
`survival-by-commit.svg`. `none/survival.csv` is byte-for-byte identical to the
baseline. Summary counts of tests entering after t count segment entries; a reset
can introduce a new source version of an existing developer test ID.

Per-policy `survival.csv` holds, per group, `<group>_segment`,
`<group>_segment_denominator`, `<group>_alive` (members of the active segment
passing at the index), `<group>_broken`, `<group>_recovered`,
`<group>_carried_alive` and `<group>_new_alive`. Within a segment, alive equals
the previous row's alive minus broken plus recovered, and the report stage
stops if that does not hold or a segment denominator changes.
`state-changes.csv` (`index,sha,group,segment,id,change,state,flaky`) lists
every break and recovery. Policy changed-line coverage at an index is the union
over the active segment's members executed there, passing or failing;
`coverage-commits.csv` adds `<group>_covered_passing`, the same union restricted
to members passing at the index.

The baseline must have been measured with the per-commit rule: a baseline whose
`survival.csv` lacks the `<group>_broken` columns is refused.

The checked-in [JSV plan](../examples/regen-policies/json-schema-validator/plan.md)
and [ta4j plan](../examples/regen-policies/ta4j/plan.md) were generated without
running pools or policy measurements. JSV thresholds are 10/10/4, releases 98/156;
ta4j thresholds are 21/21, releases 153→155 and 426. All five original JSV scope
classes are absent at index 156, so the fixed-scope pools there are empty.

## Selection-only developer groups in the baseline

Set `frozen: false` on the project-wide developer group:

```yaml
dev:
  groups:
    - {name: dev, denominator: project, frozen: false}
    - {name: dev-scope, denominator: coverage-scoped, derive_from: dev}
```

The default is `true`. Selection-only groups still drive Maven baseline and
per-method scope selection at t. This setting leaves the prepare, scope and
generate hashes unchanged. Later stages filter old frozen-denominator artifacts
at read time, so generate need not run again. A scoped child of a selection-only
parent executes its selected methods directly in survive and cover.
The whole frozen developer test tree is still compiled, including helpers loaded
only by reflection, method-provider strings, or service loading. A sourcepath
alone would not compile those helpers. It keeps its existing
selection and denominator, and no longer needs parent raw records. Survival, coverage, and report outputs omit the selection-only group. Imported
developer observations use their recorded raw/raw-derived provenance even after
the parent becomes selection-only. New imports record the effective destination
folder. Measurement stages exclude selection-only imports before validating or
reading raw evidence, while scope selection retains access to imported baseline
and denominator data.

The four local experiment configuration edits for this rollout are recorded in
[resume-configs.patch](../examples/regen-policies/resume-configs.patch). These
external experiments are not part of this repository. The patch records only the
new options; their survive and cover worker limits remain 4. No experiments were
run to validate this change.

## Affected execution

The policy configuration accepts `survival.selection: affected` (default `all`).
After segment 1, each policy/group/segment has its own logical selection history.
Actual JVM observations are shared by snapshot hash, method, and commit. A test
can therefore carry from different actual indices in two policies without one
policy overwriting the other's lines or state. Logical rows live under
`results/policy/<policy>/decisions/<group>/<segment>/<index>.json.gz`.

Reset entrants and retained fill survivors execute at the regeneration boundary;
a compatible actual execution already performed at that index can satisfy the
new segment. A selection carry from an older index cannot. Pool counting is
not a segment dependency certificate. Carried composition membership
(`carried_alive`) remains different from skipping execution with selection.
Segment 1, `none`, and kept developer references consume the read-only baseline;
they do not retroactively remeasure it with a different selection setting.

Selection uses endpoint changes since each method's last actual execution,
including intervening untouched and failed-build commits. It carries usable per-test
lines along with state. Missing dependencies, unknown classpath/POM evidence,
unbounded dependencies, and unusable coverage force measurement. Coverage repair
preserves consumed verdicts and retains `remeasured_state` when results disagree;
a disagreeing repair cannot authorize future carrying. The resume audit reads
the retry outcome from the physical record a decision row originates from, so a
row written before that outcome was copied onto it is caught as well.

Affected mode serializes indices and runs chunks at the same index concurrently,
up to `runner.workers.survive`. Its selected compilation inputs are executed test
files plus non-test helpers; javac can discover referenced test sources. Both
selection modes use error-file removal and retain each removed file's diagnostics.
Completed baseline/pool artifacts are never rewritten by selection. Use a fresh
policy directory for a selection-mode comparison. `selection-counts.json` and
per-policy `final-summary.json` add execution counts without changing policy tables.
