'use strict';
// The source file that defines a function.
//
// V8 says which script a function was compiled from and where in it. That
// script is the defining file, or, for built code, the source that the
// bundle's source map names for that position. These are the two cases in
// which a test's execution of the function body is counted as coverage of a
// production file (runtime/coverage.js), so a function is credited to the
// file its coverage is counted in. Neither the function's name nor its text
// decides: another file can hold a function of the same name or the same text.
const fs = require('fs');
const inspector = require('inspector');
const path = require('path');
const { fileURLToPath } = require('url');

const real = (file) => {
  try { return fs.realpathSync(file); } catch (error) { return null; }
};

class Definitions {
  // Create it before the code under test is loaded: V8 reports a script when it
  // compiles it. `runtime` is the folder of test-survival's Node helpers
  // (coverage.js and its source-map reader); without it built code has no source.
  constructor(runtime) {
    this.runtime = runtime;
    this.scripts = new Map();   // script id -> url
    this.maps = new Map();      // bundle path -> {consumer, directory, root} or null
    this.session = new inspector.Session();
    this.session.connect();
    this.session.on('Debugger.scriptParsed', ({ params }) => this.scripts.set(params.scriptId, params.url));
    this.post('Debugger.enable');
    // Only script reports are wanted: a `debugger` statement in the loaded code must not stop it.
    this.post('Debugger.setSkipAllPauses', { skip: true });
  }

  post(method, params) {
    let result, failure, done = false;
    this.session.post(method, params || {}, (error, value) => { failure = error; result = value; done = true; });
    if (!done) throw new Error('inspector call did not complete synchronously: ' + method);
    if (failure) throw failure;
    return result;
  }

  // Where V8 compiled the function from; a bound function is its target.
  location(objectId, depth) {
    const { internalProperties } = this.post('Runtime.getProperties', { objectId, ownProperties: true });
    const named = (name) => (internalProperties || []).find((property) => property.name === name);
    const at = named('[[FunctionLocation]]');
    if (at && at.value && at.value.value) return at.value.value;
    const target = named('[[TargetFunction]]');
    return target && target.value && target.value.objectId && depth < 8 ? this.location(target.value.objectId, depth + 1) : null;
  }

  // {script, source}: the file the function was compiled from and, when that
  // file has a source map, the source the map names for the function. null
  // when V8 has no file for it (a native function).
  of(fn) {
    try {
      globalThis.__testSurvivalSubject = fn;
      const { result } = this.post('Runtime.evaluate', { expression: 'globalThis.__testSurvivalSubject' });
      const at = result && result.objectId ? this.location(result.objectId, 0) : null;
      const url = at ? this.scripts.get(at.scriptId) : null;
      if (!url || !url.startsWith('file:')) return null;
      const script = real(fileURLToPath(url));
      if (script === null) return null;
      return { script, source: this.source(script, at.lineNumber + 1, at.columnNumber) };
    } catch (error) {
      return null;
    } finally {
      delete globalThis.__testSurvivalSubject;
    }
  }

  // The file among `files` (real paths) that defines the function: its position, or -1.
  among(fn, files) {
    const found = this.of(fn);
    if (found === null) return -1;
    const direct = files.indexOf(found.script);
    return direct >= 0 || found.source === null ? direct : files.indexOf(found.source);
  }

  source(script, line, column) {
    if (!this.maps.has(script)) this.maps.set(script, this.map(script));
    const map = this.maps.get(script);
    if (map === null) return null;
    const found = map.consumer.originalPositionFor({ line, column });
    if (!found || found.source == null) return null;
    // Resolved as coverage.js resolves a mapping's source.
    return real(path.resolve(map.directory, map.root, found.source.replace(/^file:\/\//, '')));
  }

  map(script) {
    try {
      const { LineCoverage } = require(path.join(this.runtime, 'coverage.js'));
      const map = LineCoverage.prototype.sourceMap.call(null, script, fs.readFileSync(script, 'utf8'));
      if (!map) return null;
      const { SourceMapConsumer } = require(path.join(this.runtime, 'node_modules', 'source-map-js'));
      return { consumer: new SourceMapConsumer(map.data), directory: map.directory, root: map.data.sourceRoot || '' };
    } catch (error) {
      return null;
    }
  }
}

module.exports = { Definitions, real };
