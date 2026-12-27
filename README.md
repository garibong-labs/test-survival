# test-survival

Run reproducible commit-survival and changed-line-coverage experiments for frozen developer tests and LLM-generated tests on Java and JavaScript projects. Each experiment uses one YAML configuration and keeps its evidence in an experiment folder.

```mermaid
flowchart LR
  subgraph Host["Host machine"]
    YAML["experiment.yaml"]
    CLI["survival CLI<br/>Python 3.12"]
  end
  subgraph Docker["Docker"]
    Runner["Runner image survival-java<br/>Maven build, JUnit, JaCoCo"]
    KT["KTester author tool<br/>own Compose service"]
  end
  subgraph Fork["Target project fork"]
    Repo["Git history<br/>anchor t to range end"]
    Exp["experiments/NAME/<br/>state, population, generated,<br/>dev, results"]
  end
  API["Model API"]
  YAML --> CLI
  CLI -- "Ouédraogo, TestPilot prompts" --> API
  CLI -- "build, test, coverage" --> Runner
  CLI -- "KTester generation" --> KT
  KT --> API
  Runner -- "mounted fork" --> Repo
  CLI -- "evidence and reports" --> Exp
  %% Invisible spacer: keeps GitHub's pan and zoom buttons off the last node.
  Repo ~~~ pad["pan and zoom"]
  Exp ~~~ pad
  API ~~~ pad
  style pad fill:transparent,stroke:transparent,color:transparent
```

The CLI and the native model client run on the host. All Java builds, test launches, and JaCoCo runs execute inside Docker. Java/Maven projects with JUnit 4 or JUnit 5 are supported. JavaScript packages (npm, pnpm, yarn) run on the host with Node.js; see [JavaScript projects](docs/javascript.md).

## Install

Requires Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), and Docker. Replace `/path/to/test-survival` with your checkout.

```sh
uv python install 3.12
uv tool install --editable /path/to/test-survival
uv tool update-shell
```

Open a new shell. The `survival` command then works from any directory. For a development install with pytest, see [setup](docs/setup.md#install).

## Setup

Do these once per machine.

1. Build a runner image for each JDK version your target projects need:

   ```sh
   cd /path/to/test-survival
   docker build --build-arg JDK_VERSION=25 -t survival-java:25 docker/java
   ```

2. Store your API key in an env file outside the repositories. Never commit this file.

   ```dotenv
   OPENROUTER_API_KEY=replace-with-your-key
   ```

3. For KTester only: check out the KTester author tool and write a Compose override for each target project. See [KTester setup](docs/setup.md#ktester).

[Setup details](docs/setup.md) cover the Maven cache volume, dependency resolution, and credential precedence.

## Quick start

Put each experiment in `experiments/<name>/` inside the target project's fork. Every command takes that folder's path and does not depend on the current directory.

```text
target-fork/
  experiments/
    first-run/
      experiment.yaml   # the configuration you edit
      state/            # stage state and log
      population/       # selected classes and focal methods
      generated/        # generated tests, per group and round
      dev/              # developer tests frozen at the anchor
      results/          # records, tables, and reports
      work/             # checkouts and scratch files
```

```sh
EXP=/absolute/path/to/target-fork/experiments/first-run

survival init "$EXP" --language java --build maven   # 1. write a commented experiment.yaml
                                                     # 2. edit experiment.yaml (table below)
survival run  "$EXP" --until scope                   # 3. prepare and select classes, no model calls yet
survival show "$EXP" scope                           # 4. review the selected classes
survival run  "$EXP" --background                    # 5. run the remaining stages
```

Set at least these keys in `experiment.yaml`:

| Key | Value |
| --- | --- |
| `project.repo`, `project.module` | The fork's absolute path, and the Maven module directory or `.` for the root |
| `anchor`, `range.end` | The starting tag or commit, and a fixed endpoint for a reproducible range |
| `model`, `generators` | The model with its `env_file`, and the generator groups (KTester, Ouédraogo, TestPilot) |
| `runner.docker.image` | The runner image you built, such as `survival-java:25` |

The template's default generator group is KTester, with a placeholder `tool_path`. Before the first run, either configure its tool path, the repository and commit that checkout must be ([Author-tool source](docs/experiment-configuration.md#author-tool-source)), and Compose override ([KTester setup](docs/setup.md#ktester)) or replace it with a supported native generator such as [TestPilot](docs/experiment-configuration.md#testpilot-generator). Otherwise `prepare` stops, because it reads the KTester checkout.

[Configuring an experiment](docs/experiment-configuration.md) explains every optional setting.

## Stages

```mermaid
flowchart TB
  subgraph A["At the anchor commit t"]
    direction LR
    prepare["prepare<br/>build t, freeze<br/>developer tests,<br/>list commits"] --> scope["scope<br/>select target<br/>classes"] --> generate["generate<br/>LLM tests (model calls),<br/>count tests,<br/>freeze denominators"]
  end
  subgraph B["From t across the commit range, then the report"]
    direction LR
    survive["survive<br/>judge every test<br/>at t and every commit"] --> cover["cover<br/>changed-line<br/>coverage"] --> report["report<br/>tables, figure,<br/>consistency checks"]
  end
  A --> B
  style generate fill:#fff8c5,stroke:#9a6700,color:#1f2328
```

| Stage | What it does |
| --- | --- |
| prepare | Resolves the anchor and the commit range, builds the anchor, freezes the developer tests at `t`, runs them, and records each method's result. |
| scope | Surveys the production classes, selects the target classes and focal methods, and fixes each developer group's denominator: every developer method the build ran at `t`, passing or not. |
| generate | Runs each generator group in rounds (model calls happen in this stage). It then counts each group's tests by parsing the generated files, without compiling or running them, removes duplicate bodies, and freezes each group's denominator. A file the parser rejects is counted by its `@Test` annotations. |
| survive | Judges every frozen method, developer and generated alike, at `t` (row `#0`) and at every evaluated commit of the range. A method that does not compile, does not run, or fails at `t` is counted at `t` ([Tests at t](docs/result-formats.md)) and is not followed after it. By default each method runs at each commit. With [affected-test selection](docs/experiment-configuration.md#affected-test-selection), a passing method keeps its recorded outcome instead of running again when a commit changes nothing it depends on. |
| cover | Computes changed-line coverage for changed production commits and their predecessors. |
| report | Writes Markdown tables, an SVG figure, consistency checks, and a summary JSON file. |

A later `survival run` skips completed stages whose configuration is unchanged. See [stages, outputs, hash inputs](docs/design.md#stages-outputs-hash-inputs) for each stage's files.

## What is measured

Survival follows the methods of a group that pass at `t`. Every frozen method is run at `t`, where generation ends: `results/tests-at-t.md` reports how many pass and how many do not, per group. From `t` on a group is its methods passing at `t`. They are the fixed denominator of survival, and every one of them is judged at every evaluated commit: a group's survival at a commit is the number of them passing there. A method that does not pass at a commit is run again at the next evaluated commit and counts again once it passes, so the curve can rise as well as fall. A method that does not pass at `t` is counted at `t` only: it is in no survival count and no coverage, also when it passes at a later commit.

```mermaid
flowchart LR
  c0["anchor t<br/>passes"] --> c1["commit 1<br/>passes"] --> c2["commit 2<br/>fails<br/>(broken)"] --> c3["commit 3<br/>fails<br/>(run again)"] --> c4["commit 4<br/>passes<br/>(recovered)"]
  %% Invisible spacer: keeps GitHub's pan and zoom buttons off the last node.
  c4 ~~~ pad["pan and zoom"]
  classDef pass fill:#dafbe1,stroke:#1a7f37,color:#1f2328
  classDef fail fill:#ffebe9,stroke:#cf222e,color:#1f2328
  class c0,c1,c4 pass
  class c2,c3 fail
  style pad fill:transparent,stroke:transparent,color:transparent
```

The figure follows one frozen test method over five evaluated commits. It counts toward survival at `t`, commit 1 and commit 4 (green) and does not count at commits 2 and 3 (red). Not passing means that the method fails, does not compile, or is absent at that commit.

Coverage at a commit is the union over every group method executed there, passing or failing. It measures changed production commits and their predecessors.

A recorded outcome is not always a fresh execution. Build failures and skipped commits carry the counts forward. With affected-test selection, a method that is not run again at a commit keeps its earlier state and line hits, and both count at that commit.

See [survival and coverage rules](docs/experiment-configuration.md#survival-and-coverage-rules) for the result columns and the earlier cumulative rule.

## Watching, stopping, and resuming

```sh
survival status "$EXP" --watch       # progress panel, refreshes every five seconds
survival stop   "$EXP"               # stop the recorded run
survival run    "$EXP" --background  # resume with the same command
```

Only one process may run an experiment at a time. Resuming keeps completed stages and reuses valid saved records. See [running, watching, stopping and resuming](docs/running.md).

## Commands

| Command | Purpose | Details |
| --- | --- | --- |
| `survival init` | Create a commented `experiment.yaml` | [Configuring an experiment](docs/experiment-configuration.md) |
| `survival run` | Run or resume stages (`--until`, `--stage`, `--force`, `--background`) | [Running](docs/running.md) |
| `survival show` | Print one stage's saved summary | [Running](docs/running.md#watching-a-background-run) |
| `survival status` | Show progress once, or continuously with `--watch` | [Running](docs/running.md#watching-a-background-run) |
| `survival stop` | Stop the recorded run | [Running](docs/running.md#stopping-and-resuming) |
| `survival rehash` | Update stage hashes of experiments created before the hash-policy change | [Running](docs/running.md#changing-configuration-after-a-run) |
| `survival import` | Reuse generated tests, developer baselines, or developer results from another experiment | [Importing and replaying](docs/import-and-replay.md) |
| `survival policy plan\|run\|status` | Checkpoint and regeneration experiments over a completed baseline | [Regeneration policies](docs/regeneration-policies.md) |
| `survival archive` | Write a verified ZIP of a finished experiment, optionally pruning local files | [Archiving and storage](docs/archive-and-storage.md) |
| `survival dashboard build` | Build one offline HTML page for several experiments | [Dashboard](docs/dashboard.md) |

## Documentation

| Document | Contents |
| --- | --- |
| [Installation and setup](docs/setup.md) | Development install, runner image, Maven cache, credentials, KTester Compose override |
| [Configuring an experiment](docs/experiment-configuration.md) | First experiment walk-through, scope and developer settings, exclusions, batch execution, affected-test selection, survival and coverage rules |
| [Running](docs/running.md) | Progress panel and logs, stopping, resuming, configuration changes, `rehash` |
| [Importing and replaying](docs/import-and-replay.md) | Replaying archived generation, reusing developer baselines and results |
| [Regeneration policies](docs/regeneration-policies.md) | Configuration, source snapshots, shared runs, per-test coverage |
| [Archiving and storage](docs/archive-and-storage.md) | `survival archive`, checkout lifetime, `--keep-work`, compressed results |
| [Dashboard](docs/dashboard.md) | `experiments.yaml` and layouts |
| [Design](docs/design.md) | Configuration reference, stage behavior, generator design |
| [Result formats](docs/result-formats.md) | Saved evidence schemas and report formats |
| [User tool settings](docs/tool-settings.md) | `config.toml`: display time zone, archive destination, JVM heap |
| [Compiler JVM reuse](docs/compiler-jvm.md) | Opt-in `runner.javac_mode: reused-jvm` |
| [JavaScript projects](docs/javascript.md) | Node.js setup, `javascript` settings, test units, coverage, the three generators, limits |
