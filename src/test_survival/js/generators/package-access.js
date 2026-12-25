'use strict';
// Which scope file defines each function a package exposes.
// Usage, from the folder tests run in:
//   node package-access.js <answer file> <test folder> <runtime folder> <package> <scope file>...
// <test folder> is a folder whose node_modules holds the package, as a test's
// folder does. The answer file gets every function that a path of properties
// leads to from the loaded package: the keys of the path, whether the last key
// is a property of its holder itself (`own`) or one the holder inherits, the
// function's name, a number that is the same for every path to that one
// function, and the scope file that defines it (defining-file.js), by its
// position in the arguments, or none. With a scope file come the line of that
// file the function begins on, a number (`place`) that is the same for the
// functions that are one function of the source (made several times, or built
// into several places), and which function of the file it is: `placed`,
// `site` and `declared`, as defining-file.js gives them.
// The answer says `loaded: false`, and nothing else, when the package does not
// load. No answer file is written when the helper does not get to its end
// (it is stopped at the caller's timeout, or the package ends the process):
// the caller must not take that for a package without functions.
//
// The properties followed are the ones testpilot2 follows when it explores a
// package (src/exploreAPI.ts), so the two see the same functions: the
// enumerable properties and the own data properties of objects, arrays and
// functions (a class's `prototype` and static members among them), except
// those whose name starts with `_`, `constructor`, `super`, `super_` and a
// function's `arguments`, `caller`, `length` and `name`. A value is followed
// once, the shortest path first; every path to a function is reported.
const fs = require('fs');
const path = require('path');
const { types } = require('util');
const write = fs.writeFileSync;
const { Definitions, real } = require('./defining-file');
const [out, folder, runtime, name, ...files] = process.argv.slice(2);
const load = require('module').createRequire(path.join(folder, 'test.js'));
const scope = files.map(real);
const definitions = new Definitions(runtime);
let loaded;
try { loaded = load(name); } catch (error) { write(out, JSON.stringify({ loaded: false })); process.exit(0); }
const functions = [];
const known = new Map();   // function -> {id, files, line, place, placed, site, declared}
const places = new Map();  // a function of the source -> number
const add = (item, keys, own) => {
  if (!known.has(item)) {
    const found = definitions.where(item, scope);
    // A function of the source is where it begins in its file, or else where V8 compiled it.
    const source = found && (found.site === null ? found.compiled : `${found.index}@${found.site}`);
    if (found && !places.has(source)) places.set(source, places.size);
    known.set(item, { id: known.size, files: found ? [found.index] : [], line: found ? found.line : null,
                      place: found ? places.get(source) : null, placed: found ? found.placed : false,
                      site: found ? found.site : null, declared: found ? found.declared : null });
  }
  let named = '';
  try { named = typeof item.name === 'string' ? item.name : ''; } catch (error) { /* a name that cannot be read */ }
  functions.push({ keys, own, name: named || (keys.length ? keys[keys.length - 1] : ''), ...known.get(item) });
};
const UNFOLLOWED = new Set(['constructor', 'super', 'super_']);
const OF_A_FUNCTION = new Set(['arguments', 'caller', 'length', 'name']);
const properties = (value) => {
  const names = new Set();
  try {
    for (const key in value) names.add(key);
    for (const [key, descriptor] of Object.entries(Object.getOwnPropertyDescriptors(value))) {
      if ('value' in descriptor) names.add(key);
    }
  } catch (error) { /* a proxy that does not list its properties */ }
  return names;
};
const followed = new Set();
const queue = [[loaded, [], true]];
for (let next = 0; next < queue.length; next += 1) {
  const [value, keys, own] = queue[next];
  const kind = typeof value;
  if (kind === 'function') add(value, keys, own);
  if (value === null || (kind !== 'object' && kind !== 'function') || followed.has(value)) continue;
  followed.add(value);
  for (const key of properties(value)) {
    if (key.startsWith('_') || UNFOLLOWED.has(key) || (kind === 'function' && OF_A_FUNCTION.has(key))
        || (Array.isArray(value) && key === 'length')) continue;
    let item;
    try { item = value[key]; } catch (error) { continue; }
    if (types.isPromise(item)) {
      // A getter can hand out a promise that rejects; nobody else would handle it.
      try { Promise.prototype.then.call(item, undefined, () => {}); } catch (error) { /* left to the runtime */ }
    }
    // Only a function is reported and only an object or a function is followed: a number of a long array is neither.
    if (item === null || (typeof item !== 'object' && typeof item !== 'function')) continue;
    let held = false;
    try { held = Object.prototype.hasOwnProperty.call(value, key); } catch (error) { /* a proxy that does not say */ }
    queue.push([item, [...keys, key], held]);
  }
}
write(out, JSON.stringify({ loaded: true, functions }));
// A loaded package can keep the process alive (a timer, an open handle).
process.exit(0);
