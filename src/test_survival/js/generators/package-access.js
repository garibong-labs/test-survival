'use strict';
// Which scope files hold the functions a package exposes.
// Usage, from the folder tests run in:
//   node package-access.js <answer file> <test folder> <package> <scope file>...
// <test folder> is a folder whose node_modules holds the package, as a test's
// folder does. The answer file gets every function the package exposes: the
// keys that lead to it (as exports.js finds them), its name and the scope
// files, by their position in the arguments, whose source holds the
// function's text. No scope file holds it when the package exposes built
// code. No answer file is written when the package does not load.
const fs = require('fs');
const path = require('path');
const write = fs.writeFileSync;
const [out, folder, name, ...files] = process.argv.slice(2);
const load = require('module').createRequire(path.join(folder, 'test.js'));
const sources = files.map((file) => {
  try { return fs.readFileSync(file, 'utf8'); } catch (error) { return null; }
});
let loaded;
try { loaded = load(name); } catch (error) { process.exit(0); }
const functions = [];
const add = (item, keys, fallback) => {
  let text = null;
  try { text = Function.prototype.toString.call(item); } catch (error) { text = null; }
  const holders = [];
  sources.forEach((source, index) => {
    if (text !== null && source !== null && source.includes(text)) holders.push(index);
  });
  functions.push({ keys, name: item.name || fallback, files: holders });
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
