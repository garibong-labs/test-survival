'use strict';
// How a test reaches one module file under the package name.
// Usage, from a folder whose node_modules holds the package:
//   node module-access.js <module file> <specifier>...
// Prints the first specifier that loads that very file, with the names under
// which the loaded module exposes functions (as exports.js does for the
// package), or null when no specifier loads it.
const fs = require('fs');
const path = require('path');
const load = require('module').createRequire(path.join(process.cwd(), 'test.js'));
const [file, ...specifiers] = process.argv.slice(2);
const real = fs.realpathSync(file);
let answer = null;
for (const specifier of specifiers) {
  let loaded;
  try {
    if (fs.realpathSync(load.resolve(specifier)) !== real) continue;
    loaded = load(specifier);
  } catch (error) {
    continue;
  }
  const functions = {};
  const visit = (value, prefix, depth) => {
    if (!value || depth > 1) return;
    for (const key of Object.keys(value)) {
      let item;
      try { item = value[key]; } catch (error) { continue; }
      if (typeof item === 'function') functions[prefix + key] = item.name || key;
      else if (item && typeof item === 'object') visit(item, prefix + key + '.', depth + 1);
    }
  };
  if (typeof loaded === 'function') functions[''] = loaded.name || '';
  visit(loaded, '', 0);
  answer = { specifier, functions };
  break;
}
// A loaded module can keep the process alive (a timer, an open handle).
fs.writeSync(1, '\n' + JSON.stringify(answer) + '\n');
process.exit(0);
