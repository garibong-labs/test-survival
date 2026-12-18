'use strict';
// Run JavaScript test files in one process and record, for each test (a Mocha
// `it`, or a tap test without subtests), its verdict and the production lines
// it executed. Usage: node harness.js <spec.json>
//
// spec: {root, production, runner: "mocha"|"tap", base, files, out, timeout_ms,
//        coverage, mocha}
// The output file receives one JSON object per line: {"event": "load-error"},
// {"event": "unit"} for every finished test, and {"event": "done"} at the end.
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

function record(file, titles, state, failure) {
  const lines = coverage.take();
  emit({ event: 'unit', id: unitId(file, titles), file, title: titles.join(' > '), state,
         message: state === 'pass' ? '' : failure || '', lines });
}

function done() {
  if (finished) return;
  finished = true;
  emit({ event: 'done' });
  fs.closeSync(out);
}

function runMocha() {
  const Mocha = require(spec.mocha);
  const mocha = new Mocha({ timeout: spec.timeout_ms, reporter: Mocha.reporters.Base, color: false });
  const suite = mocha.suite;
  const prune = (parent, file) => {
    parent.suites = parent.suites.filter((s) => s.file !== file);
    parent.tests = parent.tests.filter((t) => t.file !== file);
  };
  for (const file of spec.files) {
    suite.emit('pre-require', global, file, mocha);
    try {
      suite.emit('require', require(file), file, mocha);
    } catch (error) {
      emit({ event: 'load-error', file: relative(file), message: message(error) });
      prune(suite, file);
    }
    suite.emit('post-require', global, file, mocha);
  }
  const failures = new Map();
  const runner = mocha.run(() => { done(); process.exit(0); });
  runner.on('test', () => coverage.reset());
  runner.on('fail', (test, error) => { if (test.type === 'test') failures.set(test, message(error)); });
  runner.on('test end', (test) => {
    if (test.isPending()) { coverage.take(); return; }
    const file = relative(test.file || (test.parent && test.parent.file) || 'unknown');
    const state = test.state === 'passed' && !failures.has(test) ? 'pass' : 'fail';
    record(file, test.titlePath(), state, failures.get(test));
  });
}

function runTap() {
  process.env.TAP_BUFFER = '0';
  const tap = require(require.resolve('tap', { paths: [path.dirname(spec.files[0] || spec.base)] }));
  const Test = tap.Test;
  let current = null;
  const hook = (original) => function (Class, extra, caller) {
    const parent = this;
    if (!parent.__survivalHooked) {
      parent.__survivalHooked = true;
      parent.__survival = parent.__survival || { children: false, titles: [], file: current };
      parent.on('subtestAdd', (child) => {
        const own = parent.__survival;
        own.children = true;
        child.__survival = { children: false, titles: [...own.titles, child.name], file: parent === tap ? current : own.file, failure: '' };
        child.parser.on('result', (result) => {
          if (!result.ok && !result.todo && !result.skip && !child.__survival.failure) {
            const diag = result.diag ? JSON.stringify(result.diag).slice(0, 2000) : '';
            child.__survival.failure = (result.name || 'failed assertion') + (diag ? ' ' + diag : '');
          }
        });
      });
      parent.on('subtestStart', () => coverage.reset());
      parent.on('subtestEnd', (child) => {
        const own = child.__survival;
        if (!own || own.children) return;
        record(own.file, own.titles, child.passing() ? 'pass' : 'fail', own.failure || 'test did not pass');
      });
    }
    return original.call(this, Class, extra, caller);
  };
  Test.prototype.sub = hook(Test.prototype.sub);
  // The root test binds its methods to itself when it is created.
  if (Object.prototype.hasOwnProperty.call(tap, 'sub')) tap.sub = hook(tap.sub).bind(tap);
  // The hook above registers its listeners on each test, the root included,
  // when that test creates its first subtest.
  for (const file of spec.files) {
    current = relative(file);
    try {
      require(file);
    } catch (error) {
      emit({ event: 'load-error', file: current, message: message(error) });
    }
  }
  current = null;
  process.on('exit', done);
}

process.on('uncaughtException', (error) => {
  emit({ event: 'process-error', message: message(error) });
});

if (spec.runner === 'mocha') runMocha();
else if (spec.runner === 'tap') runTap();
else throw new Error('unknown runner ' + spec.runner);
