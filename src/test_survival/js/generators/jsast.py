"""tree-sitter analysis of JavaScript modules and Mocha test files.

KTester's authors note that porting it to another language means replacing
its AST tool; this module is that replacement for JavaScript. It finds a
module's imports and the signatures of the functions it depends on, and it
locates, inserts and removes `it(...)` tests in a generated test file.
"""
from functools import lru_cache
import threading
import re

TEST_CALLS = ('it', 'test', 'specify')
SUITE_CALLS = ('describe', 'context', 'suite')


@lru_cache(maxsize=1)
def language():
    import tree_sitter
    import tree_sitter_javascript
    return tree_sitter.Language(tree_sitter_javascript.language())


_local = threading.local()


def parser():
    """This thread's parser: a tree-sitter Parser refuses a second parse while one runs."""
    if getattr(_local, 'parser', None) is None:
        import tree_sitter
        _local.parser = tree_sitter.Parser(language())
    return _local.parser


def parse(text):
    data = text.encode()
    return data, parser().parse(data).root_node


def walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', 'b': '\b', 'f': '\f', 'v': '\v', '0': '\0'}


def unescape(sequence):
    """The character a JavaScript escape sequence stands for, without evaluating code."""
    body = sequence[1:]
    if body.startswith('\n') or body.startswith('\r') or body in ('\u2028', '\u2029'):
        return ''  # line continuation
    if body.startswith('u{'):
        try:
            return chr(int(body[2:-1], 16))
        except ValueError:  # out of range: not a title any run reports
            return sequence
    if body.startswith(('u', 'x')) and len(body) > 1:
        try:
            return chr(int(body[1:], 16))
        except ValueError:
            return body
    return ESCAPES.get(body, body)


def string_value(data, node):
    """A string or template literal's value: escapes decoded, a substitution kept as source text."""
    if node is None or node.type not in ('string', 'template_string'):
        return None
    parts = []
    for child in node.children:
        text = data[child.start_byte:child.end_byte].decode(errors='replace')
        if child.type == 'escape_sequence':
            parts.append(unescape(text))
        elif child.type in ('string_fragment', 'template_substitution'):
            parts.append(text)
    return pair_surrogates(''.join(parts))


def pair_surrogates(text):
    """Join UTF-16 escape pairs (\\uD83D\\uDE00 is one character, as in JavaScript).

    A surrogate left unpaired keeps its escape text, so the title stays
    storable as UTF-8; no run reports a test under it.
    """
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if '\ud800' <= c <= '\udbff' and i+1 < len(text) and '\udc00' <= text[i+1] <= '\udfff':
            out.append(chr(0x10000 + ((ord(c)-0xD800) << 10) + (ord(text[i+1])-0xDC00)))
            i += 2
            continue
        out.append(f'\\u{ord(c):04X}' if '\ud800' <= c <= '\udfff' else c)
        i += 1
    return ''.join(out)


def has_error(text):
    _, root = parse(text)
    return root.has_error


def imports(text):
    """[{'source': specifier, 'names': {local: imported}}] of import and require forms."""
    data, root = parse(text)
    result = []
    for node in walk(root):
        if node.type == 'import_statement':
            source = string_value(data, node.child_by_field_name('source'))
            names = {}
            for child in walk(node):
                if child.type == 'import_specifier':
                    name = child.child_by_field_name('name')
                    alias = child.child_by_field_name('alias') or name
                    names[data[alias.start_byte:alias.end_byte].decode()] = data[name.start_byte:name.end_byte].decode()
                elif child.type == 'import_clause':
                    for sub in child.children:
                        if sub.type == 'identifier':
                            names[data[sub.start_byte:sub.end_byte].decode()] = 'default'
            result.append(dict(source=source, names=names))
        elif node.type == 'variable_declarator':
            value = node.child_by_field_name('value')
            if value is not None and value.type == 'call_expression':
                function = value.child_by_field_name('function')
                arguments = value.child_by_field_name('arguments')
                if function is not None and data[function.start_byte:function.end_byte] == b'require' and arguments is not None:
                    literal = next((c for c in arguments.children if c.type == 'string'), None)
                    target = node.child_by_field_name('name')
                    if literal is not None and target is not None:
                        result.append(dict(source=string_value(data, literal),
                                           names={data[target.start_byte:target.end_byte].decode(): 'default'}))
    return result


def called_names(text, start=0, end=None):
    data, root = parse(text)
    end = len(data) if end is None else end
    names = set()
    for node in walk(root):
        if node.type == 'call_expression' and start <= node.start_byte < end:
            function = node.child_by_field_name('function')
            if function is not None and function.type == 'identifier':
                names.add(data[function.start_byte:function.end_byte].decode())
    return names


def signatures(text):
    """{function name: header with its leading doc comment} of top-level functions."""
    data, root = parse(text)
    result = {}
    children = root.children
    for position, node in enumerate(children):
        target = node
        if node.type == 'export_statement':
            target = node.child_by_field_name('declaration') or next((c for c in node.children if 'function' in c.type), node)
        if target.type not in ('function_declaration', 'generator_function_declaration'):
            continue
        name = target.child_by_field_name('name')
        body = target.child_by_field_name('body')
        if name is None or body is None:
            continue
        header = data[node.start_byte:body.start_byte].decode().strip()
        comment = ''
        if position and children[position-1].type == 'comment':
            comment = data[children[position-1].start_byte:children[position-1].end_byte].decode()+'\n'
        result[data[name.start_byte:name.end_byte].decode()] = comment+header
    return result


def _callee(data, node):
    function = node.child_by_field_name('function')
    if function is None:
        return None
    if function.type == 'member_expression':  # it.only, describe.skip
        function = function.child_by_field_name('object')
    return data[function.start_byte:function.end_byte].decode() if function is not None else None


def _statement(node):
    parent = node.parent
    return parent if parent is not None and parent.type == 'expression_statement' else node


def tests(text):
    """[{'title', 'start', 'end', 'line'}] of `it(...)` statements, as byte offsets."""
    data, root = parse(text)
    found = []
    for node in walk(root):
        if node.type == 'call_expression' and _callee(data, node) in TEST_CALLS:
            arguments = node.child_by_field_name('arguments')
            title = None
            if arguments is not None:
                first = next((c for c in arguments.children if c.is_named and c.type != 'comment'), None)
                title = string_value(data, first)
            statement = _statement(node)
            found.append(dict(title=title, start=statement.start_byte, end=statement.end_byte,
                              line=statement.start_point[0]+1, end_line=statement.end_point[0]+1))
    return found


def _call(data, node):
    """(name, property) of a call's callee: `it` gives ('it', None), `it.skip` ('it', 'skip'), `t.test` ('t', 'test')."""
    function = node.child_by_field_name('function')
    if function is None:
        return None, None
    if function.type == 'member_expression':
        target, prop = function.child_by_field_name('object'), function.child_by_field_name('property')
        text = lambda n: data[n.start_byte:n.end_byte].decode(errors='replace') if n is not None else None
        return text(target), text(prop)
    if function.type == 'identifier':
        return data[function.start_byte:function.end_byte].decode(), None
    return None, None


def _call_position(data, node):
    """(line, column) a JavaScript stack frame gives for this call, both 1-based.

    V8 points at the callee's name (`it`, or `test` of `t.test`) and counts
    columns in UTF-16 code units; tree-sitter counts bytes, so the column is
    converted.
    """
    function = node.child_by_field_name('function')
    if function is not None and function.type == 'member_expression':
        function = function.child_by_field_name('property') or function
    target = function or node
    start = data.rfind(b'\n', 0, target.start_byte)+1
    prefix = data[start:target.start_byte].decode(errors='replace')
    return target.start_point[0]+1, len(prefix.encode('utf-16-le'))//2+1


def _arguments(node):
    arguments = node.child_by_field_name('arguments')
    # Comments are named nodes in tree-sitter but are not arguments.
    return [c for c in arguments.children if c.is_named and c.type != 'comment'] if arguments is not None else []


def _title(data, node):
    """(title, pattern) of a test or suite call's first argument.

    A string or template literal gives its decoded text. A template with a
    substitution also gives a regular expression for that one title in which
    each substitution matches any text, line terminators included, since only
    the run knows its value. Any other
    expression keeps its source text and has no pattern.
    """
    arguments = _arguments(node)
    first = arguments[0] if arguments else None
    value = string_value(data, first)
    if value is None:
        return (data[first.start_byte:first.end_byte].decode(errors='replace') if first is not None else ''), None
    if first.type != 'template_string' or not any(c.type == 'template_substitution' for c in first.children):
        return value, None
    pattern, literal = [], []
    for child in first.children:
        text = data[child.start_byte:child.end_byte].decode(errors='replace')
        if child.type == 'escape_sequence':
            literal.append(unescape(text))
        elif child.type == 'string_fragment':
            literal.append(text)
        elif child.type == 'template_substitution':
            pattern += [re.escape(pair_surrogates(''.join(literal))), r'[\s\S]*']
            literal = []
    pattern.append(re.escape(pair_surrogates(''.join(literal))))
    return value, ''.join(pattern)


def test_paths(text, runner='mocha'):
    """Every test a run of the file can report, outermost title first, in source order.

    Each entry is {'titles': [...], 'patterns': [...], 'line': n, 'column': m},
    one pattern (or None) per title as `_title` gives it, and the position the
    harness reports for the test's declaration.

    mocha: an `it`, `test` or `specify` call inside `describe`, `context` or
    `suite` calls. A test without a function is pending and a `.skip` test,
    or any test in a `.skip`, `xdescribe` or `xcontext` suite, does not run:
    neither is reported, so neither is counted.

    tap: a `test(...)` or `<t>.test(...)` call with a function that creates no
    subtest of its own, under the titles of the test calls around it. Only
    such leaves are reported by the harness.
    """
    data, root = parse(text)
    def kind(node):
        if node.type != 'call_expression':
            return None
        name, prop = _call(data, node)
        if runner == 'tap':
            return 'test' if (name == 'test' and prop is None) or prop == 'test' else None
        if name in TEST_CALLS:
            return 'test' if prop in (None, 'only') else 'skipped'
        if name in SUITE_CALLS:
            return 'suite' if prop in (None, 'only') else 'skipped-suite' if prop == 'skip' else None
        if name in ('xdescribe', 'xcontext') and prop is None:
            return 'skipped-suite'
        return None
    found = []
    for node in walk(root):
        if kind(node) != 'test' or len(_arguments(node)) < 2:
            continue
        if runner == 'tap' and any(kind(inner) == 'test' for argument in _arguments(node) for inner in walk(argument)):
            continue  # a parent test: the harness reports its subtests
        path, skipped, parent = [_title(data, node)], False, node.parent
        while parent is not None:
            outer = kind(parent)
            if outer == 'skipped-suite':
                skipped = True
            elif outer == ('test' if runner == 'tap' else 'suite'):
                path.insert(0, _title(data, parent))
            parent = parent.parent
        if not skipped:
            line, column = _call_position(data, node)
            found.append(dict(titles=[t for t, _ in path], patterns=[p for _, p in path], line=line, column=column))
    return found


def title_paths(text, runner='mocha'):
    """Title path of every counted test (see `test_paths`)."""
    return [entry['titles'] for entry in test_paths(text, runner)]


def suite_body(text):
    """Byte offset just before the closing brace of the first top-level describe callback."""
    data, root = parse(text)
    for node in walk(root):
        if node.type == 'call_expression' and _callee(data, node) in SUITE_CALLS:
            arguments = node.child_by_field_name('arguments')
            for child in (arguments.children if arguments is not None else []):
                if child.type in ('function_expression', 'arrow_function', 'function'):
                    body = child.child_by_field_name('body')
                    if body is not None and body.type == 'statement_block':
                        return body.end_byte-1
    return None


def remove(text, spans):
    data = text.encode()
    for start, end in sorted(spans, reverse=True):
        # Remove the whole lines the statement occupies.
        line_start = data.rfind(b'\n', 0, start)+1
        line_end = data.find(b'\n', end)
        line_end = len(data) if line_end < 0 else line_end+1
        data = data[:line_start]+data[line_end:]
    return data.decode()


def insert_tests(framework, generated):
    """KTester's integration step: add the generated file's tests to the framework's suite.

    Tests whose title already exists are skipped. Top-level statements of the
    generated file other than suites and tests (requires, helpers) that the
    framework lacks are added before its suite. Returns (text, added titles).
    """
    gdata, groot = parse(generated)
    present = {t['title'] for t in tests(framework)}
    blocks, added = [], []
    for t in tests(generated):
        if t['title'] in present:
            continue
        present.add(t['title'])
        blocks.append(gdata[t['start']:t['end']].decode())
        added.append(t['title'])
    prelude = []
    fdata = framework.encode()
    for node in groot.children:
        if node.type == 'comment':
            continue
        if node.type == 'expression_statement':
            call = node.children[0] if node.children else None
            if call is not None and call.type == 'call_expression' and _callee(gdata, call) in (*SUITE_CALLS, *TEST_CALLS, 'before', 'after', 'beforeEach', 'afterEach'):
                continue
        snippet = gdata[node.start_byte:node.end_byte].decode()
        if snippet.encode() not in fdata:
            prelude.append(snippet)
    position = suite_body(framework)
    text = framework
    if blocks:
        if position is None:
            text = framework.rstrip()+'\n\n'+'\n\n'.join(blocks)+'\n'
        else:
            data = framework.encode()
            insert = ('\n' + '\n\n'.join('    '+b.replace('\n', '\n    ') for b in blocks) + '\n').encode()
            text = (data[:position]+insert+data[position:]).decode()
    if prelude:
        data, root = parse(text)
        suite = next((n for n in root.children if n.type == 'expression_statement' and n.children
                      and n.children[0].type == 'call_expression' and _callee(data, n.children[0]) in SUITE_CALLS), None)
        at = suite.start_byte if suite is not None else len(data)
        text = (data[:at]+('\n'.join(prelude)+'\n\n').encode()+data[at:]).decode()
    return text, added


def require_declarations(text):
    """Declarations that bind a `require('<string>')` call.

    [{'spec', 'start', 'end' (byte span of the require call), 'binding':
    'identifier' | 'pattern' | 'member', 'name' (identifier binding)}].
    Only real call expressions are found, never text inside strings or comments.
    """
    data, root = parse(text)
    found = []
    for node in walk(root):
        if node.type != 'variable_declarator':
            continue
        target, value = node.child_by_field_name('name'), node.child_by_field_name('value')
        if target is None or value is None:
            continue
        binding, call = None, None
        if value.type == 'call_expression':
            binding, call = ('identifier' if target.type == 'identifier' else 'pattern'), value
        elif value.type == 'member_expression' and value.child_by_field_name('object') is not None \
                and value.child_by_field_name('object').type == 'call_expression':
            binding, call = 'member', value.child_by_field_name('object')
        if call is None:
            continue
        function, arguments = call.child_by_field_name('function'), call.child_by_field_name('arguments')
        if function is None or function.type != 'identifier' or data[function.start_byte:function.end_byte] != b'require':
            continue
        args = [c for c in (arguments.named_children if arguments is not None else []) if c.type != 'comment']
        if len(args) != 1 or args[0].type != 'string':
            continue
        found.append(dict(spec=string_value(data, args[0]), start=call.start_byte, end=call.end_byte, binding=binding,
                          name=data[target.start_byte:target.end_byte].decode() if target.type == 'identifier' else None))
    return found


def identifier_uses(text, name):
    """How an identifier is used: {'called': n, 'member': n, 'other': n} (its declarations excluded)."""
    data, root = parse(text)
    uses = dict(called=0, member=0, other=0)
    for node in walk(root):
        if node.type != 'identifier' or data[node.start_byte:node.end_byte].decode() != name:
            continue
        parent = node.parent
        if parent is None:
            continue
        if parent.type == 'variable_declarator' and parent.child_by_field_name('name') == node:
            continue
        if parent.type == 'call_expression' and parent.child_by_field_name('function') == node:
            uses['called'] += 1
        elif parent.type == 'member_expression' and parent.child_by_field_name('object') == node:
            uses['member'] += 1
        else:
            uses['other'] += 1
    return uses
