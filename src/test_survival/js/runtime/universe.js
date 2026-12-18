'use strict';
// Executable lines and top-level functions of production files.
// Usage: node universe.js <root> <relative file>... ; prints JSON to stdout.
const fs = require('fs');
const path = require('path');
const { statements, functions } = require('./statements');

const [root, ...files] = process.argv.slice(2);
const result = { files: {}, errors: {} };
for (const file of files) {
  try {
    const source = fs.readFileSync(path.join(root, file), 'utf8');
    const lines = [...new Set(statements(source).map((s) => s.line))].sort((a, b) => a - b);
    result.files[file] = { lines, functions: functions(source).map(({ start, end, ...rest }) => rest) };
  } catch (error) {
    result.errors[file] = String(error && error.message || error);
  }
}
process.stdout.write(JSON.stringify(result));
