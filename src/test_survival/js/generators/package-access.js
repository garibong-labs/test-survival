'use strict';
// Which scope file defines each function a package exposes.
// Usage, from the folder tests run in:
//   node package-access.js <answer file> <test folder> <runtime folder> <package> <scope file>...
// <test folder> is a folder whose node_modules holds the package, as a test's
// folder does. The answer file gets every function the package exposes: the
// keys that lead to it (as exports.js finds them), its name and the scope
// file that defines it (defining-file.js), by its position in the arguments,
// or none. No answer file is written when the package does not load.
const fs = require('fs');
const path = require('path');
const write = fs.writeFileSync;
const { Definitions, real } = require('./defining-file');
const [out, folder, runtime, name, ...files] = process.argv.slice(2);
const load = require('module').createRequire(path.join(folder, 'test.js'));
const scope = files.map(real);
const definitions = new Definitions(runtime);
let loaded;
try { loaded = load(name); } catch (error) { process.exit(0); }
const functions = [];
const add = (item, keys, fallback) => {
  const index = definitions.among(item, scope);
  functions.push({ keys, name: item.name || fallback, files: index >= 0 ? [index] : [] });
};
const visit = (value, keys) => {
  if (!value || keys.length > 1) return;
  for (const key of Object.keys(value)) {
    let item;
    try { item = value[key]; } catch (error) { continue; }
    if (typeof item === 'function') add(item, [...keys, key], key);
    else if (item && typeof item === 'object') visit(item, [...keys, key]);
  }
};
if (typeof loaded === 'function') add(loaded, [], '');
visit(loaded, []);
write(out, JSON.stringify({ functions }));
// A loaded package can keep the process alive (a timer, an open handle).
process.exit(0);
