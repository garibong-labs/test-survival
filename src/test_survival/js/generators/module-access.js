'use strict';
// How a test reaches one module file under the package name.
// Usage, from the folder tests run in:
//   node module-access.js <answer file> <test folder> <runtime folder> <module file> <variable> <specifier>...
// <test folder> is a folder whose node_modules holds the package, as a test's
// folder does. The answer file gets the first specifier that loads that very
// file, the functions the loaded module exposes (the keys that lead to each,
// as exports.js finds them for the package) and a name a CommonJS test can
// declare for the module. A module can expose another file's function, also
// under the name of a function of its own: `own` says that the module file
// defines the exposed function, and `placed`, `site` and `declared` which of
// the file's functions it is (defining-file.js). No answer file is written
// when no specifier loads it.
const fs = require('fs');
const path = require('path');
const write = fs.writeFileSync;
const { Definitions } = require('./defining-file');
const [out, folder, runtime, file, wanted, ...specifiers] = process.argv.slice(2);
const definitions = new Definitions(runtime);
const load = require('module').createRequire(path.join(folder, 'test.js'));
const real = fs.realpathSync(file);
// What the module file says of an exposed function, whatever name it goes by there.
const said = (item) => {
  const found = definitions.where(item, [real]);
  return found === null ? { own: false, placed: false, site: null, declared: null }
    : { own: true, placed: found.placed, site: found.site, declared: found.declared };
};
// Names a test already uses: Node's assert and Mocha's interface.
const used = new Set(['assert', 'describe', 'context', 'it', 'specify', 'before', 'after', 'beforeEach', 'afterEach',
  'xdescribe', 'xcontext', 'xit', 'xspecify', 'run']);
// A CommonJS file is a function of these five names; a strict test cannot declare them or a reserved word.
const declares = (name) => {
  try {
    new Function('exports', 'require', 'module', '__filename', '__dirname', `'use strict'; const ${name} = 0;`);
    return true;
  } catch (error) {
    return false;
  }
};
let variable = wanted;
while (used.has(variable) || !declares(variable)) variable += '_';
for (const specifier of specifiers) {
  let loaded;
  try {
    if (fs.realpathSync(load.resolve(specifier)) !== real) continue;
    loaded = load(specifier);
  } catch (error) {
    continue;
  }
  const functions = [];
  const visit = (value, keys) => {
    if (!value || keys.length > 1) return;
    for (const key of Object.keys(value)) {
      let item;
      try { item = value[key]; } catch (error) { continue; }
      if (typeof item === 'function') functions.push({ keys: [...keys, key], name: item.name || key, ...said(item) });
      else if (item && typeof item === 'object') visit(item, [...keys, key]);
    }
  };
  if (typeof loaded === 'function') functions.push({ keys: [], name: loaded.name || '', ...said(loaded) });
  visit(loaded, []);
  write(out, JSON.stringify({ specifier, variable, functions }));
  break;
}
// A loaded module can keep the process alive (a timer, an open handle).
process.exit(0);
