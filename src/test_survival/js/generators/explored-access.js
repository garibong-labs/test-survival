'use strict';
// Which scope file defines each function testpilot2 explored.
// Usage, from the package's folder, where tests run:
//   node explored-access.js <answer file> <test folder> <runtime folder> <package> <api file> <scope file>...
// <test folder> is a folder whose node_modules holds the package, as a test's
// folder does. <api file> is the api.json testpilot2 writes: for each function
// the access path that names it (the package name, then `.name`, `[0]` or
// `['a-b']` for each property) and its source text. The answer file gets, for
// every path that leads testpilot2 and a test to the same definition of the
// listed function, the scope file that defines it (defining-file.js) by its
// position in the arguments, or -1. No answer file is written when the package
// does not load from the test folder.
const fs = require('fs');
const path = require('path');
const write = fs.writeFileSync;
const { Definitions, real } = require('./defining-file');
const [out, folder, runtime, name, list, ...files] = process.argv.slice(2);
const load = require('module').createRequire(path.join(folder, 'test.js'));
const scope = files.map(real);
const definitions = new Definitions(runtime);
const api = JSON.parse(fs.readFileSync(list, 'utf8'));
// A test loads the package by its name. testpilot2 loads it by its folder, to
// explore it and again to run a candidate test (its validator rewrites the
// test's require to the folder), so an `exports` map can lead the two to
// different files.
let loaded;
try { loaded = load(name); } catch (error) { process.exit(0); }
let explored = null;
try { explored = require(process.cwd()); } catch (error) { /* no path is kept */ }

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
// The values a path can stand for, from the loaded package `root`.
const reached = (root, keys) => {
  let prefix = name;
  let values = root === null || root === undefined ? [] : widened([root], prefix);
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
  // path counts only where that says enough: on both sides it leads to a function
  // of that text, and all of those are defined in one place. No such function on
  // the test's side: a test reaches something else by this path. Such functions
  // from different files, on one side or one on each: the same text can close
  // over other values, so what testpilot2 listed and ran is not what is measured.
  const listedAs = (root) => reached(root, keys).filter((value) => typeof value === 'function' && text(value) === listed);
  const [tested, listedThere] = [listedAs(loaded), listedAs(explored)];
  const origins = [...new Set([...tested, ...listedThere].map((value) => definitions.among(value, scope)))];
  if (tested.length > 0 && listedThere.length > 0 && origins.length === 1) functions.push({ path: accessPath, file: origins[0] });
}
write(out, JSON.stringify({ functions }));
// A loaded package can keep the process alive (a timer, an open handle).
process.exit(0);
