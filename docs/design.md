# Design

## Experiment model

An experiment takes a Java project, an anchor commit `t`, and a first-parent range ending at a fixed commit. Developer tests are frozen at `t`; configured generators produce additional test groups. Each group's population is frozen at `t` without filtering by outcome: every developer method the build ran at `t`, and every generated test method counted by parsing at the end of `generate`. Survival compiles and runs every frozen method at `t` (row `#0`) and at every evaluated commit of the range. The run at `t` is the outcome of generation: `results/tests-at-t.md` reports, per group, how many frozen methods pass there and how many do not. From `t` on a group is its frozen methods that pass at `t` (`results/passing-at-t.json`): they are the fixed denominator of survival and the methods whose lines are the group's coverage. A group's survival at a commit is the number of them passing there: a method that does not pass at a commit stays in the denominator, is run again at the next evaluated commit, and counts again once it passes, so the curve can rise as well as fall. A method that does not pass at `t` is in no survival count and no coverage, also when it passes later. Coverage at a commit is the union over every followed method of the group executed there, passing or failing, and reports summarize survival and changed-line coverage.

The implementation supports Maven projects and JUnit 4 or JUnit 5. JavaScript combinations are reserved in the schema and rejected as unimplemented. The reference replay configuration is [examples/jsv-run2/experiment.yaml](../examples/jsv-run2/experiment.yaml).

## CLI

```sh
survival init  <exp-dir> --language java --build maven      # writes a commented experiment.yaml template
survival run   <exp-dir> [--until <stage>] [--stage <stage>] [--force] [--background] [--group <generator>]
survival show  <exp-dir> <stage>                            # prints the stage's summary table
survival status <exp-dir>                                   # per-stage status, denominators, survivors
survival import <exp-dir> --from <other-exp-dir> --what generated[,dev-baseline]
survival dashboard build --experiments <experiments.yaml> --out <dir>
```

Stage order: `prepare, scope, generate, survive, cover, report`. The `control` stage, which ran every frozen method once more at `t`, was removed: `survive` now measures `t` itself as row `#0`. The last tool commit with a `control` stage is `4cc0b43`. The `screen` stage, which compiled and ran the generated tests at `t` and kept only those passing every run, was removed as well: `generate` counts the generated tests by parsing, and a test that does not compile or pass at `t` is broken at `#0`. The last tool commit with a `screen` stage is `90066f8`.

Resume rule. Each stage declares the configuration sections it depends on (table below). Before running a stage, compute the SHA-256 of the canonical JSON of those sections as the user wrote them, before defaults are filled in. Adding a new optional key to the schema must not change the hash of an existing `experiment.yaml` that does not use it; `tests/test_config.py` pins the per-stage hashes of `examples/jsv-run2/experiment.yaml` so this is caught. If `state/<stage>.json` says `completed` with the same hash, skip the stage. If the hash differs, run the stage and every later stage again; do not delete earlier stages' outputs. `--force` runs the named stage regardless of the hash. `--until <stage>` runs through that stage and stops. `--stage <stage>` runs only that stage (fails if earlier stages are not completed).

When `--until` selects any stage from `prepare` through `generate`, prepare records the resolved commit list and changed paths, builds index 0, and completes the developer baseline and runner setup. Only index 0 counts toward prepare progress. The presence of `state/range-builds.json` records outstanding range builds. Its status starts as `deferred` and changes to `running` or `failed` during a later attempt. The first run that reaches survive uses the saved indices and paths with the usual build workers and skip rules. If configuration changes or `--force` reruns prepare on a full run, the marker reads `in-prepare` while prepare handles the outstanding builds. The coordinator removes the marker after publishing the per-index records and `results/commits-check.md`. A failed attempt can be retried with the same run command. Policy planning and execution require the operator to finish any outstanding builds in the experiment or its read-only baseline with `survival run <exp-dir>`.

A fresh run through survive, cover, or report builds the range in prepare. Previously completed prepare states without the marker follow the same resume rules and keep their stage hashes.

`--background` detaches the run, writes a PID and a log path to `state/run.json`, and returns. `status` reports whether that process is alive and shows the last log line. A second `run` while one is alive refuses to start.

`import` copies, from another experiment folder, either `generated/<group>/` for every group whose name exists in both configurations (`--what generated`) or `dev/dev-methods-all.csv` and `dev/dev-denominator.csv` (`--what dev-baseline`). It records the source path and the SHA-256 of every copied file in `state/import.json`, marks the copied generator groups as generated (the next run of `generate` only counts their tests) or the Dev-baseline part of `prepare` as completed for the destination configuration, retaining copied-file provenance. An archived source folder may not contain files that only this tool writes (for example `generated/<group>/rounds.json`); `import` synthesizes those from what is there: `rounds.json` is built from the `round<N>` and `round<N>-retry<k>` directories and their `funnel.json`, with `source: imported`. This is how the acceptance test replays an experiment without new model calls.

Every stage writes a short human-readable summary to stdout and appends it to `state/log.txt`.

## Configuration (`experiment.yaml`)

Full schema with defaults. Unknown keys are an error. `init` writes this with comments.

```yaml
name: string                    # required. Used in reports and the dashboard.

project:
  repo: path                    # host path of the project fork
  language: java                # java | javascript   (javascript: see javascript.md)
  build: maven                  # maven for java; npm | pnpm | yarn | auto for javascript
  module: "."                   # module directory relative to repo (multi-module: e.g. ta4j-core)
  test_framework: auto          # auto | junit5 | junit4   (auto: junit4 when the module's test classpath has junit:junit and no jupiter engine)

anchor: string                  # tag or sha of t

range:
  branch: origin/master         # ref whose first-parent history is walked
  end: null                     # sha. If null, resolve branch at prepare time and record the sha in anchor.json.
  mode: first-parent            # only value
  limit: null                   # int. Keep only the first N commits after t.
  skip_untouched: none          # none | module | main-sources  (see Rules below)

scope:
  rule: change-ranked           # dedicated-test | change-ranked | explicit   (which classes are candidates)
  rank_by: change-count         # change-count | method-count   (how candidates are ordered; ignored for explicit)
  min_methods: 3                # class must have at least this many focal methods
  exclude_accessor_heavy: true  # drop classes where more than half of the methods are trivial accessors
  target_methods: [50, 80]      # change-ranked: stop adding classes once the focal method total is in this range
  max_classes: 10
  classes: []                   # explicit: fully qualified class names
  min_classes: 1                # stop if fewer classes are selected

dev:
  unmapped: error                # error | exclude; exclude unmappable baseline cases from every Dev group
  stable_runs: 1                # baseline runs at t; every method the build ran in any of them enters, passing or not
  groups:                       # one or more developer groups; each becomes a column. Shorthand `dev: {denominator: project, stable_runs: 1}` means one group named `dev`.
    - name: dev
      denominator: project      # project | scope-targeted | coverage-scoped
    - name: dev-scope
      denominator: coverage-scoped
      derive_from: dev          # survival is derived from this group's raw records instead of re-running; coverage still runs

model:
  provider: openrouter
  name: openai/gpt-oss-120b
  env_file: ~/_projects/experiment-projects/KTester/docker/.env # optional; no default file, process environment takes precedence
  env_key: OPENROUTER_API_KEY

generators:                     # generator groups follow the configured developer groups
  - name: string
    method: ktester             # ouedraogo | ktester | testpilot
    impl: author-tool           # author-tool | native
    tool_path: path             # author-tool only
    tool_repo: url              # author-tool only: a remote of the checkout must be this repository
    tool_commit: hash           # author-tool only: the checkout's HEAD
    tool_branch: null           # optional: the commit must be on this branch of tool_repo
    params: {}                  # method-specific, see Generators below
    docker: null                # optional override of runner.docker for this generator only (e.g. the KTester compose on JDK 17 while the runner uses JDK 25)
    rounds:
      max: 1
      until_dev_matched: false  # stop rounds once kept methods >= the first dev group's denominator
      stop_after_zero_compile: 2 # after N consecutive rounds without a file holding a counted test, stop this group and record 0. 0 disables.
    context:
      dependency_signatures: {enabled: false, max_types: 15, max_lines: 400}
    prompt:
      api_constraint: false
      import_hints: false
    postprocess:
      import_repair: {enabled: false, passes: 2}

population:                     # the generated populations fixed at the end of generate
  dedup: exact-body             # only value
  matching: none                # none | subsample-to-dev
  exclude: {}                   # optional; group -> class, class#method or generated file selectors

survival:
  definition: per-commit-fixed-denominator   # only value
  flaky_rerun: 1
  build_fail: carry-over        # only value
  environment_errors:           # failures caused by the execution environment, not by the code under test
    patterns: []                # substrings matched against the failure message, e.g. ["java.net.BindException"]
    max_reruns: 3
    backoff_seconds: 5

coverage:
  changed_line: true
  at_anchor: true
  groups: executed              # only value: every group method executed at the index

runner:
  docker:
    compose_files: []           # list of compose files, run via `docker compose -f ... run --rm <service>`
    service: ktester
    image: null                 # alternative to compose: a plain image run with `docker run --rm`, e.g. survival-java:25 built from docker/java/Dockerfile with --build-arg JDK_VERSION=25
    m2_volume: survival-m2       # image mode: named volume at /root/.m2; reused across containers
    mounts: {}                  # host path -> container path, used to translate paths in commands
    env_file: null              # passed to the container when image is used
  reuse:
    checkouts: null             # path to an existing checkouts dir (host path), used read-only to seed work/checkouts
    classpath_cache: null       # path to an existing classpath cache dir
  workers: {build: 4, survive: 4, cover: 4}
  timeouts: {build: 600, compile: 300, test_class: 120}
  jvm: {launcher: 1g, javac: 512m, jacoco: 1g}
  cache:
    classpath: pom-sha256       # pom-sha256 | none
    node_modules: lockfile-sha256
```

Validation errors name the key and the allowed values. The implemented combinations in this work are `language: java` + `build: maven` with `test_framework` junit5 or junit4, generators `ktester/author-tool`, `ouedraogo/native` and `testpilot/native`; and `language: javascript` + `build: npm|pnpm|yarn|auto` with `survival.execution: batch`, generators `ktester/native`, `ouedraogo/native` and `testpilot/author-tool` (see [JavaScript projects](javascript.md)). Any other combination fails validation with "not implemented in this version of the tool" and the key.

## Stages, outputs, hash inputs

All paths are relative to the experiment folder. File names are fixed and identical to the hand-run experiment so that the dashboard and the acceptance comparison work.

| Stage | Work | Outputs | Hash inputs |
|---|---|---|---|
| prepare | Resolve anchor and range end. Checkout `t` into `work/checkouts/0`, build. Copy the test sources at `t` to `dev/src-test-t/`. Run the Dev suite `dev.stable_runs` times (default 1), record per-method states. List first-parent commits `t..end`. For each commit, during prepare or on the first run through survive, checkout into `work/checkouts/<index>`, compile production code with the classpath cache, record build status. | `results/anchor.json`, `results/commits.csv`, `results/commits-check.md`, `results/builds/<index>.json`, `results/builds/logs/`, `dev/dev-methods-all.csv` | project, anchor, range, dev.stable_runs, runner |
| scope | Survey production classes: focal method count, whether a dedicated test class exists, number of commits in range that change the class, accessor ratio. Apply `scope.rule` and `scope.rank_by`. Build each Dev group's denominator by its rule from every method the build ran at `t`, passing or not (`coverage-scoped` runs the per-method coverage pass and keeps the methods that executed a scope line). Build the KTester population file when a ktester group exists. | `population/class-survey.csv`, `population/accessor-audit.csv`, `population/scope.md`, `population/ktester-population.csv`, `results/scope-selection.json`, `dev/<group>-denominator.csv` (the first group keeps the historical name `dev/dev-denominator.csv`), `dev/<group>-excluded.csv`, `results/dev-method-coverage-t.csv`, `results/dev-method-coverage-t/` | + scope, dev, generators[].name/method |
| generate | For each generator group, run rounds under the stop rules. Archive everything. Then count every round's test methods without compiling or running them: the JDK parser reads the round's files (all at once, or one at a time when any file fails to parse); a file the parser rejects is counted by its `@Test`-style annotations, and a file where neither finds a test is listed as uncountable. Drop exact duplicate bodies (SHA-256 of the method body without whitespace) and audit test methods of one class sharing a name (overloads with different bodies, which a run cannot tell apart), apply `population.exclude` and `population.matching`, and freeze the denominators once every group is generated (a group-only run leaves that to the run that generates the last group). | `generated/<group>/round<N>/...` (see Generators below), `generated/<group>/rounds.json`, `generated/<group>/round<N>/population.json`, `funnel.md` and `funnel.json`, `results/llm-<group>-denominator.csv`, `results/frozen-denominators.json`, `results/denominators.json` | + model, generators, population (a generator group's own generation hash covers only that generator's entry) |
| survive | Phase A at `t` (index 0) and over all commits for all measured groups. Every frozen method runs at every index. A method that does not compile, does not run, or does not pass at `t` is recorded in `results/tests-at-t.csv` and is not followed: the denominator from `t` on is the frozen methods passing at `t` (`results/passing-at-t.json`); derived Dev groups are filtered from their source group's records; skipped commits (`range.skip_untouched`) get placeholder records. | `results/raw/<index>-<group>.json`, `results/raw-derived/<index>-<group>.json`, `results/skipped-commits.csv`, `results/tests-at-t.csv`, `results/passing-at-t.json`, `results/survival.csv`, `results/state-changes.csv`, `results/test-outcomes.csv` | + survival, range.skip_untouched |
| cover | Phase B at the coverage indices for all groups. | `results/changes/<index>.json`, `results/coverage/<index>-<group>.xml`, `results/coverage/<index>-<group>-lines.csv`, `results/raw-coverage/<index>-<group>.json`, `results/changed-lines.csv`, `results/coverage-commits.csv`; with batch execution also `results/per-test-changed-lines.csv.gz`, `results/per-test-changed-lines-commits.csv`, `results/per-test-changed-lines-tests.csv` | + coverage |
| report | Tables 1 to 6, coverage at t, figure, consistency, README section. | `results/table1-survival-by-event.md`, `table2-breaking-commits.md`, `table3-changed-line-coverage.md`, `table4-exposure-vs-break.md`, `table5-test-outcomes.md`, `table6-per-test-changed-line-coverage.md` (batch execution), `coverage-t.md`, `figure1-survival-by-commit.svg` (+`.png`), `consistency.md`, `survival-consistency.json`, `coverage-consistency.json`, `final-summary.json` | (everything) |

## Generators

Common interface (`generators/base.py`): `generate(round_no) -> RoundResult` where `RoundResult` lists the produced test files, the model call records, and a funnel. Generators never filter the tests they produce; the end of `generate` counts them all. Author-tool wrappers preserve every file the tool produced, even when the tool crashed mid-way, and record the crash in `generated/<group>/round<N>/run.json`.

Round loop (`rules/stop.py`), applied by `stages/generate.py` using only the group's `rounds` configuration:

1. Run round N. Count its test methods (the same counting that freezes the denominators) and write `funnel.json`.
2. If `stop_after_zero_compile > 0` and the last `stop_after_zero_compile` rounds all had 0 files holding a counted test, stop this group, record `stopped: zero-compile` in `rounds.json`, and continue with the next group.
3. If `until_dev_matched` and the cumulative kept methods across rounds >= the first dev group's denominator, stop.
4. If N = `rounds.max`, stop.

Each generation attempt uses a new round number; zero-compile results do not retry the same round. The importer still recognizes archived `round<N>-retry<k>` directories as rounds of their own.

### `ktester` / `author-tool`

Set `tool_path` to the KTester runtime checkout, and `tool_repo` and `tool_commit` to its repository and commit. For per-class repair recovery, use `tool/ktester-runtime` with the signature-based helper merge and per-class exception guard. The adapter also checks visit counts when an older runtime catches and logs a project failure. Preparation records the checkout’s HEAD as `ktester_base` in `anchor.json`.

The wrapper ports `prepare_ktester.py` (dataset preparation from `population/ktester-population.csv`, `DatasetPrepare`, then deterministic id renumbering from `renumber_dataset_ids.py` into `rules/matching.py`), `generate_ktester.py` (params `fix_tries`, `temperature`, `workers`), and `record_ktester_completion.py`. Output layout under `generated/ktester/round1/`: `json-schema-validator/test_classes/*.java` (the tool's output tree, project name as the tool writes it), `raw-responses/`, `generation.log`, `run.json`, `time/`, `sources/` (flat copy of produced test files), `funnel.json`, `funnel.md`. The tool is invoked inside the container defined by the generator's `docker` override when present, otherwise `runner.docker`. The KTester tool needs JDK 17; when the runner image is a newer JDK (ta4j-core needs 25), the override points at the KTester compose.

### `ouedraogo` / `native`

Five prompt templates (`ZSL`, `FSL`, `CoT`, `ToT`, `GToT`) are packaged in `generators/parts/templates/` and preserve the archived jsoup templates. One model call per prompt type per scope class per round (5 classes × 5 types = 25 calls). Parameters `temperature`, `max_tokens`, `prompts` (list of enabled types). The native generator ports `generate_ouedraogo.py`, `tools/ouedraogo/generate.py`, `render_cut_prompts.py`, `extract_v2.py`, `extract_llm.py`, `dedup_lib.py`. Output layout under `generated/<group>/round<N>/`: `prompts/<Class>/<TYPE>.txt`, `raw-responses/`, `records/`, `runs/`, `sources/<Class>/<TYPE>/<TestClass>.java`, `validation/`, `validation-logs/`, `funnel.json`, `funnel.md`, `generation.json`. Every model call is recorded with request parameters, response metadata, and timing; never the key.

The native generator has four optional adjustments. The acceptance configuration enables the API constraint, dependency signatures and import repair for the adjusted groups.

`prompt.api_constraint: true` appends these two sentences after the class source, identical for all five prompt types:

> Use only classes, constructors and methods that appear in the class source above or in the dependency signatures below. Do not use APIs from other versions of this library. Construct real objects through the constructors or factory methods shown instead of mocking; do not mock or subclass abstract classes or interfaces of this library.

`context.dependency_signatures.enabled: true` appends, after the constraint, one block per referenced project type: `// public API of <FQN>` followed by the type header with its declaration modifiers (`public abstract class ... extends ... implements ...`, `public interface ...`, `public enum ...`, nested `public static class ...`), constructors, and public/protected method signatures without bodies. Type parameters are printed only when the declaration has them. Varargs print as `Type...`. Referenced types are: imports under the project's base package (including nested types), same-package types used in field declarations, constructor parameters and method signatures, and the superclass chain. Order: superclass chain, constructor parameter types, field types, the rest. Cap at `max_types` types and `max_lines` lines; when the cap cuts, keep the earlier ones and record the omitted types in `prompts/<Class>/dependency-block.json`. Before any model call, render all blocks and fail the stage if any block contains `<>` with nothing inside or a malformed type header (package-private types legitimately have no access modifier) (this is the pre-call gate of the hand-run addendum). The Ouédraogo context helper lives in `generators/parts/java/DependencyInventory2.java`; the legacy copy in `adapters/java` remains unchanged because its bytes are part of completed runner provenance. The context helper uses the runner's JDK (17+) syntax parser, preserves record components and sealed `permits` clauses, and falls back to the AST for synthetic parameter positions. An unrenderable type produces an `S` row (FQN, source file, reason) in `source-api-inventory.tsv` and an entry in `skipped-types.json`, with no partial type/API rows. Parser errors also produce `D` diagnostic rows; other types remain available.

#### Import hints

Set `generators[].prompt.import_hints: true` on a native Ouédraogo group to include the package and imports. Every template places the same block at the end of its class-source placeholder, after the optional API constraint and dependency signatures. Any remaining template instructions follow it. This example shows the fixed wording and the JUnit 4, Hamcrest and Mockito imports supplied by the runner.

```java
// Use this package and copy the imports your test needs.
package p;
// Write nested types as Outer.Inner. When several outer classes declare the same simple name, qualify it with the declaring outer class.
import p.Owner;
import q.Ast;
// Use Ast.Literal.
import q.Core;
// Use Core.Literal.
import org.junit.Test;
import static org.junit.Assert.*;
import org.hamcrest.Matchers;
import static org.hamcrest.MatcherAssert.assertThat;
import org.mockito.Mockito;
```

Importing each outer class once lets the test use both nested types without a simple-name collision. When two outer classes share a name, the later one gets a fully qualified spelling. A conflicting library type also gets a fully qualified spelling. For an unnamed package, the package line becomes `// Use the unnamed package. Omit the package declaration.` and project types in that package get usage comments.

The block lists the class under test first, then project types from its source imports, then each included dependency and project types named in its printed signature. The compiler resolves signature names in the declaring file. Wildcard imports contribute referenced project types. Each block independently uses `context.dependency_signatures.max_types` and `max_lines`, including when signatures are disabled. The import block counts unique project types (including the target) and all physical lines. It keeps the earliest complete entries and reserves space for the library lines. A line budget too small for the fixed lines and target fails before any call.

Each round saves the exact block in `prompts/<Class>/import-hints.txt`. Its sibling `import-hints.json` lists included types, types omitted by the caps, and types without an accessible inventory declaration. The pre-call gate validates package and import syntax, name collisions, included types, library lines and caps for every class before the first request. New native round entries in `rounds.json` record the effective `import_hints` boolean.

Omitting the setting or writing `false` preserves the original prompt bytes and hashes. Enabling it changes each affected call's `prompt_sha256`, the selected group's and aggregate `generate` configuration hashes, and the cumulative `survive`, `cover` and `report` hashes. The `prepare`, `scope`, other groups' generation hashes and runner fingerprints retain their values. Policy pools use the same renderer at their regeneration commit. Their merged generator settings contribute to the policy execution hash. A prompt-only policy override preserves the planning hash.

`postprocess.import_repair.enabled: true` runs after extraction and before the tests are counted, without model calls: compile each extracted file once; for every `cannot find symbol ... class X` where `X` resolves to exactly one type in the `t` source inventory (top-level or nested) or to exactly one type in `org.junit`, `org.junit.jupiter.api`, `org.mockito`, `org.mockito.stubbing`, `org.mockito.invocation`, `org.hamcrest`, add the import and compile again; at most `passes` passes; change nothing but import lines. Keep the pre-repair source as `<file>.pre-repair` beside the repaired file and record every added import per file in `round<N>/import-fixes.json`.

Compile-failure classification (`results/<group>-round<N>-compile-failures.json`): for every file that failed to compile, categorize the first diagnostic into `missing-import`, `signature-mismatch`, `unknown-api`, `syntax`, `other`, following `audit_run2.py`'s categories where it has them.

### `testpilot` / `native`

This Java adaptation of TestPilot (Schäfer, Nadi, Eghbali and Tip, IEEE TSE 50(1), 2024) generates one JUnit 4 method per response. Each row of `population/methods.csv` supplies a scoped class, signature and source line. A parse-only JDK helper finds the corresponding declaration, strips annotations from the signature header, and preserves the original definition and raw Javadoc. An unmatched row stops generation before model calls.

Each method starts with its signature. The body, Javadoc and documentation examples are independent additions. The generator requests every available combination, even after a test passes. With one completion, one optional material costs two material calls, two cost four, and three cost eight. Each extracted material candidate that fails parsing, compilation or stable execution receives one retry. This includes a timeout or a method absent from the launcher report. A retry is terminal. A response with no extractable test is recorded as `no-test`.

The paper used completion-style generation. Here each request is a chat with one user message, with one response by default. The scaffold starts with package and import hints for the target class, includes the pinned JUnit 4 test imports, and ends immediately after the test method's opening brace. Every material line above the class opens with `// `. The order is numbered usage snippets, Javadoc, fully qualified class name, method header, then definition. The class name and header appear in every scaffold.

The material request uses the following wording.

````text
Complete the JUnit 4 test class below. Write exactly one @Test method that tests {display}. Return the complete test class in one ```java code block. Keep the package declaration and the class name exactly as given.

```java
{scaffold}
```
````

A retry includes the extracted source and the recorded compiler diagnostic or method failure message. Diagnostic lines keep their order and a limit of 4,000 characters. Experiment and work paths appear relative to the experiment.

````text
The test below fails. Return the fixed complete test class in one ```java code block. Keep the package declaration and the class name exactly as given.

```java
{failing test source}
// the test above fails with the following error: {error}
// fixed test
```
````

Documentation comes from Git blobs at the generation commit. Markdown contributes Java and unlabeled fenced blocks. Java files under `example`, `examples`, `demo` and `samples` contribute a window around a matching call. Build output and experiment directories are excluded. Matching uses the method name, so overloads share examples and common names may match unrelated calls. Selection is ordered by file path and position. Long blocks are cropped around the call. Each selected snippet carries its text, file, first line and call line.

| Parameter | Default | Meaning |
| --- | ---: | --- |
| `temperature` | 0 | Model sampling temperature |
| `max_tokens` | 16384 | Response token budget |
| `completions` | 1 | Separate requests per material prompt. Each has its own outcome and possible retry. |
| `workers` | 2 | Concurrent focal methods |
| `max_snippets` | 3 | Maximum examples per method. Zero disables usage prompts. |
| `snippet_lines` | 20 | Maximum lines per example |

Under `generated/<group>/round<N>/`, a signature-only candidate for the first method of class `Counter` uses these paths.

```text
prompts/Counter/Counter_add_1_S.txt
runs/Counter/Counter_add_1_S/{request.json,raw-response.json,response.md,run.json}
sources/Counter/sig/Counter_add_1_STest.java
prompts/Counter/Counter_add_1_SR.txt
sources/Counter/sig-retry/Counter_add_1_STest.java
refinements/Counter/Counter_add_1.json
```

The class key becomes the fully qualified name when simple names collide. The position follows CSV order within the target class. Material codes append `B`, `D`, `U` to `S` in that order. Labels start at `sig` and append `-body`, `-doc`, `-usage` for the included materials. Retry IDs add `R` and retry labels add `-retry`. The original and the retry keep the same expected Java name in separate label directories. With multiple completions, the prompt text and Java name stay identical, IDs add `_c<n>`, and source paths insert `c<n>/` between the class key and label. A wrong public class name goes to javac as returned.

All material prompts and import checks precede the first call. Resume verifies the stored chat request and reads its response. A recorded retry keeps its original prompt. Transport failures allow the same second attempt as native Ouédraogo. An interrupted request without a completed call record blocks ordinary resume. The run-time option `--resend-interrupted` archives that attempt before sending the request again. Each source path has its own validation slot. Generation runs each candidate once in a single-file execution, keyed by source, run count, runner provenance and generation environment. Each refinement record links the materials, prompts, parent and retry IDs, calls, files and outcomes. `test-origins.json` groups producing prompts by test body ignoring comments. `generation.json` indexes candidates. `refinement-summary.json` reports availability, prompts, calls, extracted/compiled/passed candidates, unique tests, retries and empty extractions. `funnel.json` reports counting and deduplication by label.

Policy regeneration uses the pool's commit for both the source checkout and the Git documentation lookup. A generated member's replacement unit is the fully qualified focal class and method signature, including parameter types.

## Rules

| Rule | Values | Port from |
|---|---|---|
| `scope.rule` | Candidate set. `dedicated-test`: eligible classes that have a dedicated test class. `change-ranked`: all eligible classes (≥ `min_methods`, not accessor-heavy when enabled). `explicit`: `scope.classes` as given, no ranking. | `select_scope.py` (dedicated-test), `select_scope_run2.py` (change-ranked) |
| `scope.rank_by` | Order of the candidates. `change-count`: number of commits in range that change the class, descending (default; this is what both historical scripts did). `method-count`: focal method count, descending. Ties break by fully qualified class name. Candidates are added in that order until the focal method total lies in `target_methods` or `max_classes` is reached. | same files |
| `dev.groups[].denominator` | `project`: every Dev method of the module the build ran at `t`, passing or not. `scope-targeted`: those Dev methods in test classes that target a scope class (projects with one test class per production class). `coverage-scoped`: those Dev methods that, run alone at `t` under JaCoCo, cover at least one executable line of a scope file (projects with issue-based or suite tests). For `coverage-scoped`, `scope` runs each method of the `project` set alone with the JaCoCo agent (same selectors, caps and timeouts as `cover`, four workers) and writes `results/dev-method-coverage-t/<class>#<method>.xml`, `results/dev-method-coverage-t.csv` (`class,method,scope_lines_covered,scope_files,total_lines_covered,seconds,status`), `dev/<group>-denominator.csv` (`class,method,kind`) and `dev/<group>-excluded.csv`. A method that fails alone still enters when it covered a scope line; `survive` counts it as broken at `#0`. A method that covers no scope line is excluded and counted in the stage summary. | `baseline.py`, `select_scope_run2.py`, reference addendum 4 (`results/dev-method-coverage-t.csv`, `dev/dev-scope-denominator.csv` once that addendum has run) |
| `dev.groups[].derive_from` | When set, `survive` does not run this group: it filters the named group's raw records to this group's denominator and writes `results/raw-derived/<index>-<group>.json` (same schema, plus `derived_from`). `cover` runs this group normally. The denominator must be a subset of the named group's. `consistency.md` counts measured and derived records separately. | reference addendum 4 |
| `range.skip_untouched` | `none`: evaluate every commit. `module`: a commit whose `git diff --name-only <parent> <sha>` lists no path under `<project.module>/` and no file named `pom.xml` is not evaluated for any group; it keeps the previous counts (`evaluated: no` in `survival.csv`), is excluded from the coverage indices, and keeps its index. `main-sources`: the same with `<project.module>/src/main/` instead of the whole module directory, for single-module projects where documentation-only or test-only commits are common. Skipped commits are listed in `results/skipped-commits.csv` (`index,sha,reason`) and get a raw record `{index, sha, group, status: skipped-untouched}` per group. Frozen tests and their fixtures can only react to production code and build files, so the skip applies to every group alike. | new (needed for langchain4j-core: 3,594 commits after 0.28.0, 162 touch the core module) |
| `project.test_framework` | `junit5`: uses the existing JUnit Platform discovery and selectors. `junit4`: test methods are `@org.junit.Test` methods (kind `plain`; a class with `@RunWith(Parameterized.class)` gives kind `parameterized`; `@Ignore` methods are not enumerated); the launcher adds `junit-vintage-engine` and the JUnit 4 jar to the test classpath; method selectors use `class#method` as before. `auto` picks by the module's test dependencies. ta4j-core (t = 0.16, 647 Dev methods) is JUnit 4. | new |
| `survival.test_timeout` | JavaScript only. An integer of 1 or more, or the key left out. The time limit of tests in `survive` in place of `runner.timeouts.test_class`, which stays the limit of the stages before it: Mocha's default timeout for tests and hooks that set none, and the time after which a run that starts nothing is stopped (plus 30 seconds). Part of the survive, cover and report hashes only, so setting or changing it measures every group again from `survive` and keeps what was prepared, scoped and generated. See [JavaScript projects](javascript.md). A key written without a value is the key left out; a Java configuration that writes a value fails validation | new |
| `survival.control_failures` | Removed with the `control` stage. A configuration that still writes it fails validation; the last tool commit supporting it is `4cc0b43`. | — |
| `survival.definition` | `per-commit-fixed-denominator` (only value): fixed denominator per group, the frozen methods passing at `t`; every method is run and judged at every evaluated commit, and alive is the number passing there, so alive = previous alive − newly broken + recovered; build-failed and skipped commits are not evaluated and carry counts forward; `fail`/`error` get one rerun, a passing rerun keeps the method passing and marks it `flaky`; a compile failure of a test file breaks every denominator method in that file at that commit; a method absent from results is `absent`. The earlier value `cumulative-fixed-denominator` (a method that failed once stayed lost) was removed and fails validation; the last tool commit supporting it is `b1174d6`. Changing the value affects the survive, cover and report hashes only | `run_commit.py`, `aggregate_survival.py` |
| `survival.environment_errors` | When a method's failure message contains one of `patterns`, the failure is treated as environmental: wait `backoff_seconds`, rerun that test class, up to `max_reruns` times, separately from `flaky_rerun`. A pass during these reruns keeps the method alive and records `environment_reruns: N` on the method (not `flaky`). If every rerun fails, record the last state as the method's state at that commit. `state-changes.csv` gains no column; per-group totals of environment reruns go into `final-summary.json`. Empty `patterns` disables the feature and leaves behavior unchanged. | new |
| `population.matching` | `none`; `subsample-to-dev`: when a group's kept count exceeds the Dev denominator, keep a deterministic subsample (seeded by the group name) of Dev-denominator size. Java and JavaScript | `validate_round.py` |
| id renumbering | deterministic renumbering of KTester dataset ids when overload suffixes collide | `renumber_dataset_ids.py` |

Each rule is a pure function with unit tests in `tests/`.

## Execution and provenance

Java runs inside the configured Docker environment; the native model client runs on the host. A generator's Docker override is a complete replacement of `runner.docker` for that generator, with the same validation and defaults. Stage hashes use the configuration as written. Raw measurement hashes additionally bind resolved execution settings, source bytes, project settings, and runner components.

Dev groups retain their configured order before generator groups. `derive_from` must name another Dev group, dependencies must be acyclic, and scope validates denominator subsets. Derived raw files retain source launch evidence while filtering methods and requested IDs. Measured and derived record counts are reported separately.

Skipped commits retain indices and produce placeholders for every group. Coverage excludes skipped indices. When a required predecessor was skipped, `coverage-index-aliases.json` maps it to the preceding evaluated revision with the same production tree; the pre-image measurement uses that revision. Environmental retry totals count method attempts; derived groups inherit their source observations.

JUnit 4 fixture tests cover ordinary and parameterized methods, Ignore, Vintage execution, environment retry recovery, and per-method JaCoCo XML. JaCoCo 0.8.12 remains the choice for existing class files through Java 22; newer class files select 0.8.14, which [officially supports Java 25](https://www.jacoco.org/jacoco/trunk/doc/changes.html). Jar hashes are pinned in the package manifest.
