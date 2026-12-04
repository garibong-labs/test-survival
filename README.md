# test-survival

Run reproducible commit-survival and changed-line-coverage experiments for frozen developer tests and LLM-generated Java tests. Each experiment uses one YAML configuration and keeps its evidence in an experiment folder.

## 1. Install

Install the CLI from this repository with uv. Replace `/path/to/test-survival` with your checkout.

```sh
uv python install 3.12
uv tool install --editable /path/to/test-survival
uv tool update-shell
```

Open a new shell after updating its path. The `survival` command then works from any directory without activating a virtual environment.

For local development, use a `.venv` instead:

```sh
cd /path/to/test-survival
uv venv --python 3.12 .venv
uv pip install -e '.[dev]'
source .venv/bin/activate
```

The development install includes pytest:

```sh
pytest -q
```

The CLI requires Python 3.12 or newer and PyYAML. Docker supplies the Java tools.

Java/Maven projects support JUnit 4 and JUnit 5. JavaScript project and generator combinations are recognized but are not implemented in this version.

## 2. One-time setup

Build a runner image for each JDK version your target projects need. For JDK 25, run this from the test-survival checkout:

```sh
cd /path/to/test-survival
docker build --build-arg JDK_VERSION=25 -t survival-java:25 docker/java
```

Build the image once and reuse it across experiments. Change the build argument and tag when you need another JDK version.

Image mode mounts the named Docker volume `survival-m2` at `/root/.m2` by default. Maven downloads survive container removal. Set `runner.docker.m2_volume` to use a different named volume; Compose keeps its own volume configuration.

Runner setup resolves the anchor project's dependencies after the runner jars. New POM digests also run `dependency:go-offline`, first offline and then online if needed, with retries for HTTP 429 and transfer failures. Classpath entries are checked inside the container before compilation, test execution, coverage, and import repair. Missing entries trigger `dependency:build-classpath`; only a validated replacement is published to `work/classpaths/`.

During prepare, up to `runner.workers.build` builds can resolve distinct classpath
cache files concurrently. Offline dependency goals can overlap. Online dependency
retries run one at a time per shared Maven local repository.

An explicit bind mount at `/root/.m2` or a parent directory takes precedence over the named volume.

All Java builds, inventories, test launches, and JaCoCo runs execute inside Docker. The CLI and native model client run on the host.

Store your API key in an env file outside the repositories, such as `/absolute/path/to/private/model.env`. Never commit this file.

```dotenv
OPENROUTER_API_KEY=replace-with-your-key
```

Point each experiment at that file:

```yaml
model:
  provider: openrouter
  name: openai/gpt-oss-120b
  env_file: /absolute/path/to/private/model.env
  env_key: OPENROUTER_API_KEY
```

Credentials are read privately and excluded from model-call records. An environment variable with the configured key name takes precedence over the file.

Omit `model.env_file` to read credentials only from the process environment. Host paths beginning with `~` expand to your home directory when loaded; result-affecting paths retain their written spelling in configuration hashes.

KTester also needs the existing KTester author tool and its container dependencies. Create a Compose override for each target project, alongside that fork's experiment configuration or Docker files.

For example, `docker/compose.survival.yml` in the target fork can map the project and author-tool checkouts:

```yaml
services:
  ktester:
    volumes:
      - /absolute/path/to/target-fork:/repo
      - /absolute/path/to/KTester:/work
```

Use the KTester base Compose file followed by this override in the generator's configuration:

```yaml
generators:
  - name: ktester
    method: ktester
    impl: author-tool
    tool_path: /absolute/path/to/KTester
    docker:
      compose_files:
        - /absolute/path/to/KTester/docker/compose.yml
        - /absolute/path/to/target-fork/docker/compose.survival.yml
      service: ktester
      mounts:
        /absolute/path/to/target-fork: /repo
        /absolute/path/to/KTester: /work
```

A generator's `docker` block replaces `runner.docker` for that generator. This lets KTester use its JDK 17 environment while the main runner uses a newer JDK.

Keep the host-to-container paths in `mounts` consistent with the Compose volumes. The CLI uses these mappings to translate paths in commands.

## 3. Where experiments live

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

## 4. First experiment

Create the commented configuration:

```sh
survival init /absolute/path/to/target-fork/experiments/first-run --language java --build maven
```

Edit `experiment.yaml`. Set `project.repo` to the fork's absolute path and `project.module` to the Maven module directory, or `.` for the root.

Set `anchor` to the starting tag or commit. Set `range.end` to a fixed endpoint for a reproducible range.

Choose your generator groups and model settings. The template includes KTester; configure its tool path and Compose override, or replace it with a supported native generator.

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

The generator uses JUnit 4 and the runner's import hints. Every extra completion is a separate model request. The generation and screening records identify each candidate and its parent. [Prompt wording and output layout](docs/design.md#testpilot--native)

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
test group. JUnit still runs separately. See [compiler JVM reuse](docs/compiler-jvm.md)
for compatibility, fallback behavior, resource limits and result observations.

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

With `dev.discovery: source`, `prepare` stops by default when a baseline test case cannot map unambiguously to a source method. Set `dev.unmapped: exclude` to continue with those cases excluded from every Dev denominator. The audit file `dev/dev-unmapped-excluded.csv` records each case, how many runs saw it, and the reason. Anchor metadata, generation funnels, and report notes disclose the excluded count. Mapped cases keep their existing stability rules.

Use `range.skip_untouched` to skip irrelevant commits for every group while retaining commit indices. Use `survival.environment_errors` to retry failures whose messages match configured patterns.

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

For a baseline measured through the policy execution path, set:

```yaml
range: {skip_untouched: main-sources}
dev: {stable_runs: 1}
screen: {stable_runs: 1}
survival: {execution: batch}
```

`survival.execution` defaults to `legacy`; omitted settings keep existing result
fingerprints. Batch measures control at t and each evaluable index with the
shared policy worker: frozen source roots compile once on the successful path,
and tests run in bounded JVM chunks. Survival and per-test **scope** line hits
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
verdict. See [batch result formats](docs/result-formats.md#batch-baseline-results). Fresh batch
and policy runs now remove javac-error files and retry the remaining compilation
set together; only tests whose own source files are removed become compile-fail.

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
Only roots with execution demand compile. Their compile set includes the
selected test files plus non-test helpers, with referenced sources
available to javac; `all` compiles the full eligible root. Both use iterative
error-file removal. Raw records and final summaries include executed/carried
counts, and JVM run evidence includes peak RSS and heap-pool peaks. See
[selection result formats](docs/result-formats.md#affected-selection-records) and
[settings](docs/tool-settings.md#affected-selection).

Use separate output directories for mode comparisons. Finished experiments stay
readable by status, show, reporting, and policy readers; they are not migrated or
rerun automatically. Resuming historical measurements with new implementation
fingerprints is not guaranteed.

Start the remaining work in the background:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --background
```

The command prints the process ID and background log path. Stages run in this order:

```text
prepare → scope → generate → screen → control → survive → cover → report
```

Screening keeps methods that pass every configured anchor run and removes exact whitespace-stripped duplicate bodies.

Survival uses a fixed denominator and judges every method at every evaluated commit. A group's survival at a commit is the number of its methods passing there. A method that does not pass is run again at the next evaluated commit and counts again once it passes, so the curve can rise as well as fall. Build failures and skipped commits carry the counts forward. `survival.csv` holds `<group>_alive` (passing), `<group>_broken` (newly broken), `<group>_recovered` and the check column `<group>_never_failed`; `state-changes.csv` lists every break and recovery, and `test-outcomes.csv` classifies each method as `always-pass`, `recovered` or `broken-at-end`.

This rule (`survival.definition: per-commit-fixed-denominator`) replaced the earlier cumulative rule, under which a method that failed once stayed lost. A configuration that still writes `survival.definition: cumulative-fixed-denominator` or `coverage.groups: alive-entering` fails validation; the last tool commit supporting them is `b1174d6`. Survival values measured under the two rules are not comparable. Generated tests and developer baselines of earlier experiments stay importable (`survival import --what generated,dev-baseline`), because the prepare, scope, generate, screen and control hashes did not change; developer results (`--what dev-results`) measured under the cumulative rule are refused. Survival and coverage are checked separately: a source whose survival was measured again but whose cover stage has not completed since, or whose coverage records do not hold every method of the group, is refused before anything is copied; so is a batch source whose line maps lack the `covered_passing` column. Records beyond the last commit of the source's range, left over from a longer range, are neither checked nor copied.

Coverage at an index is the union over every group method executed there, passing or failing; a method that did not compile or is absent contributes nothing. It measures changed production commits and their predecessors. With batch execution, `changed-lines.csv` also holds `<partition>_<group>_covered_passing` (the union restricted to methods passing at the index), and `cover` writes per-test changed-line coverage (`per-test-changed-lines*.csv`, Table 6); legacy execution leaves that column empty and writes no per-test files.

Reports include Markdown tables, an SVG figure, raw records, consistency checks, and a summary JSON file. A PNG is also produced when the JDK renderer succeeds.

## 5. Watching a background run

Follow the stage log from the experiment folder:

```sh
cd /absolute/path/to/target-fork/experiments/first-run
tail -f state/log.txt
```

Watch a two-line progress panel from any directory (refreshes every five seconds,
exits when the run finishes or you press Ctrl+C):

```sh
survival status /absolute/path/to/target-fork/experiments/first-run --watch
```

You can also run status once, or inspect a saved stage summary:

```sh
survival status /absolute/path/to/target-fork/experiments/first-run
survival show /absolute/path/to/target-fork/experiments/first-run screen
```

Status and stage log lines show elapsed time, completed/total items, and an estimated finish time. Prepare counts builds including the anchor; generate counts model calls; screen counts files; survive counts commits; cover counts indices.

Log lines reuse the last progress estimate for 30 seconds or ten times the cost
of the last calculation, whichever is longer. The final stage message refreshes
the estimate. Use `survival run <exp-dir> --no-progress` or
`survival policy run <exp-dir> --no-progress` to log just the timestamp and
message. This also suppresses the five-second policy heartbeats. Both commands
accept the flag with `--background`. The terminal panel, `survival status`,
`survival policy status` and their watch modes still read current evidence.

Terminal timestamps and ETAs default to **Asia/Seoul** (UTC+09:00). Configure
`display.timezone` as `"UTC"` (or another IANA zone) in
`~/.config/test-survival/config.toml`; `XDG_CONFIG_HOME` selects an alternative
config directory. This is separate from `experiment.yaml`: stored state/logs
remain UTC, and fingerprints/resume behavior are unchanged. See
[tool settings](docs/tool-settings.md) for the TOML example, precedence, background
logs, and validation behavior.

Foreground runs automatically reserve the bottom two terminal rows for the same
panel when stderr is a TTY, with logs scrolling above. Use `--no-panel` on `run`
or `status --watch` to disable it. The panel shows
stage progress, percent, remaining time, elapsed time, and estimated finish;
`+` marks completed stages, `>` the current stage, `-` pending stages, `~` stale
completed stages after a configuration change, and `!` failures. Watch mode prints
a final plain status after restoring the terminal, including when stopped with Ctrl+C.
Its units are builds, items, methods, files, methods, commits, indices, and tables
for prepare through report. Generation counts focal methods per round/prompt,
with calls as a secondary count. KTester counts completed case generation or
repair from its output directory, not initial Java frameworks or repair calls.
While an author tool runs, `state/log.txt` also receives a plain progress line every
two minutes with methods done/total, responses so far, and the class under repair.
The panel abbreviates repair class names to fit alongside the metrics or stage
marks. For older workers without per-method repair records, the active class is
unknown: their log contains repair starts but cannot establish when a class finished.

Batch progress waits for its measurement inputs before auditing completion.
Status and progress inspection are read-only, including exclusion-summary
calculation; only measuring stages publish that summary.
Watching an already-running experiment only reads its evidence; the periodic
log lines require the run itself to have started with this version.

Panel detection uses stderr: redirecting stderr disables the panel, while piping
stdout alone leaves it enabled. Stdout log lines contain no ANSI controls. If you
echo stdout back to the same terminal with `tee`, use `--no-panel` so that `tee`'s
independent terminal writes cannot interfere with panel rendering.

The estimate uses that stage's throughput in the current attempt. Cached records count toward completion but not toward the current attempt's throughput.

The estimate is unknown until there is enough evidence or when the total is unknown. Adaptive KTester and TestPilot call totals remain unknown until generation stops.

## 6. Stopping and resuming

Stop the recorded run:

```sh
survival stop /absolute/path/to/target-fork/experiments/first-run
```

Stop verifies the saved process identity, blocks new native Ouédraogo and TestPilot model requests, and waits up to 300 seconds for in-flight calls to write `run.json`. Use `survival stop <exp> --wait SECONDS` to set the limit or `survival stop <exp> --no-wait` for immediate termination. The wait applies to native model calls, including those in policy pools. Builds, test executions and KTester proceed directly to termination once the native calls finish or the limit expires.

Stop reports how many calls finished and how many were still in flight at termination. It terminates the coordinator and workers, confirms the run's Docker containers are gone, and marks the running stage failed with `stopped by user`. You can resume as soon as stop succeeds.

`survival stop` uses SIGSTOP/SIGKILL, which prevents foreground panel cleanup.
If you stop a foreground run from another terminal, run `reset` in the original
terminal to restore normal scrolling and clear stale panel rows. The same recovery
applies after an OOM or other hard kill. Ctrl+C and SIGTERM allow normal cleanup.

If cleanup fails, resumption stays blocked. Restore Docker access if needed and repeat the stop command to finish cleanup.

Draining requires the running coordinator to support native call tracking. A live run started by an older version may also lack a saved process identity. Stop refuses to signal that PID because it cannot verify ownership.

Only one process may run an experiment at a time. Resume with the same run command:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --background
```

Completed stages with matching configuration hashes are skipped. An interrupted stage keeps the evidence below.

| Stage | What is kept and what happens on resume |
| --- | --- |
| prepare | Build records, checkouts, and baseline evidence remain. Valid cached work can be reused. |
| scope | Written surveys and denominator evidence remain. Scope selection reruns. |
| generate | Finished rounds and recorded model calls remain. Completed, current groups are skipped; other groups revisit their rounds using saved evidence. |
| screen | The stage reruns to rebuild funnels and frozen denominators. Valid per-file validation records can be reused. |
| control | The stage reruns the anchor control check. Valid cached group records can be reused. |
| survive | Per-commit, per-group records remain. Valid records are reused and survival summaries are rebuilt. |
| cover | Per-commit coverage records remain, including anchor records when requested. Valid records are reused and coverage summaries are rebuilt. |
| report | Written report files remain. Report generation reruns. |

A native call with `request.json` and no `run.json` has an unknown outcome. Resume normally to keep that safeguard, or use `survival run <exp> --resend-interrupted` (also available on `survival policy run`) to send it again. **A re-sent call may duplicate a request the provider already answered and charged.**

Before sending, the CLI moves the interrupted attempt to `<exp>/interrupted-ledgers/<UTC timestamp>/<original experiment-relative path>`. An interrupted second attempt moves only its `attempt-2/` directory. The JSON array in `interrupted-ledgers/index.json` records both relative paths, the SHA-256 of the original `request.json` bytes and the UTC time. Completed calls are reused. The flag applies to that invocation and preserves stage hashes.

Stage exceptions are saved in `state/<stage>-error.txt`. The failure log line names the file, including when no other evidence exists yet.

## 7. Changing configuration after a run

The CLI hashes result-affecting YAML settings as written, before filling defaults.
The survive, cover and report hashes also contain the survival rule itself, so a
run completed under the removed cumulative rule is measured again even when its
YAML names neither `survival.definition` nor `coverage.groups`; `rehash` does not
accept those three stages of such a run.
Changes invalidate the affected stage and all later stages. Scheduling and host
wiring do not affect stage hashes: `runner.workers`, `runner.reuse`,
`runner.docker.mounts`, `runner.docker.env_file`, and `model.env_file` are ignored.
Docker mounts and env files in generator overrides are ignored as well.
`runner.docker.image`, `runner.docker.compose_files`, timeouts, and JVM settings
remain in the hash. Build, raw test-run, and per-method coverage cache keys also
ignore scheduling and host wiring. Runner implementation/provenance changes can
still invalidate cached measurements.

Run `rehash` **once on experiments created before this hash-policy change**, after
any active run has finished and before editing `experiment.yaml` at all (a resume
recognizes legacy hashes only while the configuration is unchanged; even an
operational edit such as `runner.workers` made first leaves completed stages
unrecognizable, and the resume invalidates and reruns them):

```sh
survival rehash /absolute/path/to/target-fork/experiments/first-run
```

This updates only `config_hash` in completed stage state files whose stored value
matches the current configuration hashed under the previous scheme. Stages whose
hash matches neither scheme are left unchanged, with a message that the configuration
changed after that stage completed. It preserves failed/pending stages, other state fields, group and
round hashes, evidence, and logs. It refuses to run while the experiment lock is held,
and requires the existing `state/run.lock` created by a run (never deletes or replaces
that lock inode). Recognizable legacy completed-stage hashes stop a normal resume
with a `rehash` instruction before any stage is invalidated. When generation is
subsequently entered, compatible legacy group/round ledgers are reused; forcing one
group does not force unrelated groups to generate again.
It does not validate or rerun results; subsequent result-affecting configuration
changes should go through normal stage invalidation.

| Changed setting | Earliest affected stage |
| --- | --- |
| `project`, `anchor`, `range`, result-affecting `runner` settings, `dev.stable_runs`, `dev.unmapped`, or `dev.discovery` | prepare |
| `scope`, other `dev` settings, or generator names and methods | scope |
| `model` or other generator settings | generate |
| `screen` | screen |
| `survival` | survive |
| `survival.execution` | control |
| `coverage` | cover |
| Other report inputs | report |

When a developer group uses `coverage-scoped`, changes to `survival.environment_errors` also invalidate scope. Historical per-method evidence used those retry settings; new scope measurements use bounded per-test coverage batches without flaky rescue.

Use a normal run to process stale stages and their successors. Use `--until` to stop after a selected stage:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --until scope
```

A run through `prepare`, `scope`, `generate`, `screen`, or `control` resolves the entire configured range, builds the anchor, and runs or imports the developer baseline. Prepare progress counts the anchor build and shows the range builds as deferred. Resume with `survival run <exp-dir>` to build the saved range before `survive` and reuse the completed anchor stages. A fresh run through `survive` or later builds the range during prepare.

Use `--stage` to run only one stage. Every earlier stage must already be completed with its current configuration:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --stage survive
```

Add `--force` to execute the selected stage even when it is marked complete. Stage-level caches may still reuse valid records:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --stage survive --force
```

Use `--group` with `--stage generate` to select one configured generator group:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --stage generate --group ouedraogo --force
```

Forced generation archives the group's old generated directory under `work/generation-history/` before regenerating it. Run the pipeline again afterward to process downstream stages.

## 8. Replaying archived generation

Create a separate replay experiment and edit its YAML to match the archived inputs and generator group names:

```sh
survival init /absolute/path/to/target-fork/experiments/replay
```

Import generated artifacts to replay them without new model calls:

```sh
survival import /absolute/path/to/target-fork/experiments/replay --from /absolute/path/to/reference --what generated
```

Optionally import the archived stable developer baseline:

```sh
survival import /absolute/path/to/target-fork/experiments/replay --from /absolute/path/to/reference --what dev-baseline
```

Run the replay:

```sh
survival run /absolute/path/to/target-fork/experiments/replay
```

Imports record copied-file hashes and synthesize round manifests from archived directories and funnels. See the [reference replay configuration](examples/jsv-run2/experiment.yaml) for a complete example.

Both developer import modes preserve and checksum `dev/dev-unmapped-excluded.csv`
when present, remove a stale destination audit when the source has none, and refresh
anchor exclusion counts and notes immediately. Dependent scope, funnel, and report
outputs are invalidated so their disclosures are rebuilt even when prepare is reused.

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
raw coverage, and control records. Unmatched groups retain their denominators.
Scope and screen retain the imported frozen populations. Control, survive, and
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

## 9. Dashboard

Create an `experiments.yaml` file with a list of experiment paths, titles, and layouts:

```yaml
experiments:
  - path: /absolute/path/to/target-fork/experiments/first-run
    title: First experiment
    layout: unified
```

Supported layouts are `unified`, `per-group`, and `testpilot-ss`. See [examples/experiments.yaml](examples/experiments.yaml) for examples of historical layouts.

Build the dashboard:

```sh
survival dashboard build --experiments experiments.yaml --out dashboard
```

Open `dashboard/index.html` in a browser. It is a single offline file and works from `file://`.

## 10. Archiving finished experiments

Set `archive.destination` in the [user tool settings](docs/tool-settings.md),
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

See [Archives](docs/result-formats.md#archives) for the complete layout and
verification details. A verified file in Google Drive for desktop is verified
through the local filesystem; this command does not query remote upload status.

## 11. Further reading

Read [docs/design.md](docs/design.md) for configuration details, stage behavior, and generator design.

Read [docs/result-formats.md](docs/result-formats.md) for saved evidence schemas and report formats.

Checkpoint/regeneration experiments are a separate post-baseline stage family:
`survival policy plan|run|status <exp>`. See
[regeneration policies](docs/regeneration-policies.md) for configuration, source
snapshots, shared runs, per-test coverage, and the two validated project plans.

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
[checkout lifetime and restoration](docs/result-formats.md#checkout-lifetime-and-restoration).
Dependency verification stores JSON separately from command diagnostics, including
Docker Compose startup messages.

Use `survival run EXP_DIR --keep-work` or `survival policy run EXP_DIR --keep-work`
to retain successful working files for inspection. Default cleanup preserves
failed evidence, model outputs, compiler caches, force histories, and KTester
completion records. `results/work-cleanup.json` reports scratch bytes removed and
failed subtrees retained; see [scratch cleanup](docs/result-formats.md#successful-stage-scratch-cleanup).

After KTester cleanup, increasing `rounds.max` reuses completed archived rounds
without repeating model calls. Report regeneration refreshes the retained
completion record, including when an older cleanup removed dataset metadata.

Lowering `rounds.max` uses only archived rounds numbered at or below the new
maximum. Completed retained rounds are reused without model calls or credential
access; `rounds.json` is rebuilt with the active rounds and stopping reason.
Higher round archives stay untouched on disk as evidence and are left out of
screening, funnels, frozen denominators, policy pools, progress and reports.

Compiler history uses one append-only gzip journal per index instead of one
folder per javac call. Start/finish records preserve interrupted calls, failed
compiler output stays complete, and legacy event folders remain readable. See
[compile-event journals](docs/result-formats.md#compressed-compile-event-journal).

Large coverage XML/lines, raw measurement JSON and per-method developer coverage
are written as `.gz`, including inside policy pools. Logical record paths keep
their original names; built-in status, reports, imports and policy readers accept
both plain and compressed results. Use `gzip -dc FILE.gz` for external tools.
Summary CSV/JSON, state, report/Sheets inputs and `generated/` retain their formats.
