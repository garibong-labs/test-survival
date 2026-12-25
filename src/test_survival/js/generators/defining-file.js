'use strict';
// The source file that defines a function, and which function of that file it is.
//
// V8 says which script a function was compiled from and where in it. That
// script is the defining file, or, for built code, the source that the
// bundle's source map names for that position. These are the two cases in
// which a test's execution of the function body is counted as coverage of a
// production file (runtime/coverage.js), so a function is credited to the
// file its coverage is counted in. Neither the function's name nor its text
// decides: another file can hold a function of the same name or the same text.
//
// The place also says which function of the file it is: the one whose head
// holds the place (runtime/statements.js, `heads`), under the name the scope
// lists that very function by, if it lists it. Two functions of one file can
// have the same name (a declared function and a method of an object), and one
// function can be held under two keys, so here too the name does not decide.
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
    this.sources = new Map();   // source path -> {starts, heads, shift} or null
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

  // {script, source, at, sourceAt}: the file the function was compiled from and
  // where it begins there ({line, column}, lines from 1) and, when that file has
  // a source map, the source and the place the map names for the function (null
  // when it names no line). null when V8 has no file for it (a native function).
  of(fn) {
    try {
      globalThis.__testSurvivalSubject = fn;
      const { result } = this.post('Runtime.evaluate', { expression: 'globalThis.__testSurvivalSubject' });
      const at = result && result.objectId ? this.location(result.objectId, 0) : null;
      const url = at ? this.scripts.get(at.scriptId) : null;
      if (!url || !url.startsWith('file:')) return null;
      const script = real(fileURLToPath(url));
      if (script === null) return null;
      const mapped = this.mapped(script, at.lineNumber + 1, at.columnNumber);
      return { script, source: mapped && mapped.file, at: { line: at.lineNumber + 1, column: at.columnNumber },
               sourceAt: mapped && mapped.at };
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

  // The scope file among `files` that defines the function, and which of its
  // functions it is: {index, line, compiled, placed, site, declared}, or null
  // when no scope file defines it. `line` is the line of that file the
  // function begins on (null when a source map names none). `compiled` is
  // where the function begins in the file V8 compiled: two functions with the
  // same `compiled` are one function of the source, made twice.
  //
  // `placed` says that the place decides which function of the file this is:
  // `site` is then where that function begins in the file (an offset; null for
  // what is no function of the source, a class without a constructor) and
  // `declared` the name the scope lists that very function under, or null.
  // The place does not decide when the file cannot be read as the scope reads
  // it, or when a source map names no place or one that lies in no function's
  // head; the caller then goes by the function's name, as before.
  where(fn, files) {
    const found = this.of(fn);
    if (found === null) return null;
    const compiled = `${found.script}:${found.at.line}:${found.at.column}`;
    const direct = files.indexOf(found.script);
    const index = direct >= 0 || found.source === null ? direct : files.indexOf(found.source);
    if (index < 0) return null;
    const at = direct >= 0 ? found.at : found.sourceAt;
    const head = at ? this.head(files[index], at.line, at.column) : undefined;
    // In the file V8 compiled, a place in no head is no function: a class that has no constructor.
    const placed = head !== undefined && (head !== null || direct >= 0);
    return { index, line: at && at.line, compiled, placed, site: placed && head ? head.start : null,
             declared: placed && head ? head.name : null };
  }

  // The function of a source file whose head holds a place (line from 1, column
  // from 0, as V8 and source maps count them): {start, name}, null when no head
  // holds it, undefined when the file cannot be read as the scope reads it.
  head(file, line, column) {
    if (!this.sources.has(file)) this.sources.set(file, this.layout(file));
    const source = this.sources.get(file);
    if (source === null || !(line >= 1 && line <= source.starts.length)) return undefined;
    const offset = source.starts[line - 1] + column + (line === 1 ? source.shift : 0);
    let innermost = null;
    for (const head of source.heads) {
      if (head.start <= offset && offset <= head.body && (innermost === null || head.start > innermost.start)) innermost = head;
    }
    return innermost;
  }

  layout(file) {
    try {
      const text = fs.readFileSync(file, 'utf8');
      const starts = [0];
      for (const end of text.matchAll(/\r\n?|\n|\u2028|\u2029/g)) starts.push(end.index + end[0].length);
      // Node does not hand a byte order mark to V8: the first line's columns are counted after it.
      return { starts, heads: require(path.join(this.runtime, 'statements.js')).heads(text), shift: text.startsWith('\ufeff') ? 1 : 0 };
    } catch (error) {
      return null;
    }
  }

  // {file, at}: the source the bundle's map names for a position and the place in it, or null.
  mapped(script, line, column) {
    if (!this.maps.has(script)) this.maps.set(script, this.map(script));
    const map = this.maps.get(script);
    if (map === null) return null;
    const found = map.consumer.originalPositionFor({ line, column });
    if (!found || found.source == null) return null;
    // Resolved as coverage.js resolves a mapping's source.
    const file = real(path.resolve(map.directory, map.root, found.source.replace(/^file:\/\//, '')));
    const at = Number.isInteger(found.line) && Number.isInteger(found.column) ? { line: found.line, column: found.column } : null;
    return file === null ? null : { file, at };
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
