"""What every JavaScript generator is told about the code under test."""
import hashlib
import json
import re

from ...io import read_json, write_json
from ..adapter import JavaScriptAdapter


def variable(package):
    name = re.sub(r'[^A-Za-z0-9_$]', '_', package.split('/')[-1])
    return name if not name[:1].isdigit() else '_'+name


def module_key(file):
    return re.sub(r'\.(m|c)?js$', '', file).replace('/', '.')


def focal(exp, config):
    """Scope modules at t with their functions and the package paths that expose them.

    The saved context is reused only for the same anchor, package folder, source
    folders and scope; otherwise it is rebuilt, and a generator whose earlier model
    calls used another prompt stops instead of reusing them.
    """
    path = exp/'population/js-focal.json'
    scope = read_json(exp/'population/scope.json')
    identity = dict(anchor=read_json(exp/'results/anchor.json', {}).get('sha'), module=config['project']['module'],
                    sources=config['javascript']['sources'],
                    scope=[dict(file=row['file'], functions=row['functions']) for row in scope['classes']])
    saved = read_json(path)
    if saved is not None and saved.get('identity') == identity:
        return saved
    adapter = JavaScriptAdapter(exp, config)
    root = adapter.root(0)
    package = adapter.package_name(root)
    exported = adapter.node('exports.js', root, cwd=root)
    modules = []
    for row in scope['classes']:
        functions = []
        for name in row['functions']:
            paths = sorted((p for p, fn in exported.items() if fn == name), key=lambda p: (p.count('.'), p != name, len(p), p))
            functions.append(dict(name=name, access=paths[0] if paths else None, aliases=paths[1:]))
        modules.append(dict(key=module_key(row['file']), file=row['file'], source=(root/row['file']).read_text(),
                            functions=functions))
    result = dict(package=package, variable=variable(package), modules=modules, identity=identity)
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


def fingerprint(context, module=None):
    """What a saved generation was made from: the package and the focal source."""
    data = dict(package=context['package'], variable=context['variable'],
                modules=[module] if module is not None else context['modules'])
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def check_saved(saved, expected, where):
    """Stop instead of reusing a generation made for another package or source."""
    if saved.get('context') != expected:
        raise RuntimeError(f'Saved generation in {where} was made for another package, source or scope; '
                           'rerun generate with --force to generate again')
