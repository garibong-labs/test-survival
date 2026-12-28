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

Choose your generator groups and model settings. The template includes KTester; configure its tool path, its source (below) and Compose override, or replace it with a supported native generator.

## Model request fields

A model request carries the model name, the generator's `temperature` and, where the generator sets one, its output limit. Everything else is left to the API's defaults: which provider serves the request, at which quantization, with how much reasoning. `model.request` adds fields to the body of every request, whichever generator sends it:

```yaml
model:
  provider: openrouter
  name: qwen/qwen4-35b-a3b
  request:
    provider: {quantizations: [fp8]}   # OpenRouter: only providers that serve the model at 8-bit floating point
```

The mapping is sent as written, so its keys are those of the API (for OpenRouter, for example, `provider` for [provider routing](https://openrouter.ai/docs/features/provider-routing) and `reasoning`). The fields a generator sets itself are refused: `model`, `messages`, `temperature`, `max_tokens`, `max_completion_tokens`, `response_format`, `top_p`, `n` and `stream`. Every key, at any depth, must be a string, as JSON has them: write a key that is a number in quotes (`logit_bias: {"123": 4}`).

Without `model.request`, or with an empty one, requests are what they were before the setting existed, and no stage hash changes. With it, the fields are part of the model settings: `generate` and the stages after it see them. Each native call's `request.json`, each KTester call's `request.json` and the testpilot2 round's `generation.json` record the fields that were sent; the provider that answered is in the call's record where the API reports it. testpilot2 gets the fields in the `TESTPILOT_LLM_REQUEST_OPTIONS` environment variable; a value that variable has where test-survival is started is not passed on.

The rounds of a group are those of one set of fields. A group says them in `generated/<group>/model-request.json` before its first round (no file: none, as for every group generated before the setting existed). Adding, changing or removing `model.request` for an experiment that has rounds therefore stops `generate` before it asks the model for anything, keeps a round or gives one the hash of the new configuration, and for every group, not only the one a run names: the error names the rerun that generates the groups again (`--group <name> --force` for one, `--force` for several). Putting the setting back is the other way out. `survival import --what generated` follows the same rule: it brings only rounds that were generated with the fields this experiment configures, does not lay them over rounds of other fields, and checks every group before it copies a file.

One model served by several providers is not one set of weights: providers may serve it at different quantizations, and the API chooses among them for each request. Without a filter, the tests of one group come from a mixture of them.

## Author-tool source

A generator with `impl: author-tool` runs code from the checkout at `tool_path`. Name where that code must come from, so that a checkout of another repository or commit (the original project instead of your fork, or a fork without its fixes) cannot run by mistake:

```yaml
generators:
  - name: ktester
    method: ktester
    impl: author-tool
    tool_path: /absolute/path/to/KTester
    tool_repo: https://github.com/your-account/KTester   # required
    tool_commit: 1a2b3c4d                                # required; 7 to 40 hexadecimal digits
    tool_branch: tool/runtime                            # optional
```

Before `prepare`, and again before a group generates (including regeneration pools), the CLI checks the checkout and stops when:

- no remote of the checkout is `tool_repo` (https, ssh and `git@host:owner/repo` spellings of one repository match; case, a `.git` suffix and a scheme's default port are ignored, another port is another repository);
- its HEAD is not `tool_commit`;
- `tool_branch` is set and the commit is not on that branch of the `tool_repo` remote, as the checkout last fetched it (run `git fetch` after pushing);
- a tracked file has uncommitted changes. Untracked files, such as an `.env` file or logs the tool writes, are allowed.

A change to the tool belongs in a commit of `tool_repo`; then update `tool_commit`. These three settings enter no stage hash: adding them to an existing experiment, or moving `tool_commit` to a newer commit, repeats no completed stage. `results/tool-sources.json` records what was checked. Native generators take none of these settings.

Quote an all-digit hash (`tool_commit: "1234567"`), which YAML would otherwise read as a number. An https `tool_repo` must not carry user information such as a token; remote addresses are recorded without it. With `generate --force`, the check runs before the group's existing rounds are moved aside. In `policies.generator_overrides`, these settings likewise leave the policy plan and evidence hashes unchanged.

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

The generator uses JUnit 4 and the runner's import hints. Every extra completion is a separate model request. The generation records identify each candidate and its parent. [Prompt wording and output layout](design.md#testpilot--native)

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
survival and policy execution still use the tool's test runner.
Each discovery or baseline run requires XML evidence in the configured module's
`target/surefire-reports`; unsupported report locations or missing reports stop
preparation instead of accepting an empty population.
Inherited tests use the concrete class and method as their identity and execute
through that class. Records retain `declaring_class` and `declaring_file` for
source provenance. Overloaded test methods sharing a name remain ambiguous and
are audited rather than merged into one developer method.

For `change-ranked` and `dedicated-test`, `scope.max_dev_scope` defaults to 400.
Selection skips a class if its addition would exceed the bound for a configured
coverage-scoped or scope-targeted developer group, then continues in rank order.
Coverage selection batches the methods the build ran for source discovery and all candidates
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

Use `population.exclude` for generated tests that should not enter the frozen
denominator. Lists are keyed by generator group name and accept fully qualified
classes, `Class#method`, or exact experiment-relative Java file paths:

```yaml
population:
  exclude:
    ktester:
      - com.example.Cache_shutdown_Test
    ouedraogo:
      - com.example.CacheTest#testShutdown
      - generated/ouedraogo/round1/sources/Cache/ZSL/CacheTest.java
```

KTester file selectors may also use the corresponding `roundN/sources/` copy
instead of the author tool's `roundN/<project>/test_classes/` path. Filtering
happens after counting and body deduplication, before denominator
matching. Excluding a retained body does not promote a discarded duplicate.
Exclude the whole class when its lifecycle hooks change shared state.

Writing this key changes the generate stage hash and every later one, leaving
prepare, scope and each generator group's own generation hash unchanged: the
next run counts the saved rounds again without generating. This also supports
new experiments and regeneration pools configured with exclusions from the
start. Regeneration pools use the same exclusion filter.

`results/generated-exclusions.csv` records matched methods, selectors, how
each method was counted (`counted_by`) and whether it would otherwise have been admitted. The companion
JSON records counts before denominator matching and unmatched selectors. Round
funnels retain their counts and add `configured_excluded`,
`configured_excluded_total` and `final_kept`; reports disclose the exclusions.

## Unmapped developer tests, skipped commits and environment errors

With `dev.discovery: source`, `prepare` stops by default when a baseline test case cannot map unambiguously to a source method. Set `dev.unmapped: exclude` to continue with those cases excluded from every Dev denominator. The audit file `dev/dev-unmapped-excluded.csv` records each case, how many runs saw it, and the reason. Anchor metadata, generation funnels, and report notes disclose the excluded count. Mapped cases enter as usual.

Use `range.skip_untouched` to skip irrelevant commits for every group while retaining commit indices. Use `survival.environment_errors` to retry failures whose messages match configured patterns.

## Failures at the anchor

No stage filters tests by their outcome at `t`. Every developer method the build
ran at `t` (in any of the `dev.stable_runs` baseline runs, default 1) enters its
group's denominator, passing or not, and so does every generated test method
counted at the end of `generate`. A generated file is never compiled or run
before `survive`: the JDK parser reads it, a file the parser rejects is counted by
its `@Test`-style annotations, and a file where neither finds a test is listed as
uncountable in the round's funnel.

`survive` measures every frozen method at the anchor `t` as row `#0`. That run is
the outcome of generation: `results/tests-at-t.md` reports how many methods of
each group pass at `t` and how many do not. A method that does not compile, does
not run, or does not pass there is counted at `t` only. The methods passing at
`t` are the group from `t` on: the denominator of survival and the methods whose
lines are the group's coverage. Results aggregated by a tool version that kept
every frozen method in the denominator (up to `6987a5d`) are stale: `survive`,
`cover` and `report` run again on the next `run` and reuse the saved
measurements. Earlier versions had a separate `control`
stage that ran every frozen method once more at `t` and either stopped or, with
`survival.control_failures: exclude`, removed the failing methods from the
denominator. Both the stage and the setting were removed; a configuration that
still writes the setting fails validation. The last tool commit supporting them
is `4cc0b43`. A `screen` stage likewise compiled and ran the generated tests at
`t` and kept only those passing every one of `screen.stable_runs` runs. It was
removed; a configuration with a `screen` section fails validation and names the
keys that moved to `population` (`dedup`, `matching`, `exclude`).
`screen.stable_runs` has no replacement. The last tool commit supporting `screen`
is `90066f8`.

## Batch execution

For a baseline measured through the policy execution path, set:

```yaml
range: {skip_untouched: main-sources}
survival: {execution: batch}
```

`survival.execution` defaults to `legacy`; omitted settings keep existing result
fingerprints. Batch measures `t` and each evaluable index with the
shared policy worker: the developer source root compiles once on the successful path,
each generated test file compiles apart from the other test files of its folder, and tests run in bounded JVM chunks. Survival and per-test **scope** line hits
come from the same pass. `cover` only aggregates these records; it does not run
tests. Batch writes scope line CSVs and raw hits, **no group coverage XML**.
`changed-lines.csv` retains its columns, with `all` and `other` unavailable
(empty); scope coverage and coverage at t remain available. Legacy coverage is
unchanged.

Batch ignores `survival.flaky_rerun` and environment-error reruns during
measurement, including fallback after a failed test JVM. Outcomes are `pass`,
`fail`, `absent`, or `compile-fail`. Preparation retains its own rules. Coverage uses every method executed at the index, passing or failing;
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
executes conservatively. Carried methods retain
state and scope lines, with their actual execution index recorded in raw results.

Affected commit indices run in order. Within each index, the worker compiles
source roots, runs test JVM chunks, then lists dependency sources for the
measured tests. Each phase runs up to `runner.workers.survive` tasks at once.
Only roots with execution demand compile. A developer root's compile set includes the
selected test files plus non-test helpers, with referenced sources
available to javac; `all` compiles the full eligible root. A generated test
file compiles apart from the other test files of its folder: its compile set is the file plus the folder's non-test helpers,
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
prepare → scope → generate → survive → cover → report
```

The end of `generate` counts every generated test method and removes exact whitespace-stripped duplicate bodies.

## Survival and coverage rules

Survival follows the methods of a group that pass at `t`. Every frozen method is run at `t`, where generation ends: `results/tests-at-t.md` reports how many pass and how many do not, per group. From `t` on a group is its methods passing at `t`. They are the fixed denominator of survival, and every one of them is judged at every evaluated commit: a group's survival at a commit is the number of them passing there. A method that does not pass at a commit is run again at the next evaluated commit and counts again once it passes, so the curve can rise as well as fall. A method that does not pass at `t` is counted at `t` only: it is in no survival count and no coverage, also when it passes at a later commit. Build failures and skipped commits carry the counts forward. `survival.csv` holds `<group>_alive` (passing), `<group>_broken` (newly broken), `<group>_recovered` and the check column `<group>_never_failed`; `state-changes.csv` lists every break and recovery, and `test-outcomes.csv` classifies each method as `always-pass`, `recovered` or `broken-at-end`.

This rule (`survival.definition: per-commit-fixed-denominator`) replaced the earlier cumulative rule, under which a method that failed once stayed lost. A configuration that still writes `survival.definition: cumulative-fixed-denominator` or `coverage.groups: alive-entering` fails validation; the last tool commit supporting them is `b1174d6`. Survival values measured under the two rules are not comparable. Generated tests and developer baselines of earlier experiments stay importable (`survival import --what generated,dev-baseline`), because each generator group's generation hash and the prepare hash did not change (scope and the counting at the end of `generate` run again); developer results (`--what dev-results`) measured under the cumulative rule are refused. Survival and coverage are checked separately: a source whose survival was measured again but whose cover stage has not completed since, or whose coverage records do not hold every method of the group, is refused before anything is copied; so is a batch source whose line maps lack the `covered_passing` column. Records beyond the last commit of the source's range, left over from a longer range, are neither checked nor copied.

Coverage at an index is the union over every group method executed there, passing or failing; a method that did not compile or is absent contributes nothing. It measures changed production commits and their predecessors. With batch execution, `changed-lines.csv` also holds `<partition>_<group>_covered_passing` (the union restricted to methods passing at the index), and `cover` writes per-test changed-line coverage (`per-test-changed-lines*.csv`, Table 6); legacy execution leaves that column empty and writes no per-test files.

Reports include Markdown tables, an SVG figure, raw records, consistency checks, and a summary JSON file. A PNG is also produced when the JDK renderer succeeds.
