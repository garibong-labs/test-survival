'use strict';
// Which scope file defines each function testpilot2 explored.
// Usage, from the folder tests run in:
//   node explored-access.js <answer file> <test folder> <runtime folder> <package> <api file> <scope file>...
// <test folder> is a folder whose node_modules holds the package, as a test's
// folder does. <api file> is the api.json testpilot2 writes: for each function
// the access path that names it (the package name, then `.name`, `[0]` or
// `['a-b']` for each property) and its source text. The answer file gets, for
// every path that leads a test to the function testpilot2 listed, the scope
// file that defines the function (defining-file.js) by its position in the
// arguments, or -1. No answer file is written when the package does not load.
const fs = require('fs');
const path = require('path');
const write = fs.writeFileSync;
const { Definitions, real } = require('./defining-file');
const [out, folder, runtime, name, list, ...files] = process.argv.slice(2);
const load = require('module').createRequire(path.join(folder, 'test.js'));
const scope = files.map(real);
const definitions = new Definitions(runtime);
const api = JSON.parse(fs.readFileSync(list, 'utf8'));
let loaded;
try { loaded = load(name); } catch (error) { process.exit(0); }

const STEP = /\.([A-Za-z_$][\w$]*)|\[(\d+)\]|\['((?:[^'\\]|\\.)*)'\]/y;
// The properties a path names after the package: [{text, key}], or null when it is not a path testpilot2 writes.
const steps = (text) => {
  const found = [];
  STEP.lastIndex = 0;
  while (STEP.lastIndex < text.length) {
    const from = STEP.lastIndex;
    const match = STEP.exec(text);
    if (match === null) return null;
    const key = match[1] !== undefined ? match[1] : match[2] !== undefined ? match[2] : match[3].replace(/\\(.)/g, '$1');
    found.push({ text: text.slice(from, STEP.lastIndex), key });
  }
  return found;
};
const property = (value, key) => {
  try { return value[key]; } catch (error) { return undefined; }
};
// testpilot2 leaves a property `default` out of a path that has no dot yet, so
// such a path also stands for the `default` of what it names.
const widened = (values, prefix) => {
  if (prefix.includes('.')) return values;
  const all = [...values];
  for (let index = 0; index < all.length && all.length < 8; index++) {
    const inner = property(all[index], 'default');
    if (inner !== undefined && inner !== null && !all.includes(inner)) all.push(inner);
  }
  return all;
};
// The values a path can stand for.
const reached = (keys) => {
  let prefix = name;
  let values = widened([loaded], prefix);
  for (const step of keys) {
    values = values.map((value) => property(value, step.key)).filter((value) => value !== undefined && value !== null);
    prefix += step.text;
    values = widened(values, prefix);
  }
  return values;
};
const text = (fn) => {
  try { return Function.prototype.toString.call(fn); } catch (error) { return null; }
};

const functions = [];
for (const entry of Array.isArray(api) ? api : []) {
  const accessPath = entry && entry.accessPath;
  const listed = entry && entry.descriptor && entry.descriptor.implementation;
  if (typeof accessPath !== 'string' || typeof listed !== 'string' || !accessPath.startsWith(name)) continue;
  const keys = steps(accessPath.slice(name.length));
  if (keys === null) continue;
  // The function testpilot2 listed is known here by its source text alone, so the
  // path counts only where that says enough. No function of that text: a test
  // reaches something else by this path (testpilot2 loads the package by its
  // folder, a test by its name, and an `exports` map can lead the two to
  // different files). Functions of that text from different files: which of them
  // testpilot2 listed is not known. Both are left out.
  const matches = reached(keys).filter((value) => typeof value === 'function' && text(value) === listed);
  const origins = [...new Set(matches.map((value) => definitions.among(value, scope)))];
  if (origins.length === 1) functions.push({ path: accessPath, file: origins[0] });
}
write(out, JSON.stringify({ functions }));
// A loaded package can keep the process alive (a timer, an open handle).
process.exit(0);
