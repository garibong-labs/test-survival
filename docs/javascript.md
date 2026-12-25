# JavaScript projects

test-survival runs the same experiment on a JavaScript package as on a Java/Maven module: freeze the developer tests and the generated tests at the anchor `t`, run them at every evaluated commit, and measure survival and changed-line coverage. This page lists what differs from the Java path. Everything not mentioned here (range rules, result files, survival and coverage rules, reports, the dashboard) is the same.

## Requirements

- Node.js 18 or newer and npm on the host, plus pnpm or yarn when the target project's lockfile needs them. JavaScript stages run on the host, not in Docker.
- The optional Python extra for KTester: `uv tool install '/path/to/test-survival[javascript]'` (tree-sitter and its JavaScript grammar).
- For TestPilot: a checkout of the `tool/testpilot2-runtime` branch of [Hamjoon/testpilot2](https://github.com/Hamjoon/testpilot2), the fork of the author tool [testpilot2](https://github.com/neu-se/testpilot2). Every change to the author tool is a commit on that branch (a null completion becomes an empty one; the single-test template asks for the `require` lines first and exactly one `it` block; a documentation example without a comment or blank line no longer stops the run; one request is sent for each completion of a prompt; quotes in an access path are escaped in the test title; a reply with an empty list of choices is a request that got no answer). The experiment copies and builds the checkout unchanged under `work/js/testpilot/` and records its commit and origin in `generation.json`. A checkout without the null-completion change is refused, and so is one without the request for each completion when `params.completions` is more than 1. Set `tool_repo`, `tool_commit` and optionally `tool_branch` to the repository, commit and branch of that checkout; `prepare` and `generate` stop when it differs ([Author-tool source](experiment-configuration.md#author-tool-source)).

The measurement runtime (Mocha 10, acorn, source-map-js) is installed once per experiment into `work/js/runtime/` with `npm ci`.

## Starting an experiment

```sh
survival init /absolute/path/to/target-fork/experiments/first-run --language javascript
```

This writes the JavaScript template. The settings that only JavaScript uses are in the `javascript` section:

| Key | Default | Meaning |
|---|---|---|
| `sources` | `[src]` | Production source folders, relative to `project.module` |
| `extensions` | `[.js, .mjs, .cjs]` | Production file extensions |
| `test_dir` | `test` | Developer test folder |
| `test_pattern` | `**/*.test.js` | Developer test files inside `test_dir` |
| `dev_runner` | `tap` | `tap` (node-tap 16 API) or `mocha` |
| `dev_mocha_ui` | `bdd` | The Mocha interface the developer tests are written for, as the project's own `--ui` option names it: `bdd` (`describe`, `it`), `tdd` (`suite`, `test`) or `exports` (tests are the functions a file exports). Read only with `dev_runner: mocha`; generated tests are always `bdd` |
| `import_rewrite` | `{}` | Module specifier replacements applied to the frozen developer tests |
| `build_script` | `build` | `package.json` script run after install. Skipped when the script is absent; `null` disables it |
| `install.ignore_scripts` | `true` | Install without lifecycle scripts |

`project.build` is `npm`, `pnpm`, `yarn`, or `auto`. With `auto`, each commit uses the package manager its lockfile belongs to, so a project that switches from yarn to pnpm inside the range still builds. Installs use the lockfile (`npm ci`, `--frozen-lockfile`).

`survival.execution` must be `batch`.

## How a commit is built and tested

1. The commit is written to `work/js/checkouts/<index>` with `git archive`.
2. Dependencies are installed into a store keyed by the lockfile hash (`work/js/node-modules/`) and linked into the checkout, so commits with the same lockfile share one install. An install with links that leave `node_modules` (a `file:`, workspace or sibling package) would break when moved, so it stays in that checkout and is not shared.
3. The build script runs when present. The result goes to `results/builds/<index>.json`, as for Java.
4. Tests load the package by its name. Each test folder gets a `node_modules` with the package name pointing at the checkout, so a test always exercises the commit under evaluation.

Developer tests are frozen at `t`: the files under `test_dir` are copied to `dev/js-tests-t/`, `import_rewrite` is applied (for example `{"../dist/simple-statistics.js": "simple-statistics"}`), and the copy replaces `test_dir` in every checkout. Generated tests are placed under `.survival-generated/<group>/` and run with Mocha.

## Test units and states

A unit is one leaf test: a Mocha test (an `it`; with `dev_mocha_ui: tdd` a `test`, with `exports` an exported function), or a node-tap subtest with no subtests of its own. Its id is `<file>::<parent title> > <title>`; repeated titles get `#2`, `#3`. The states are the Java ones: `pass`, `fail`, `error`, `timeout`, and `compile-fail` when the test file cannot be loaded (syntax error, missing module). Developer Mocha files run in one Node process per commit, as the project's own command runs them; if that process crashes, times out, or a test calls `process.exit`, the files are run one at a time and the file that ends its run is reported as a crash. Its passing tests are not reported, because teardown that did not run could still fail them. The same happens when Mocha itself gives up the run: a test that throws after it has passed (from a callback it left behind) is failed by Mocha, which then runs none of the suites after it, also those of other files. Run alone, that file keeps the verdicts of the tests that ran, its remaining tests are `error`, and the other files are unaffected.

Generated files run one at a time from the start, each in a Node process of its own. They are generated one at a time and are not written to share a process: a file that replaces a module the others load (an entry of `require.cache`, or a function of the package that it never puts back) fails the tests of the files after it, and a group's files would run alone at one commit (after a crash) and together at the next. An experiment whose survive completed while the generated files of a group shared a process measures its generated groups again on the next run (survive, cover and report run again); the developer measurements and the responses of the generator groups are kept.

node-tap files run one at a time from the start, each in a Node process of its own, as the node-tap command runs them. A node-tap file is one root test: in a shared process, a plan on that root test (`t.plan(2)` at the top of a file) or an early end of it finishes the root test for every file loaded after it, and their tests are dropped without an error. A scope stage completed by a version that loaded node-tap files into one process may have frozen only part of the developer tests, so for a node-tap experiment this rule is part of the identity of scope and of the stages after it: the next run of such an experiment repeats them from scope, a single `--stage` after scope stops and asks for scope first, and the generated tests are kept.

Whenever generate runs again for a group that had stopped because its tests matched the number of developer tests (`rounds.until_dev_matched`), that stop is decided again against the current number, which a repeated scope can change. The rounds already generated stay; when their tests no longer match, generation continues with the next round. A run for one group (`--stage generate --group`) generates for that group only: while another group's stop no longer holds, the populations are not fixed and generate stays unfinished, so the next run continues that group.

A test that never returns (an endless loop, for example `factorial(Infinity)`) cannot be timed out inside the Node process, and would hold the group's run until the limit of the whole run. The harness therefore writes a record whenever a file starts to load and a test or hook starts, and a run that writes nothing for `runner.timeouts.test_class` plus 30 seconds is stopped and handled as a run that timed out: the files are run one at a time, and the tests of a file that does not finish alone are `timeout`.

Mocha files are loaded the way the Mocha command line loads them: CommonJS with `require`, ES modules (including top-level `await`) with `import`. A failing Mocha hook fails the tests it belongs to: a `beforeEach` or `afterEach` hook fails the test it ran for, a `before` hook fails every test of its suite that did not run, and an `after` hook fails every test of its suite. Tests that Mocha skips after a failing hook are not reported and count as not executed.

Developer tests written for another Mocha interface than `describe` and `it` need `dev_mocha_ui`: without it a `tdd` file fails to load (`suite is not defined`) and an `exports` file loads but gives no test. Under `exports` a unit's titles are the keys of the exported objects down to the test function. Counting by parsing (below) reads `it`, `test` and `specify` calls only, so an `exports` file that no run at `t` reported a test from gives no units that a later run can match.

The frozen populations are not filtered by outcome. Every developer unit the suite runs at `t` (in any of the `dev.stable_runs` runs, default 1) enters, passing or not; developer units are named from those runs because a node-tap test's subtests exist only once it runs. A developer file from which no run reported a unit (it failed to load, crashed or timed out first) is counted by parsing instead, as generated files are, so its units stay in the denominator and are broken at `#0`; `results/dev-at-t.json` lists such files under `counted_by_parse`. Generated units are counted at the end of `generate` by parsing, without loading any file: each `it`, `test` or `specify` call with the titles of its enclosing `describe`, `context` or `suite` calls gives a unit and its id. A test that never runs is not counted, as no run reports it: a `.skip` test, a test in a `.skip`, `xdescribe` or `xcontext` suite, a test without a function (pending) and `xit`. With the node-tap runner, parsing counts each `test(...)` or `<t>.test(...)` call with a function that creates no subtest, under the titles of the test calls around it. A literal title is decoded as JavaScript reads it (`'doesn\'t'` is `doesn't`, a `\uD83D\uDE00` pair is one character) without evaluating code; an escape JavaScript cannot read (an unpaired surrogate, a code point past `\u{10FFFF}`) keeps its source text. A title computed at run time keeps its source text. When it is a template string with a substitution (`` it(`adds ${n}`, ...) `` in a loop), the unit also gets `titles` and `patterns`, one regular expression per template title, in which each substitution matches any text, line breaks included; a title is matched only against the title at the same depth, so a substitution never reaches across a suite boundary. The harness reports, with every test, the line and column of the test file where it was declared (the first stack frame in that file when the test is registered, found by the file's full path), and survive binds a reported test to the counted test declared at that position when its title path fits; the counted positions are taken again from the source that runs, so a file edited after counting keeps its tests: equal for a literal title, matching for a template title. So a loop's tests (`adds 1`, `adds 2`, ...) go to the loop's declaration, and a literal test with the same title as one of them keeps its own verdict whichever the run reported first, also when both are on one line. A unit bound to several tests stays one unit; it passes when all of them pass, otherwise it takes the first other state, and its lines are theirs together (`instances` counts them). A test declared through a helper in another file has no position in its own file and is matched by id, then by the patterns, as are developer units, which are named from the runs. Comments between arguments are ignored. Any other computed title (a variable, a function call) is not found under its id and counts as broken from `#0`. A file without a test call is listed as uncountable in `population/funnel.md`. Every unit that does not load or pass at `t` is broken at `#0`.

Because developer units are named from the run and generated units by parsing, a loop that runs one test body several times gives a developer group one unit per iteration and a generated group one unit with a pattern. `results/runtime-titles.md` and `.json`, written at the end of survive without running anything again, show the size of that difference: for each developer group, the units its files (as scope selects them, also files that gave no unit) gave by run at `t`, the units the same files give by parsing, and the files where the two differ; for every group, its units with a pattern and the tests they matched at `#0`.

A saved survival measurement is reused on a resumed run only when the commit, the package folder and build setting, the frozen test ids, the test file contents (for developer tests the whole frozen folder, helpers included), the runner, the harness and the JavaScript settings are all unchanged. An experiment whose stages completed while a run Mocha gave up still counted as complete does not keep them: with Mocha developer tests scope and every stage after it run again on the next run, otherwise survive, cover and report do. The responses the generator groups have are kept; no model call is made for them.

## Coverage

Coverage is V8 precise coverage taken per test inside the test process, so each unit gets its own executed lines, as with JaCoCo in batch mode.

- Executable lines are statement start lines found with acorn. `coverage.universe: scope` counts the scope modules; `production` counts every production file.
- When tests load source files directly, V8 ranges map straight to those lines. When they load a bundle (for example `dist/` built by rollup), the bundle's source map maps the ranges back to `src/`. A build without source maps gives no coverage.

## Scope

A scope "class" is a production module (file). Its focal methods are its top-level and exported functions. `scope-targeted` developer groups keep test files whose stem matches a scope module's stem (`mean.test.js` for `src/mean.js`).

## Generators

Every generator is told the package name and the scope modules' source at `t`. This context is rebuilt when the anchor, the package folder, the source folders or the scope change, and a generator stops with an error instead of reusing model calls or generated files made from another context (rerun `generate` with `--force`).

All three generators run. The prompts and model settings come from the same `generators` entries as for Java.

| Generator | `impl` | What runs |
|---|---|---|
| Ouédraogo | `native` | The five prompt styles (ZSL, FSL, CoT, ToT, GToT), translated from JUnit 4 to Mocha with Node's `assert`. One file per module and prompt. After the module's source the prompt says how a test reaches it (see below). |
| KTester | `native` | A JavaScript rebuild of the five KTester steps: framework initialization, condition, input-output and exception test-case design, code generation, merge into one file with tree-sitter, then the repair loop (`fix_tries`) that removes failing or hanging tests. The author tool is Java-only. One file per function that a test can reach by a name (see below). |
| TestPilot | `author-tool` | testpilot2 itself. It explores the package, its API list is filtered to the functions that scope files define (see below), and it generates Mocha tests through the configured model endpoint. `params.completions` is the number of requests it sends for each prompt, 1 to 100 (a larger number is a configuration error): the author tool takes the option but sends one request for a prompt whatever it says, and the runtime branch sends that many and keeps the distinct answers. A request that the tool reports as having got no answer is a call with status `failed` in `generation.json`; when no request of a round got an answer, `generate` stops and saves no round, so the next run asks again. Optional `params.template` (`singletest` or `suite`) and `params.time_limit` (seconds, 18000 when not written) are passed to it. The tool takes its functions one after another and stops taking new ones at the time limit: the functions it left out are logged and counted as `out_of_time` in `generation.json`. Optional `params.workers` (one when not written) runs that many testpilot2 processes side by side: the functions are dealt out to them in turn, in the order explored, and each process has its own copy of the package, its own output folder (`testpilot-output/part-01`, ...) and the whole time limit. What is asked for a function does not depend on the process that takes it; the source files of several processes carry the process in their name (`part-01-test_0.js`). A process that fails stops the others and no round is saved. |

The paper's prompt gives the model the source of the class under test, and a Java test placed in the class's package reaches that class without being told how. A JavaScript test has to import something, so the Ouédraogo prompt ends with these lines after the module's source:

- When `require('<package>/<module file>')` from a test loads that very file at `t`, the prompt names the file, gives that `require` line and lists the functions the loaded module exposes, with the names under which it exposes them. The test then reaches the module itself, as the project's own tests usually do.
- When a test cannot load the file that way (the package's `exports` map leaves it out, Node cannot load the source as it is, or the module does not load within `runner.timeouts.compile`), the prompt gives the package import and lists the functions the package exposes.
- In both cases it lists the functions that are not exposed, which a test can reach only through the exposed ones, and tells the model to import nothing but Node's built-in modules and the package.

KTester writes one test file per function, so it needs a name that leads a test to that very function. Its targets and prompts follow the same rule:

- A function is a target when its module file, loaded as above, exposes it. The module can also expose another file's function under the same name, so the exposed function counts only when the module file defines it. The framework, code and repair prompts give the `require` line of the module file and the expression that calls the function through it.
- Any other function is a target when the package exposes it and the scope file defines the exposed function. The prompts give the package import and the call through the package, also when the package itself is the function or the key is not an identifier (`pkg["times-two"]`).
- The defining file of an exposed function is the file V8 compiled it from or, for built code, the source that the bundle's source map names for the function's position. These are the two cases in which coverage is counted in a production file. A function of the same name or the same text in another file does not count, and a bundle without a source map gives no target.
- A function that no name leads to is not a target. The prompts tell the model to import nothing but Node's built-in modules and the package.
- A saved generation is reused only when it was made for the same way of reaching the function. All saved generations are checked before the first model call, and so is the first model call of every target that was started and not finished; `generate` stops and asks for `--force` when one does not match.

Two scope files whose paths differ only by a dot and a slash (`src/a.b.js`, `src/a/b.js`) get folder names of their own under `generated/` (the dotted path and a digest of the file path); every other file keeps its dotted path.

Which modules a test can load is checked by loading each one in its own Node process, run in the checkout as tests are and resolved from a test's folder. The same file records which scope file defines each function the package exposes. It is saved in `population/js-module-access.json` and checked again when the focal context, the `javascript` settings (install and build among them), `project.build` or `runner.timeouts.compile` change.

TestPilot is not told how a test reaches a function: testpilot2 loads the package itself, explores every property it can reach from the loaded value and writes tests that call the functions it found by their path (`pkg.f`, `pkg.Class.prototype.method`, `pkg.rules['a-b'].create`). Its targets follow the rule of the defining file:

- An explored function is a target when a scope file defines it, as above: the file V8 compiled it from or the source a bundle's source map names. A class, a method, a static method and a function held by a nested object or an array are targets like a function the package exports by name.
- An explored function that no scope file defines is not a target: a function of a file outside the scope, of a dependency or of Node itself (a method a class inherits from `EventEmitter`).
- This is checked in one Node process that loads the package in the checkout twice, by its name from a test's folder and by its folder, and follows each explored path in both. `generate` stops when the package does not load from a test's folder within `runner.timeouts.compile`.
- The path has to lead testpilot2 and a test to one and the same function, the listed one, which is known by its source text. testpilot2 loads the package by its folder, to explore it and to run each candidate test, and a measured test loads it by its name, so an `exports` map can lead the two to different files. A path is a target when it leads to a function of the listed text on both sides and that is one function object. A path whose function has another text for a test is not a target, and neither is one that leads to several functions of the same text, in different files or made more than once by one function, since the same text can use other values there. testpilot2 also leaves a `default` property out of a path that has no dot yet, so `pkg.f` can stand for `pkg.f` and `pkg.default.f`: both are followed.
- `generated/<group>/round<N>/` keeps the full list (`api-explored.json`), the targets (`api.json`) and the scope file of each target (`api-scope.json`). A generation saved under an earlier rule (targets chosen by the names of top-level functions, or by the same definition where it is not one function object) is not kept beside new ones and gets no further round: before `generate` makes or fixes anything in an experiment whose generate stage is not complete, or generates a group again, it checks the saved rounds of every TestPilot group it keeps, and stops when one was made under another rule. The error asks for `--group <name> --force` when one group has such rounds. When several have, it asks for `--force` without `--group`, which generates every group of the experiment again, because `--group` takes one group and the run for it would stop at the next. An experiment whose generate stage is complete keeps its rounds.

## Not available for JavaScript

These fail validation with the key that names them: regeneration policies, affected-test selection, `skip_untouched: module`, `population.matching` and `population.exclude`, developer discovery by build or exclusions, derived or coverage-scoped developer groups, and the prompt, context and postprocess options of the native generators. The PNG figure in the report is skipped; the SVG and the tables are written.
