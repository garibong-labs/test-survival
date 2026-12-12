# Configuring an experiment

A walk through a first experiment with every optional setting that affects the population, the measurement, and the rules. See [design](design.md#configuration-experimentyaml) for the full `experiment.yaml` reference.

## Where experiments live

Put each experiment in `experiments/<name>/` inside the target project's fork:

```text
target-fork/
  experiments/
    first-run/
      experiment.yaml
      state/
      population/
      generated/
      dev/
      results/
      work/
```

This keeps the configuration and results with the project they describe. Publish the results on that fork's experiment branch.

The CLI takes the experiment folder path and does not depend on the current directory. The examples below use `/absolute/path/to/target-fork/experiments/first-run`; replace it with your folder.

## Creating the configuration

Create the commented configuration:

```sh
survival init /absolute/path/to/target-fork/experiments/first-run --language java --build maven
```

Edit `experiment.yaml`. Set `project.repo` to the fork's absolute path and `project.module` to the Maven module directory, or `.` for the root.

Set `anchor` to the starting tag or commit. Set `range.end` to a fixed endpoint for a reproducible range.

Choose your generator groups and model settings. The template includes KTester; configure its tool path and Compose override, or replace it with a supported native generator.

## TestPilot generator

For method-level Java generation, configure a native TestPilot group. Each round starts with the scoped signatures, adds available source and documentation in every combination, and retries each failing candidate once. These are the default parameter values.

```yaml
generators:
  - name: testpilot
    method: testpilot
    impl: native
    params:
      temperature: 0
      max_tokens: 16384
      completions: 1
      workers: 2
      max_snippets: 3
      snippet_lines: 20
```

The generator uses JUnit 4 and the runner's import hints. Every extra completion is a separate model request. The generation and screening records identify each candidate and its parent. [Prompt wording and output layout](design.md#testpilot--native)

## Runner image and compiler mode

Select the runner image you built:

```yaml
runner:
  docker:
    image: survival-java:25
    compose_files: []
    mounts:
      /absolute/path/to/target-fork: /repo
```

Compilation uses a separate `javac` process by default. With a JDK 25 runner,
`runner.javac_mode: reused-jvm` opts into sequential compiler JVM reuse within each
test group. JUnit still runs separately. See [compiler JVM reuse](compiler-jvm.md)
for compatibility, fallback behavior, resource limits and result observations.

## Preparing and reviewing the scope

Run preparation and scope selection before making model calls:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --until scope
survival show /absolute/path/to/target-fork/experiments/first-run scope
```

If the anchor is outside the endpoint's first-parent history, prepare names the first containing first-parent commit. Its error also reports whether that commit's module tree matches the anchor.

Review the selected classes and focal method counts. Adjust the `scope` settings in the YAML if needed, then repeat:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --until scope
survival show /absolute/path/to/target-fork/experiments/first-run scope
```

When only scope settings change, prepare is skipped. Scope selection runs again.

Use `scope.rule: all-eligible` to select every class satisfying `min_methods` and `exclude_accessor_heavy`. This rule ignores `target_methods` and `max_classes`; ranking still determines output order.

## Developer groups and discovery

Developer groups can use project-wide, name-targeted, or per-method coverage-scoped denominators. A derived group filters another developer group's survival records and measures its own coverage.

New experiments should set `dev.discovery: build` (the template does). Preparation
runs the project's offline Maven test phase and limits developer candidates to
source methods with at least one executed, non-skipped Surefire invocation. The
same rule applies to developer regeneration pools. Omitted settings retain
`source` discovery. Exclusions and unmapped report entries are audited separately;
control, survival, and policy execution still use the tool's test runner.
Each discovery/stability run requires XML evidence in the configured module's
`target/surefire-reports`; unsupported report locations or missing reports stop
preparation instead of accepting an empty population.
Inherited tests use the concrete class and method as their identity and execute
through that class. Records retain `declaring_class` and `declaring_file` for
source provenance. Overloaded test methods sharing a name remain ambiguous and
are audited rather than merged into one developer method.

For `change-ranked` and `dedicated-test`, `scope.max_dev_scope` defaults to 400.
Selection skips a class if its addition would exceed the bound for a configured
coverage-scoped or scope-targeted developer group, then continues in rank order.
Coverage selection batches stable methods for source discovery and all candidates
for build discovery before choosing classes. Inspect skipped classes in
`results/scope-selection.json` and `population/scope.md`. Existing focal-method
and class-count stop rules still apply. Completed experiments and imported
completed developer populations retain their saved selections.


Use `dev.exclude` to keep individual developer tests out of every candidate set.
Entries are `fully.qualified.Class#method` or a bare class name, in both `source`
and `build` discovery modes. Excluded methods
are listed in `dev/dev-not-run-by-build.csv` with the reason
`excluded-by-configuration`, and the same list applies to developer regeneration
pools. Use it for tests that cannot run inside the tool's shared test JVM, for
example tests that leave runaway threads behind; it is not a project-specific
switch and changes the prepare hash.

The developer group name `dev-unmapped` (including case variants) is reserved for the shared baseline exclusion audit. Choose another group name to keep scope exclusions separate from that audit.

## Excluding generated tests

Use `screen.exclude` for generated tests that should not enter the frozen
denominator. Lists are keyed by generator group name and accept fully qualified
classes, `Class#method`, or exact experiment-relative Java file paths:

```yaml
screen:
  exclude:
    ktester:
      - com.example.Cache_shutdown_Test
    ouedraogo:
      - com.example.CacheTest#testShutdown
      - generated/ouedraogo/round1/sources/Cache/ZSL/CacheTest.java
```

KTester file selectors may also use the corresponding `roundN/sources/` copy
instead of the author tool's `roundN/<project>/test_classes/` path. Filtering
happens after stability screening and body deduplication, before denominator
matching. Excluding a retained body does not promote a discarded duplicate.
Exclude the whole class when its lifecycle hooks change shared state.

Writing this key changes the screen and later stage hashes, leaving prepare,
scope and generate hashes unchanged. Screening reuses fingerprint-matching saved
per-file validation records without re-executing tests, and screens files normally
when compatible evidence is missing. This also supports new experiments and
regeneration pools configured with exclusions from the start. Regeneration pools
use the same exclusion filter.

`results/generated-exclusions.csv` records matched methods, selectors, screening
states and whether each method would otherwise have been admitted. The companion
JSON records counts before denominator matching and unmatched selectors. Round
funnels retain their original screening counts and add `configured_excluded`,
`configured_excluded_total` and `final_kept`; reports disclose the exclusions.

## Unmapped developer tests, skipped commits and environment errors

With `dev.discovery: source`, `prepare` stops by default when a baseline test case cannot map unambiguously to a source method. Set `dev.unmapped: exclude` to continue with those cases excluded from every Dev denominator. The audit file `dev/dev-unmapped-excluded.csv` records each case, how many runs saw it, and the reason. Anchor metadata, generation funnels, and report notes disclose the excluded count. Mapped cases keep their existing stability rules.

Use `range.skip_untouched` to skip irrelevant commits for every group while retaining commit indices. Use `survival.environment_errors` to retry failures whose messages match configured patterns.

## Control failures

Use `survival.control_failures: exclude` to drop methods that fail the control
at the anchor instead of stopping the experiment:

```yaml
survival:
  control_failures: exclude     # stop (default) | exclude
```

Control still measures every frozen method and preserves its full observations
in `results/control-at-t.json`. Exclusion writes `results/control-excluded.json`
(group to method IDs, including empty groups) and `results/control-excluded.csv`
(group, class, method, file, state, first message line). `control-at-t.md` and the
report disclose each group's excluded count and denominator used. The screen
artifact `results/frozen-denominators.json` stays unchanged; subsequent survival,
coverage, reports, progress, Dev result imports and policy baseline snapshots use
the filtered population. Policy runs reuse baseline control rather than running
another control; regeneration pools also omit its excluded class/method pairs.

Omitting this key keeps the validated configuration and every stage hash unchanged.
Writing it changes survive, cover and report hashes, leaving control and all earlier
hashes unchanged. With `exclude`, a failed batch control resumes from its compatible
saved anchor measurement without re-executing methods, including failures without
coverage lines. The default `stop` still raises when any frozen method fails.

## Batch execution

For a baseline measured through the policy execution path, set:

```yaml
range: {skip_untouched: main-sources}
dev: {stable_runs: 1}
screen: {stable_runs: 1}
survival: {execution: batch}
```

`survival.execution` defaults to `legacy`; omitted settings keep existing result
fingerprints. Batch measures control at t and each evaluable index with the
shared policy worker: the developer source root compiles once on the successful path,
each generated test file compiles apart from the other test files of its folder, and tests run in bounded JVM chunks. Survival and per-test **scope** line hits
come from the same pass. `cover` only aggregates these records; it does not run
tests. Batch writes scope line CSVs and raw hits, **no group coverage XML**.
`changed-lines.csv` retains its columns, with `all` and `other` unavailable
(empty); scope coverage and coverage at t remain available. Legacy coverage is
unchanged.

Batch ignores `survival.flaky_rerun` and environment-error reruns during
measurement, including fallback after a failed test JVM. Outcomes are `pass`,
`fail`, `absent`, or `compile-fail`. Preparation and screening retain their own
rules. Coverage uses every method executed at the index, passing or failing;
skipped commits carry state and predecessor coverage aliases. Missing coverage remains unavailable and can be
repaired by resuming the measuring stage while keeping its recorded survival
verdict. See [batch result formats](result-formats.md#batch-baseline-results). Fresh batch
and policy runs now remove javac-error files and retry the remaining compilation
set together; only tests whose own source files are removed become compile-fail.

## Affected-test selection

For affected-test selection in a fresh experiment:

```yaml
survival: {execution: batch, selection: affected}
runner:
  workers: {survive: 4}
```

`survival.selection` defaults to `all`. Affected mode records production-file
runtime hits, compiled test/helper references, and source-name references at
actual executions. It reruns a passing method when those files or production
resources change, its resolved third-party classpath changes, or relevant compiler
settings in any repository POM change. A method that did not pass at its most
recent execution is rerun at every evaluated commit until it passes, so an
earlier pass is never carried over a failure. Missing or unbounded evidence
executes conservatively. Control at t can seed the first segment. Carried methods retain
state and scope lines, with their actual execution index recorded in raw results.

Affected commit indices run in order. Within each index, the worker compiles
source roots, runs test JVM chunks, then lists dependency sources for the
measured tests. Each phase runs up to `runner.workers.survive` tasks at once.
Only roots with execution demand compile. A developer root's compile set includes the
selected test files plus non-test helpers, with referenced sources
available to javac; `all` compiles the full eligible root. A generated test
file compiles apart from the other test files of its folder, as screening
compiled it: its compile set is the file plus the folder's non-test helpers,
the folder is the sourcepath, and its classes go to an output directory of
its own. Another test file of the folder (for example one that declares a
stand-in for a production class) cannot fail its compilation or replace the
classes its tests load. Both use iterative
error-file removal. Raw records and final summaries include executed/carried
counts, and JVM run evidence includes peak RSS and heap-pool peaks. See
[selection result formats](result-formats.md#affected-selection-records) and
[settings](tool-settings.md#affected-selection).

Use separate output directories for mode comparisons. Finished experiments stay
readable by status, show, reporting, and policy readers; they are not migrated or
rerun automatically. Resuming historical measurements with new implementation
fingerprints is not guaranteed.

## Running the remaining stages

Start the remaining work in the background:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --background
```

The command prints the process ID and background log path. Stages run in this order:

```text
prepare → scope → generate → screen → control → survive → cover → report
```

Screening keeps methods that pass every configured anchor run and removes exact whitespace-stripped duplicate bodies.

## Survival and coverage rules

Survival uses a fixed denominator and judges every method at every evaluated commit. A group's survival at a commit is the number of its methods passing there. A method that does not pass is run again at the next evaluated commit and counts again once it passes, so the curve can rise as well as fall. Build failures and skipped commits carry the counts forward. `survival.csv` holds `<group>_alive` (passing), `<group>_broken` (newly broken), `<group>_recovered` and the check column `<group>_never_failed`; `state-changes.csv` lists every break and recovery, and `test-outcomes.csv` classifies each method as `always-pass`, `recovered` or `broken-at-end`.

This rule (`survival.definition: per-commit-fixed-denominator`) replaced the earlier cumulative rule, under which a method that failed once stayed lost. A configuration that still writes `survival.definition: cumulative-fixed-denominator` or `coverage.groups: alive-entering` fails validation; the last tool commit supporting them is `b1174d6`. Survival values measured under the two rules are not comparable. Generated tests and developer baselines of earlier experiments stay importable (`survival import --what generated,dev-baseline`), because the prepare, scope, generate, screen and control hashes did not change; developer results (`--what dev-results`) measured under the cumulative rule are refused. Survival and coverage are checked separately: a source whose survival was measured again but whose cover stage has not completed since, or whose coverage records do not hold every method of the group, is refused before anything is copied; so is a batch source whose line maps lack the `covered_passing` column. Records beyond the last commit of the source's range, left over from a longer range, are neither checked nor copied.

Coverage at an index is the union over every group method executed there, passing or failing; a method that did not compile or is absent contributes nothing. It measures changed production commits and their predecessors. With batch execution, `changed-lines.csv` also holds `<partition>_<group>_covered_passing` (the union restricted to methods passing at the index), and `cover` writes per-test changed-line coverage (`per-test-changed-lines*.csv`, Table 6); legacy execution leaves that column empty and writes no per-test files.

Reports include Markdown tables, an SVG figure, raw records, consistency checks, and a summary JSON file. A PNG is also produced when the JDK renderer succeeds.
