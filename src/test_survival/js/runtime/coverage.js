'use strict';
// Per-test line coverage from V8 precise block coverage, taken in process.
//
// `Profiler.takePreciseCoverage` returns the counts since the previous call and
// resets them, so taking coverage at the start and at the end of a test gives
// that test's own execution. A source line is covered by a test when a probe on
// that line falls in an executed V8 range: for a source file loaded directly,
// the probes are its statement starts; for a bundle with a source map, they are
// the generated positions of every mapping into a production source file.
//
// What runs outside every test (while the test files and the package load, in
// "before" and "after" hooks, between two tests) belongs to no test. It is not
// dropped: `aside` keeps it for the run, and `outside` returns it.
const fs = require('fs');
const inspector = require('inspector');
const path = require('path');
const { fileURLToPath } = require('url');
const { statements } = require('./statements');

class LineCoverage {
  constructor(root, production) {
    this.root = fs.realpathSync(root);
    this.production = new Set(production);
    this.probes = new Map();   // script url -> sorted [{offset, file, line}] or null
    this.kept = new Set();     // lines that ran outside every test
    this.session = new inspector.Session();
    this.session.connect();
    this.post('Profiler.enable');
    this.post('Profiler.startPreciseCoverage', { callCount: true, detailed: true });
  }

  post(method, params) {
    let result, failure, done = false;
    this.session.post(method, params || {}, (error, value) => { failure = error; result = value; done = true; });
    if (!done) throw new Error('inspector call did not complete synchronously: ' + method);
    if (failure) throw failure;
    return result;
  }

  relative(file) {
    const relative = path.relative(this.root, file);
    return relative.startsWith('..') || path.isAbsolute(relative) ? null : relative.split(path.sep).join('/');
  }

  // Discard what ran since the last call.
  reset() { this.post('Profiler.takePreciseCoverage'); }

  // Lines covered since the last call, as sorted [[file, line]].
  take() { return this.sorted(this.covered()); }

  // Keep what ran since the last call as run outside every test.
  aside() { for (const key of this.covered()) this.kept.add(key); }

  // Lines kept by aside, as sorted [[file, line]].
  outside() { return this.sorted(this.kept); }

  sorted(keys) {
    return [...keys].map((key) => { const [file, line] = key.split('\u0000'); return [file, Number(line)]; })
      .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] - b[1]));
  }

  // Keys (file, NUL, line) of the lines covered since the last call.
  covered() {
    const { result } = this.post('Profiler.takePreciseCoverage');
    const covered = new Set();
    for (const script of result) {
      const probes = this.scriptProbes(script.url);
      if (!probes || !probes.length) continue;
      const ranges = [];
      for (const fn of script.functions) for (const r of fn.ranges) ranges.push(r);
      ranges.sort((a, b) => a.startOffset - b.startOffset || b.endOffset - a.endOffset);
      const stack = [];
      let next = 0;
      for (const probe of probes) {
        while (next < ranges.length && ranges[next].startOffset <= probe.offset) {
          while (stack.length && stack[stack.length - 1].endOffset <= ranges[next].startOffset) stack.pop();
          stack.push(ranges[next++]);
        }
        while (stack.length && stack[stack.length - 1].endOffset <= probe.offset) stack.pop();
        if (stack.length && stack[stack.length - 1].count > 0) covered.add(probe.file + '\u0000' + probe.line);
      }
    }
    return covered;
  }

  scriptProbes(url) {
    if (this.probes.has(url)) return this.probes.get(url);
    let probes = null;
    try {
      if (url.startsWith('file:')) probes = this.computeProbes(fileURLToPath(url));
    } catch (error) {
      probes = null;
    }
    this.probes.set(url, probes);
    return probes;
  }

  computeProbes(file) {
    const real = fs.realpathSync(file);
    const relative = this.relative(real);
    if (relative === null || relative.split('/').includes('node_modules')) return null;
    const source = fs.readFileSync(real, 'utf8');
    if (this.production.has(relative)) {
      return statements(source).map((s) => ({ offset: s.offset, file: relative, line: s.line }));
    }
    const map = this.sourceMap(real, source);
    if (!map) return null;
    const { SourceMapConsumer } = require('source-map-js');
    const consumer = new SourceMapConsumer(map.data);
    const starts = [0];
    for (let i = 0; i < source.length; i++) if (source.charCodeAt(i) === 10) starts.push(i + 1);
    const resolved = new Map();
    const probes = [];
    consumer.eachMapping((m) => {
      if (m.source == null || m.originalLine == null) return;
      if (!resolved.has(m.source)) {
        const target = path.resolve(map.directory, map.data.sourceRoot || '', m.source.replace(/^file:\/\//, ''));
        const name = this.relative(target);
        resolved.set(m.source, name !== null && this.production.has(name) ? name : null);
      }
      const name = resolved.get(m.source);
      if (name === null || m.generatedLine > starts.length) return;
      probes.push({ offset: starts[m.generatedLine - 1] + m.generatedColumn, file: name, line: m.originalLine });
    });
    probes.sort((a, b) => a.offset - b.offset);
    return probes;
  }

  sourceMap(file, source) {
    const match = /\/\/[#@] sourceMappingURL=([^\s'"]+)\s*$/m.exec(source.slice(-2000));
    if (!match) return null;
    const reference = match[1];
    if (reference.startsWith('data:')) {
      const comma = reference.indexOf(',');
      const payload = reference.slice(comma + 1);
      const text = /;base64/.test(reference.slice(0, comma)) ? Buffer.from(payload, 'base64').toString('utf8') : decodeURIComponent(payload);
      return { data: JSON.parse(text), directory: path.dirname(file) };
    }
    const mapFile = path.resolve(path.dirname(file), decodeURIComponent(reference));
    if (!fs.existsSync(mapFile)) return null;
    return { data: JSON.parse(fs.readFileSync(mapFile, 'utf8')), directory: path.dirname(mapFile) };
  }
}

class NoCoverage {
  reset() {}
  take() { return null; }
  aside() {}
  outside() { return null; }
}

module.exports = { LineCoverage, NoCoverage };
