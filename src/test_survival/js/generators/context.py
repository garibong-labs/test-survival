"""What every JavaScript generator is told about the code under test."""
import re

from ...io import read_json, write_json
from ..adapter import JavaScriptAdapter


def variable(package):
    name = re.sub(r'[^A-Za-z0-9_$]', '_', package.split('/')[-1])
    return name if not name[:1].isdigit() else '_'+name


def module_key(file):
    return re.sub(r'\.(m|c)?js$', '', file).replace('/', '.')


def focal(exp, config):
    """Scope modules at t with their functions and the package paths that expose them."""
    path = exp/'population/js-focal.json'
    saved = read_json(path)
    if saved is not None:
        return saved
    adapter = JavaScriptAdapter(exp, config)
    root = adapter.root(0)
    package = adapter.package_name(root)
    exported = adapter.node('exports.js', root, cwd=root)
    modules = []
    for row in read_json(exp/'population/scope.json')['classes']:
        functions = []
        for name in row['functions']:
            paths = sorted((p for p, fn in exported.items() if fn == name), key=lambda p: (p.count('.'), p != name, len(p), p))
            functions.append(dict(name=name, access=paths[0] if paths else None, aliases=paths[1:]))
        modules.append(dict(key=module_key(row['file']), file=row['file'], source=(root/row['file']).read_text(),
                            functions=functions))
    result = dict(package=package, variable=variable(package), modules=modules)
    write_json(path, result)
    return result


def usage(context, module):
    """The import instruction a Java prompt does not need: how a test reaches the functions."""
    reachable = [f for f in module['functions'] if f['access'] is not None]
    lines = [f"The module is part of the npm package `{context['package']}`. Import the package with "
             f"`const {context['variable']} = require('{context['package']}');` and use Node's built-in `assert` module for assertions."]
    if reachable:
        lines.append('Call the functions through the package: ' + ', '.join(
            f"`{f['name']}` as `{context['variable']}{'.'+f['access'] if f['access'] else ''}`" for f in reachable) + '.')
    hidden = [f['name'] for f in module['functions'] if f['access'] is None]
    if hidden:
        lines.append('These functions are not exported by the package and can be tested only through the exported ones: '
                     + ', '.join(f'`{n}`' for n in hidden) + '.')
    return '\n'.join(lines)
