"""What every JavaScript generator is told about the code under test."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from ...io import read_json, write_json
from ..adapter import JavaScriptAdapter

MODULE_ACCESS = Path(__file__).with_name('module-access.js')
# Names a test cannot give to the variable that holds the module.
TAKEN = frozenset('''assert await break case catch class const continue debugger default delete describe do else enum
export extends false finally for function if implements import in instanceof interface it let new null package private
protected public require return static super switch this throw true try typeof var void while with yield'''.split())


def variable(package):
    name = re.sub(r'[^A-Za-z0-9_$]', '_', package.split('/')[-1])
    return name if not name[:1].isdigit() else '_'+name


def access_paths(exposed, name):
    """The names under which `exposed` (name: function name) holds a function, the shortest first."""
    return sorted((p for p, fn in exposed.items() if fn == name), key=lambda p: (p.count('.'), p != name, len(p), p))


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
            paths = access_paths(exported, name)
            functions.append(dict(name=name, access=paths[0] if paths else None, aliases=paths[1:]))
        modules.append(dict(key=module_key(row['file']), file=row['file'], source=(root/row['file']).read_text(),
                            functions=functions))
    result = dict(package=package, variable=variable(package), modules=modules, identity=identity)
    write_json(path, result)
    return result


def module_access(exp, config, context):
    """How a test loads each scope module itself, by module key.

    A module has an entry when `require('<package>/<file>')` from a test loads
    that very file at t: the specifier, a variable name and the names under
    which the loaded module exposes its functions. It has none when the package
    does not let a test load the file (an `exports` map that leaves it out, a
    source Node cannot load as it is); a test then reaches it through the
    package. Kept beside the focal context and not in it, so the generations
    the other generators saved for that context stay valid.
    """
    path = exp/'population/js-module-access.json'
    saved = read_json(path)
    if saved is not None and saved.get('identity') == context['identity']:
        return saved['modules']
    adapter = JavaScriptAdapter(exp, config)
    root = adapter.root(0)
    folder = adapter.work/'module-access'
    adapter.link_modules(folder, root, [])
    modules = {}
    for module in context['modules']:
        file = module['file']
        specifiers = [f"{context['package']}/{name}" for name in dict.fromkeys((re.sub(r'\.js$', '', file), file))]
        try:
            result = subprocess.run(['node', str(MODULE_ACCESS), str(root/file), *specifiers], capture_output=True, text=True,
                                    timeout=config['runner']['timeouts']['compile'], cwd=folder, env=adapter.environment())
            answer = json.loads(result.stdout.strip().splitlines()[-1]) if result.returncode == 0 else None
        except (subprocess.TimeoutExpired, ValueError, IndexError):
            answer = None
        if not answer:
            continue
        name = variable(re.sub(r'\.(m|c)?js$', '', file.rsplit('/', 1)[-1]))
        functions = []
        for function in module['functions']:
            paths = access_paths(answer['functions'], function['name'])
            functions.append(dict(name=function['name'], access=paths[0] if paths else None))
        modules[module['key']] = dict(specifier=answer['specifier'], variable=name+'_' if name in TAKEN else name,
                                      functions=functions)
    write_json(path, dict(identity=context['identity'], modules=modules))
    return modules


def usage(context, module, access=None):
    """The import instruction a Java prompt does not need: how a test reaches the functions.

    With `access` (the module's entry of module_access) the test loads the
    module file itself, as a Java test reaches its class; without it the test
    goes through the package.
    """
    package = context['package']
    if access:
        holder, name, functions = 'module', access['variable'], access['functions']
        lines = [f"The module is the file `{module['file']}` of the npm package `{package}`. Import the module itself with "
                 f"`const {name} = require('{access['specifier']}');` and use Node's built-in `assert` module for assertions."]
    else:
        holder, name, functions = 'package', context['variable'], module['functions']
        lines = [f"The module is part of the npm package `{package}`. Import the package with "
                 f"`const {name} = require('{package}');` and use Node's built-in `assert` module for assertions."]
    reachable = [f for f in functions if f['access'] is not None]
    if reachable:
        lines.append(f'Call the functions through the {holder}: ' + ', '.join(
            f"`{f['name']}` as `{name}{'.'+f['access'] if f['access'] else ''}`" for f in reachable) + '.')
    hidden = [f['name'] for f in functions if f['access'] is None]
    if hidden:
        lines.append(f'These functions are not exported by the {holder} and can be tested only through the exported ones: '
                     + ', '.join(f'`{n}`' for n in hidden) + '.')
    lines.append(f"Use only Node's built-in modules and the package `{package}` in the test; do not import any other library.")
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
