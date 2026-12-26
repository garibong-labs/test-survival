'use strict';
// Run JavaScript test files in one process and record, for each test (a Mocha
// test, or a tap test without subtests), its verdict and the production lines
// it executed. Usage: node harness.js <spec.json>
//
// spec: {root, production, runner: "mocha"|"tap", base, files, out, timeout_ms,
//        coverage, mocha, ui}
// ui is the Mocha interface the files are written for: "bdd" (the default),
// "tdd" or "exports". The adapter gives a tap run one file at a time.
// The output file receives one JSON object per line: {"event": "load-error"},
// {"event": "unit"} for every finished test, {"event": "outside"} with the
// production lines that ran outside every test, and {"event": "done"} at the end.
// After a premature exit a test that had passed gets {"event": "ended"} in place
// of its verdict: it ran to its end, and that is all that is said about it.
// {"event": "start", "file": ...} is written at once whenever a file starts to
// load and a test or hook starts to run. Verdicts are written only when the run
// ends, so these records are how the adapter sees that the run still moves, and
// which file it was in when it stopped moving (a test in an endless loop).
const fs = require('fs');
const path = require('path');
const { LineCoverage, NoCoverage } = require('./coverage');

const spec = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = fs.openSync(spec.out, 'a');
const coverage = spec.coverage ? new LineCoverage(spec.root, spec.production) : new NoCoverage();
const seen = new Map();
let finished = false;

function emit(record) {
  fs.writeSync(out, JSON.stringify(record) + '\n');
}

function relative(file) {
  return path.relative(spec.base, file).split(path.sep).join('/');
}

// file: the test file the run is entering, relative to the base, or null when
// it is not known (a hook of the root suite).
function start(file) {
  emit({ event: 'start', file: file || null });
}

function message(error) {
  if (!error) return '';
  const text = error && (error.stack || error.message) ? String(error.stack || error.message) : String(error);
  return text.split('\n').slice(0, 12).join('\n').slice(0, 4000);
}

function unitId(file, titles) {
  const base = file + '::' + titles.join(' > ');
  const n = (seen.get(base) || 0) + 1;
  seen.set(base, n);
  return n === 1 ? base : base + ' #' + n;
}

// Finished tests are written when the run ends. After a premature exit a pass
// may still be undone by teardown that never ran (afterEach, after, t.teardown),
// so only failures are written then; the file's other tests count as crashed.
const buffered = [];

// ran: the test ran to its end. A test that a failing hook kept from running, or
// whose "before each" hook failed, is reported as failed and did not run.
function record(file, titles, state, failure, at) {
  buffered.push({ file, titles, at, state, message: state === 'pass' ? '' : failure || '', lines: coverage.take(), ran: true });
}

// Where a test was declared in its test file: the line and column (1-based,
// UTF-16 code units, as V8 reports them) of the first stack frame in that file
// when the test is registered. Survive binds a reported test to the counted
// declaration at that position, so a loop's tests and a literal test with the
// same title are told apart. The file is found by its known absolute path or
// file URL, so a path with spaces or parentheses is read whole. null when no
// frame is in the file.
function declaration(file) {
  const absolute = path.resolve(spec.base, file);
  const names = [absolute, require('url').pathToFileURL(absolute).href];
  const frames = String(new Error().stack || '').split('\n').slice(1);
  for (const frame of frames) {
    for (const name of names) {
      const at = frame.lastIndexOf(name + ':');
      if (at < 0) continue;
      const match = /^(\d+):(\d+)/.exec(frame.slice(at + name.length + 1));
      if (match) return { line: Number(match[1]), column: Number(match[2]) };
    }
  }
  return null;
}

function flush() {
  for (const unit of buffered.splice(0)) {
    const named = { id: unitId(unit.file, unit.titles), file: unit.file, title: unit.titles.join(' > '), titles: unit.titles,
                    line: unit.at ? unit.at.line : null, column: unit.at ? unit.at.column : null };
    // The pass is not confirmed, so no verdict and no lines are written for it.
    // That the test ran to its end is known whatever its verdict would have been:
    // the lines that ran outside every test count for the tests that ran.
    if (premature && unit.state === 'pass') emit({ event: 'ended', ...named });
    else emit({ event: 'unit', ...named, state: unit.state, message: unit.message, lines: unit.lines, ran: unit.ran === true });
  }
  writeOutside();
}

// The production lines of the run that no test owns: what ran while the test
// files loaded (the top of a test file loads the package, so the top-level
// statements of its modules run there, once for the whole process), in "before
// all" and "after all" hooks, in "after each" hooks, and between the subtests of
// a tap test. A test's lines hold what ran from its start to its end ("before
// each" hooks included), so without this record a line that only ever runs
// outside a test would count for a group only when one of its tests happens to
// load a module again inside its body. Written once, when the run ends.
//
// What a test ran is never outside a test, also when the test did not reach its
// end: `running` is the Mocha test that started and has not ended, and what ran
// since it started is dropped when its attempt is given up (a retry, a failing
// "before each" hook, a skip while it runs) or the run ends first. After a
// premature exit what ran since the last test started or ended is left out as
// well: it may be the rest of a test that was cut short.
let outsideWritten = false;
let running = null;
function writeOutside() {
  if (outsideWritten || !spec.coverage) return;
  outsideWritten = true;
  if (!premature && !running) coverage.aside();
  emit({ event: 'outside', lines: coverage.outside() });
}

// The test that started did not reach its end: drop what ran since it started.
function giveUp() {
  if (!running) return;
  coverage.reset();
  running = null;
}

// A test that calls process.exit ends the run early. Such a run is not
// complete: "done" is written only when the runner finishes by itself, so the
// adapter runs the files one at a time and reports the crash.
const realExit = process.exit;
let premature = false;
function guardExit() {
  process.exit = function (code) {
    premature = true;
    return realExit.call(process, code);
  };
}

function done() {
  if (finished) return;
  finished = true;
  emit({ event: 'done' });
  fs.closeSync(out);
}

// Mocha verdicts are kept until the run ends: "test end" comes before the
// afterEach hooks, and a failing hook changes the verdict of tests that already
// ended. Hook failures are attributed as follows:
// - beforeEach / afterEach: the test the hook ran for fails;
// - before all: every test of the suite that did not run fails, with no lines;
// - after all: every test of the suite fails.
// A suite's remaining tests that Mocha skips after a failing hook are not reported
// and count as not executed.
const HOOK = /^"(before|after) (each|all)" hook/;

async function runMocha() {
  const Mocha = require(spec.mocha);
  const { requireOrImport } = require(path.join(path.dirname(require.resolve(spec.mocha)), 'lib/nodejs/esm-utils'));
  const mocha = new Mocha({ ui: spec.ui || 'bdd', timeout: spec.timeout_ms, reporter: Mocha.reporters.Base, color: false });
  const suite = mocha.suite;
  // Everything a file can register on the root suite: suites, tests, root
  // hooks, exclusive (.only) selections and root settings. A file that fails to
  // load is rolled back to the state before it, so none of its registrations
  // reach the other files of the run.
  const LISTS = ['suites', 'tests', '_beforeEach', '_beforeAll', '_afterEach', '_afterAll', '_onlyTests', '_onlySuites'];
  const VALUES = ['_retries', '_timeout', '_slow', '_bail', 'pending'];
  const snapshot = () => ({
    lists: LISTS.map((key) => suite[key].slice()),
    values: VALUES.map((key) => suite[key]),
  });
  const restore = (saved) => {
    LISTS.forEach((key, i) => { suite[key] = saved.lists[i]; });
    VALUES.forEach((key, i) => { suite[key] = saved.values[i]; });
  };
  // Remember where each test is declared (see declaration).
  let registering = null;
  const addTest = Mocha.Suite.prototype.addTest;
  Mocha.Suite.prototype.addTest = function (test) {
    if (registering) test.__survivalAt = declaration(registering);
    return addTest.call(this, test);
  };
  guardExit();
  // Mocha's own asynchronous loading: CommonJS through require, ES modules
  // (including top-level await) through import.
  for (const file of spec.files) {
    const before = snapshot();
    suite.emit('pre-require', global, file, mocha);
    registering = relative(file);
    start(registering);
    try {
      suite.emit('require', await requireOrImport(file), file, mocha);
    } catch (error) {
      emit({ event: 'load-error', file: relative(file), message: message(error) });
      restore(before);
      // An error thrown inside a describe callback leaves that suite on the
      // interface's stack, so every later file would declare its tests inside
      // the discarded suite and they would never run. Bind a fresh interface,
      // after removing the old one's listener: bdd and tdd listen on
      // "pre-require", exports on "require". A listener left behind would
      // register every test of the later files a second time.
      suite.removeAllListeners('pre-require');
      suite.removeAllListeners('require');
      mocha.ui(mocha.options.ui);
    }
    registering = null;
    suite.emit('post-require', global, file, mocha);
  }
  const units = new Map();
  const fileOf = (test) => relative(test.file || (test.parent && test.parent.file) || 'unknown');
  const fail = (test, text) => {
    const unit = units.get(test);
    if (unit) {
      if (unit.state === 'pass') { unit.state = 'fail'; unit.message = text; }
    } else {
      units.set(test, { file: fileOf(test), titles: test.titlePath(), at: test.__survivalAt, state: 'fail', message: text, lines: [], ran: false });
    }
  };
  const settle = () => {
    for (const unit of units.values()) buffered.push(unit);
    units.clear();
    flush();
  };
  process.on('exit', settle);
  // Mocha gives up the whole run when a test throws after it has passed (a
  // callback it left behind): it fails that test and runs none of the suites
  // after it. Such a run is not complete either: "done" is not written, so the
  // adapter runs the files one at a time and only that file loses its tests.
  let givenUp = false;
  const runner = mocha.run(() => {
    settle();
    if (givenUp) {
      process.stderr.write(`\nMocha stopped the run: a test threw after it had passed: ${uncaught}\n`);
      realExit.call(process, 1);
    }
    done();
    realExit.call(process, 0);
  });
  const abort = runner.abort;
  runner.abort = function () { givenUp = true; return abort.apply(this, arguments); };
  // What ran since the last test ended ran outside a test (see writeOutside).
  runner.on('test', (test) => { start(fileOf(test)); giveUp(); coverage.aside(); running = test; });
  // A failed attempt of a test that is tried again ends without "test end": the
  // "after each" hooks that follow are outside a test, the attempt is not.
  runner.on('retry', giveUp);
  runner.on('hook', (hook) => {
    const owner = hook.file || (hook.ctx && hook.ctx.currentTest && hook.ctx.currentTest.file) || (hook.parent && hook.parent.file);
    start(owner ? relative(owner) : null);
  });
  runner.on('test end', (test) => {
    if (test.isPending()) {
      // A test skipped while it ran is not reported: what it executed is dropped.
      // A test declared as skipped never started, and nothing is taken for it.
      if (running === test) giveUp();
      return;
    }
    running = null;
    const lines = coverage.take();
    const unit = units.get(test);
    if (unit) { unit.lines = lines; unit.ran = true; return; }
    const state = test.state === 'passed' ? 'pass' : 'fail';
    units.set(test, { file: fileOf(test), titles: test.titlePath(), at: test.__survivalAt, lines, state, ran: true,
                      message: state === 'pass' ? '' : (test.err ? message(test.err) : '') });
  });
  runner.on('fail', (test, error) => {
    const text = message(error);
    if (test.type === 'test') { fail(test, text); return; }
    const kind = HOOK.exec(test.title || '');
    if (!kind) return;
    const label = `"${kind[1]} ${kind[2]}" hook failed: ${text}`;
    // The test a failing "before each" hook was for never gets "test end".
    if (kind[1] === 'before' && kind[2] === 'each') giveUp();
    if (kind[2] === 'each') {
      const current = test.ctx && test.ctx.currentTest;
      if (current) fail(current, label);
    } else if (test.parent) {
      test.parent.eachTest((member) => {
        if (kind[1] === 'after' || !units.has(member)) fail(member, label);
      });
    }
  });
}

function runTap() {
  process.env.TAP_BUFFER = '0';
  const tap = require(require.resolve('tap', { paths: [path.dirname(spec.files[0] || spec.base)] }));
  const Test = tap.Test;
  let current = null;
  let declaring = null;  // where the subtest being added is declared
  const hook = (original) => function (Class, extra, caller) {
    const parent = this;
    if (!parent.__survivalHooked) {
      parent.__survivalHooked = true;
      parent.__survival = parent.__survival || { children: false, titles: [], file: current };
      parent.on('subtestAdd', (child) => {
        const own = parent.__survival;
        own.children = true;
        child.__survival = { children: false, titles: [...own.titles, child.name], file: parent === tap ? current : own.file, failure: '',
                             at: declaring };
        child.parser.on('result', (result) => {
          if (!result.ok && !result.todo && !result.skip && !child.__survival.failure) {
            const diag = result.diag ? JSON.stringify(result.diag).slice(0, 2000) : '';
            child.__survival.failure = (result.name || 'failed assertion') + (diag ? ' ' + diag : '');
          }
        });
      });
      parent.on('subtestStart', (child) => { start(child && child.__survival ? child.__survival.file : null); coverage.aside(); });
      parent.on('subtestEnd', (child) => {
        const own = child.__survival;
        if (!own || own.children) return;
        record(own.file, own.titles, child.passing() ? 'pass' : 'fail', own.failure || 'test did not pass', own.at);
      });
    }
    const file = parent === tap ? current : (parent.__survival && parent.__survival.file) || current;
    const outer = declaring;
    declaring = file ? declaration(file) : null;
    try {
      return original.call(this, Class, extra, caller);
    } finally {
      declaring = outer;
    }
  };
  guardExit();
  Test.prototype.sub = hook(Test.prototype.sub);
  // The root test binds its methods to itself when it is created.
  if (Object.prototype.hasOwnProperty.call(tap, 'sub')) tap.sub = hook(tap.sub).bind(tap);
  // The hook above registers its listeners on each test, the root included,
  // when that test creates its first subtest.
  for (const file of spec.files) {
    current = relative(file);
    start(current);
    try {
      require(file);
    } catch (error) {
      emit({ event: 'load-error', file: current, message: message(error) });
    }
  }
  current = null;
  // The root test ends when the process exits, also after a premature exit.
  process.on('exit', () => { flush(); if (!premature) done(); });
}

let uncaught = '';
process.on('uncaughtException', (error) => {
  uncaught = message(error);
  emit({ event: 'process-error', message: uncaught });
});

if (spec.runner === 'mocha') runMocha().catch((error) => { emit({ event: 'process-error', message: message(error) }); realExit.call(process, 1); });
else if (spec.runner === 'tap') runTap();
else throw new Error('unknown runner ' + spec.runner);
