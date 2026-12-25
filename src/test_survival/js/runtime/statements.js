'use strict';
// Executable lines of a JavaScript source file: the lines where a statement
// starts, as in statement coverage. The set depends on the source text only,
// so every group measured at one commit shares one line universe.
const acorn = require('acorn');
const walk = require('acorn-walk');

const SKIPPED = new Set(['BlockStatement', 'EmptyStatement', 'ClassBody', 'StaticBlock']);

function parse(source) {
  const options = { ecmaVersion: 'latest', locations: true, allowHashBang: true,
                    allowReturnOutsideFunction: true, allowAwaitOutsideFunction: true,
                    allowImportExportEverywhere: true };
  let firstError;
  for (const sourceType of ['module', 'script']) {
    try {
      return acorn.parse(source, { ...options, sourceType });
    } catch (error) {
      firstError = firstError || error;
    }
  }
  throw firstError;
}

function isStatement(node) {
  if (SKIPPED.has(node.type)) return false;
  return node.type.endsWith('Statement') || node.type === 'VariableDeclaration'
    || node.type === 'PropertyDefinition';
}

// [{offset, line}] for every statement start, sorted by offset.
function statements(source) {
  const tree = parse(source);
  const found = [];
  walk.full(tree, (node) => {
    if (isStatement(node)) found.push({ offset: node.start, line: node.loc.start.line });
  });
  found.sort((a, b) => a.offset - b.offset);
  return found;
}

// Top-level functions of a module and the names under which it exports them.
function functions(source) {
  const tree = parse(source);
  const result = [];
  const exported = new Map();
  const add = (name, node, how) => {
    if (!name || !node) return;
    result.push({ name, start: node.start, end: node.end, line: node.loc.start.line,
                  end_line: node.loc.end.line, params: node.params ? node.params.map((p) => source.slice(p.start, p.end)) : [],
                  exported: how || null });
  };
  for (const statement of tree.body) {
    if (statement.type === 'FunctionDeclaration') add(statement.id && statement.id.name, statement);
    else if (statement.type === 'ExportDefaultDeclaration') {
      const d = statement.declaration;
      if (d.type === 'FunctionDeclaration' || d.type === 'FunctionExpression' || d.type === 'ArrowFunctionExpression') {
        add((d.id && d.id.name) || 'default', d, 'default');
      } else if (d.type === 'Identifier') exported.set(d.name, 'default');
    } else if (statement.type === 'ExportNamedDeclaration') {
      const d = statement.declaration;
      if (d && d.type === 'FunctionDeclaration') add(d.id.name, d, d.id.name);
      if (d && d.type === 'VariableDeclaration') {
        for (const v of d.declarations) {
          if (v.init && /Function/.test(v.init.type) && v.id.type === 'Identifier') add(v.id.name, v.init, v.id.name);
        }
      }
      for (const s of statement.specifiers || []) exported.set(s.local.name, s.exported.name || s.exported.value);
    } else if (statement.type === 'VariableDeclaration') {
      for (const v of statement.declarations) {
        if (v.init && /Function/.test(v.init.type) && v.id.type === 'Identifier') add(v.id.name, v.init);
      }
    } else if (statement.type === 'ExpressionStatement' && statement.expression.type === 'AssignmentExpression') {
      // CommonJS: module.exports = f; module.exports.name = f; exports.name = f
      const { left, right } = statement.expression;
      const text = source.slice(left.start, left.end);
      const match = /^(?:module\.)?exports(?:\.([A-Za-z_$][\w$]*))?$/.exec(text);
      if (match) {
        const name = match[1] || 'default';
        if (right.type === 'Identifier') exported.set(right.name, name);
        else if (/Function/.test(right.type)) add((right.id && right.id.name) || name, right, name);
      }
    }
  }
  for (const f of result) if (!f.exported && exported.has(f.name)) f.exported = exported.get(f.name);
  return result;
}

// Every function of a source with its head: from where the function begins to
// where its body begins. V8 places a function in its head (at its parameter
// list; an arrow function where it begins), so the head that holds a place,
// the innermost one, is the function that begins there. `name` is the name
// under which `functions` lists that very function, or null when it lists it
// under none (a method, a nested function, a function expression in a call).
function heads(source) {
  const listed = new Map(functions(source).map((f) => [`${f.start}:${f.end}`, f.name]));
  const found = [];
  walk.full(parse(source), (node) => {
    if (!/Function/.test(node.type) || !node.body) return;
    const name = listed.get(`${node.start}:${node.end}`);
    found.push({ start: node.start, body: node.body.start, name: name === undefined ? null : name });
  });
  return found;
}

module.exports = { parse, statements, functions, heads };
