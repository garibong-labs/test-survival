# Running, watching, stopping and resuming

How to follow a run, stop it, resume it, and rerun stages after a configuration change.

## Watching a background run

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
survival show /absolute/path/to/target-fork/experiments/first-run generate
```

Status and stage log lines show elapsed time, completed/total items, and an estimated finish time. Prepare counts builds including the anchor; generate counts model calls; survive counts commits; cover counts indices.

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
[tool settings](tool-settings.md) for the TOML example, precedence, background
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

## Stopping and resuming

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
| generate | Finished rounds and recorded model calls remain. Completed, current groups are skipped; other groups revisit their rounds using saved evidence. Counting the tests and freezing the denominators run again; unchanged files are not parsed again. |
| survive | Per-commit, per-group records remain, including the anchor (`#0`) records. Valid records are reused and survival summaries are rebuilt. |
| cover | Per-commit coverage records remain, including anchor records when requested. Valid records are reused and coverage summaries are rebuilt. |
| report | Written report files remain. Report generation reruns. |

A native call with `request.json` and no `run.json` has an unknown outcome. Resume normally to keep that safeguard, or use `survival run <exp> --resend-interrupted` (also available on `survival policy run`) to send it again. **A re-sent call may duplicate a request the provider already answered and charged.**

Before sending, the CLI moves the interrupted attempt to `<exp>/interrupted-ledgers/<UTC timestamp>/<original experiment-relative path>`. An interrupted second attempt moves only its `attempt-2/` directory. The JSON array in `interrupted-ledgers/index.json` records both relative paths, the SHA-256 of the original `request.json` bytes and the UTC time. Completed calls are reused. The flag applies to that invocation and preserves stage hashes.

Stage exceptions are saved in `state/<stage>-error.txt`. The failure log line names the file, including when no other evidence exists yet.

## Changing configuration after a run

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
| `population` | generate (counting only: no group generates again) |
| `survival`, including `survival.execution` | survive |
| `coverage` | cover |
| Other report inputs | report |

For example, after a change to a `population` setting, the next run skips prepare and scope (green) and runs generate through report again (orange). Generate makes no model calls then: every group is already generated, and only the counting and the frozen denominators are redone.

```mermaid
flowchart LR
  change(["population setting changed"]) -.-> generate
  prepare --> scope --> generate --> survive --> cover --> report
  %% Invisible spacer: keeps GitHub's pan and zoom buttons off the last node.
  report ~~~ pad["pan and zoom"]
  classDef kept fill:#dafbe1,stroke:#1a7f37,color:#1f2328
  classDef stale fill:#fff1e5,stroke:#bc4c00,color:#1f2328
  class prepare,scope kept
  class generate,survive,cover,report stale
  style pad fill:transparent,stroke:transparent,color:transparent
```

When a developer group uses `coverage-scoped`, changes to `survival.environment_errors` also invalidate scope. Historical per-method evidence used those retry settings; new scope measurements use bounded per-test coverage batches without flaky rescue.

Use a normal run to process stale stages and their successors. Use `--until` to stop after a selected stage:

```sh
survival run /absolute/path/to/target-fork/experiments/first-run --until scope
```

A run through `prepare`, `scope`, or `generate` resolves the entire configured range, builds the anchor, and runs or imports the developer baseline. Prepare progress counts the anchor build and shows the range builds as deferred. Resume with `survival run <exp-dir>` to build the saved range before `survive` and reuse the completed anchor stages. A fresh run through `survive` or later builds the range during prepare.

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
