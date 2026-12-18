'use strict';
// Names under which a package exposes functions. Usage: node exports.js <package dir>
// The trailing separator makes Node resolve the folder, never a same-named file.
const pkg = require(require('path').resolve(process.argv[2]) + require('path').sep);
const result = {};
const visit = (value, prefix, depth) => {
  if (!value || depth > 1) return;
  for (const key of Object.keys(value)) {
    let item;
    try { item = value[key]; } catch (error) { continue; }
    if (typeof item === 'function') result[prefix + key] = item.name || key;
    else if (item && typeof item === 'object') visit(item, prefix + key + '.', depth + 1);
  }
};
if (typeof pkg === 'function') result[''] = pkg.name || '';
visit(pkg, '', 0);
process.stdout.write(JSON.stringify(result));
