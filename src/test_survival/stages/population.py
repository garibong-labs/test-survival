"""Generated populations: every generated test, counted by parsing at the end of generate.

Nothing here compiles or runs a test. A file the JDK parser reads contributes
its test methods (the same inventory the developer tests use); a file it cannot
read contributes the methods a text pattern finds after `@Test`-style
annotations; a file where neither finds a test is uncountable and listed in the
round's funnel. Survive judges every counted method from t (index 0), so a test
that does not compile, run or pass there counts as broken at #0.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re

from ..adapters.java_maven import JavaMavenAdapter
from ..importer import rounds
from ..config import canonical_hash
from ..io import atomic_text, read_csv, read_json, write_csv, write_json
from ..pipeline import log
from ..rules.matching import subsample
from ..rules.dev_denominator import frozen_method, denominator_file, validate_derived_subsets, unmapped_note

FIELDS = ['file', 'class', 'method', 'kind', 'body_hash', 'round', 'technique']
# Part of a round record's key: a change to how files are counted recounts them.
COUNT_VERSION = 1
ANNOTATION = re.compile(r'@(?:[\w.]+\.)?(Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b')
ARGUMENTS = r'(?:\s*\([^()]*(?:\([^()]*\)[^()]*)*\))?'
SIGNATURE = re.compile(ARGUMENTS+r'\s*(?:@[\w.]+'+ARGUMENTS+r'\s*)*'
                       r'(?:(?:public|protected|private|static|final|synchronized|abstract|default)\s+)*'
                       r'(?:<[^>]*>\s*)?[\w.$<>\[\],?\s]+?\s+(\w+)\s*\(')
KINDS = {'Test': 'plain', 'ParameterizedTest': 'parameterized', 'RepeatedTest': 'test-template',
         'TestTemplate': 'test-template', 'TestFactory': 'test-factory'}


def normalize_funnel(funnel):
    """Read old three-run screening funnels without rewriting their source artifacts."""
    if funnel is None:
        return None
    if 'stable_3_of_3' in funnel:
        return {'stable_runs':3, 'stable_passed':funnel['stable_3_of_3'], **funnel}
    return dict(funnel)


def round_sources(group, directory):
    if group['method'] == 'ktester':
        trees = sorted(directory.glob('*/test_classes'))
        return trees[0] if trees else directory/'sources', (sorted(trees[0].glob('*.java')) if trees else sorted((directory/'sources').rglob('*.java')))
    return directory/'sources', sorted((directory/'sources').rglob('*.java'))


def body(text, start, limit):
    """The method body without whitespace, as SourceInventory hashes it; up to `limit` when unbalanced."""
    opening = text.find('{', start, limit)
    if opening < 0:
        return re.sub(r'\s', '', text[start:limit], flags=re.ASCII)
    depth = 0
    for position in range(opening, limit):
        depth += {'{': 1, '}': -1}.get(text[position], 0)
        if depth == 0:
            return re.sub(r'\s', '', text[opening+1:position], flags=re.ASCII)
    return re.sub(r'\s', '', text[opening+1:limit], flags=re.ASCII)


def pattern_methods(text):
    """Test methods of a file the parser cannot read: names after test annotations."""
    package = re.search(r'^\s*package\s+([\w.]+)\s*;', text, re.M)
    top = re.search(r'\b(?:class|interface|enum|record)\s+(\w+)', text)
    found = []
    for match in ANNOTATION.finditer(text):
        signature = SIGNATURE.match(text, match.end())
        if signature is None:
            continue
        found.append((match.start(), signature.end(), signature.group(1), KINDS[match.group(1)]))
    methods = []
    for number, (start, after, name, kind) in enumerate(found):
        limit = found[number+1][0] if number+1 < len(found) else len(text)
        methods.append(dict(name=name, kind=kind, body_hash=hashlib.sha256(body(text, after, limit).encode()).hexdigest()))
    cls = top.group(1) if top else None
    return (f'{package.group(1)}.{cls}' if package and cls else cls), methods


class Counter:
    def __init__(self, exp, config):
        self.exp, self.config = exp, config
        self.adapter = JavaMavenAdapter(exp, config)
        self.framework = self.adapter.test_framework()

    def relative(self, path):
        return path.removeprefix(self.adapter.runner.path(self.exp)+'/')

    def inventory(self, root, output):
        """Parse a file or folder in one JVM; None when the parser rejects any file."""
        run = self.adapter.runner.execute(['java', '-Xmx'+self.config['runner']['jvm']['launcher'], str(self.adapter.helpers/'SourceInventory.java'),
                                           str(root), self.framework], self.adapter.folder(0), output, self.config['runner']['timeouts']['compile'])
        if run['exit_code']:
            return None
        methods = {}
        current = None
        for line in Path(output).read_text().splitlines():
            parts = line.split('\t')
            if parts[0] == 'C':
                current = self.relative(parts[5])
                methods.setdefault(current, [])
            elif parts[0] == 'M' and parts[3]:
                _, cls, name, kind, _, _, _, _, body_hash = parts
                methods[current].append(dict(cls=cls, name=name, kind=kind, body_hash=body_hash))
        return methods

    def count(self, root, sources, work):
        """Per-file records of `sources` under `root`: counted_by is parse, pattern or none."""
        files = [str(p.relative_to(self.exp)) for p in sources]
        parsed = self.inventory(root, work/'inventory.tsv') if sources else {}
        if parsed is None:
            def one(pair):
                number, path = pair
                return self.inventory(path, work/f'{number}.tsv')
            with ThreadPoolExecutor(max_workers=self.config['runner']['workers']['build']) as pool:
                results = list(pool.map(one, enumerate(sources)))
            parsed = {}
            for name, result in zip(files, results):
                if result is not None:
                    parsed.update(result)
                    parsed.setdefault(name, [])
        records = []
        for path, name in zip(sources, files):
            if name in parsed:
                rows = [dict(cls=m['cls'], method=m['name'], kind=m['kind'], body_hash=m['body_hash']) for m in parsed[name]]
                records.append(dict(file=name, counted_by='parse', methods=rows))
                continue
            cls, found = pattern_methods(path.read_text(errors='replace'))
            cls = cls or path.stem
            rows = [dict(cls=cls, method=m['name'], kind=m['kind'], body_hash=m['body_hash']) for m in found]
            records.append(dict(file=name, counted_by='pattern' if rows else 'none', methods=rows))
        return records


def technique_of(group, file, directory):
    return 'KTester' if group['method'] == 'ktester' else Path(file).parent.name


def count_round(exp, config, group, directory, prior=()):
    """Count a round's generated tests and add the new bodies to `prior`; return (kept, funnel)."""
    root, sources = round_sources(group, directory)
    key = canonical_hash(dict(version=COUNT_VERSION, framework=JavaMavenAdapter(exp, config).test_framework(),
                              files=[(str(p.relative_to(exp)), hashlib.sha256(p.read_bytes()).hexdigest()) for p in sources]))
    path = directory/'population.json'
    saved = read_json(path, {})
    if saved.get('input_sha256') == key:
        records = saved['files']
    else:
        work = exp/'work/population'/group['name']/directory.name
        work.mkdir(parents=True, exist_ok=True)
        records = Counter(exp, config).count(root, sources, work)
        write_json(path, dict(input_sha256=key, files=records))
        log(exp, f'generate: {group["name"]} {directory.name} counted {len(sources)} files', config)
    bodies = {}
    if group['method'] == 'testpilot':
        # TestPilot candidates differ by comments only when retried; one copy counts.
        from ..generators.testpilot_native import comment_free_bodies
        for record in records:
            hashes = {m['body_hash'] for m in record['methods']}
            if record['counted_by'] == 'parse' and hashes:
                bodies[record['file']] = comment_free_bodies((exp/record['file']).read_text(), hashes)
    seen = {r.get('dedup_hash', r['body_hash']) for r in prior}
    kept = list(prior); counted = duplicate = 0
    rows = []
    for record in records:
        for m in record['methods']:
            row = dict(file=record['file'], **{'class': m['cls']}, method=m['method'], kind=m['kind'],
                       id='|'.join([record['file'], m['cls'], m['method']]), body_hash=m['body_hash'],
                       round=directory.name, technique=technique_of(group, record['file'], directory),
                       counted_by=record['counted_by'])
            if group['method'] == 'testpilot':
                row['dedup_hash'] = bodies.get(record['file'], {}).get(m['body_hash'], m['body_hash'])
            counted += 1
            body = row.get('dedup_hash', row['body_hash'])
            row['duplicate'] = body in seen
            rows.append(row)
            if row['duplicate']:
                duplicate += 1
                continue
            seen.add(body); kept.append({k: v for k, v in row.items() if k != 'duplicate'})
    # Overloads sharing a name (works() and works(TestInfo)) share an execution
    # ID: a run selects and reports them by class and method name, so neither
    # verdict can be told apart. Like ambiguous developer overloads, they are
    # audited and left out.
    new = kept[len(prior):]
    names = {}
    for row in new:
        names[row['id']] = names.get(row['id'], 0)+1
    ambiguous = sorted(i for i, n in names.items() if n > 1)
    if ambiguous:
        kept = [*kept[:len(prior)], *(row for row in new if row['id'] not in ambiguous)]
    ndev = len(read_csv(exp/'dev/dev-denominator.csv'))
    excluded = read_json(exp/'results/anchor.json', {}).get('dev_unmapped_excluded', 0)
    by = lambda kind: sum(r['counted_by'] == kind for r in records)
    funnel = dict(group=group['name'], round=directory.name, files=len(records), parsed_files=by('parse'),
                  pattern_files=by('pattern'), uncountable_files=by('none'),
                  files_with_tests=sum(bool(r['methods']) for r in records), methods=counted, duplicates=duplicate,
                  ambiguous_methods=sum(names[i] for i in ambiguous), ambiguous=ambiguous,
                  kept_this_round=len(kept)-len(prior), total_kept=len(kept), developer_denominator=ndev,
                  ratio_to_dev=len(kept)/ndev if ndev else None,
                  uncountable=[r['file'] for r in records if r['counted_by'] == 'none'], per_prompt={})
    if group['method'] == 'ktester':
        post = read_json(directory/'run.json', {}).get('post_process')
        if post is not None:
            funnel['post_process'] = post
    funnel.update(dev_unmapped_excluded=excluded, notes=[unmapped_note(excluded)] if excluded else [])
    techniques = ['KTester'] if group['method'] == 'ktester' else ['ZSL', 'FSL', 'CoT', 'ToT', 'GToT']
    if group['method'] == 'testpilot':
        techniques = sorted({r['technique'] for r in read_json(directory/'generation.json', [])}
                            | {Path(r['file']).parent.name for r in records})
    for tech in techniques:
        selected = [r for r in records if group['method'] == 'ktester' or Path(r['file']).parent.name == tech]
        mine = [r for r in rows if r['technique'] == tech]
        funnel['per_prompt'][tech] = dict(files=len(selected), files_with_tests=sum(bool(r['methods']) for r in selected),
                                          methods=len(mine), duplicates=sum(r['duplicate'] for r in mine),
                                          ambiguous=sum(not r['duplicate'] and r['id'] in ambiguous for r in mine),
                                          kept=sum(not r['duplicate'] and r['id'] not in ambiguous for r in mine))
    write_json(directory/'funnel.json', funnel)
    atomic_text(directory/'funnel.md', '# Generation funnel\n\n```json\n'+json.dumps(funnel, indent=2)+'\n```\n')
    return kept, funnel


def freeze(exp, config):
    """Fix every group's denominator: developer groups from scope, generated groups by counting."""
    frozen = {g['name']: [frozen_method(r) for r in read_csv(exp/denominator_file(g, i))] for i, g in enumerate(config['dev']['groups'])}
    from ..dev_results import imported_groups
    frozen.update({name: item['frozen'] for name, item in imported_groups(exp, config).items()})
    validate_derived_subsets(config['dev']['groups'], frozen)
    first_dev = config['dev']['groups'][0]['name']
    for g in config['generators']:
        kept = []
        for directory in rounds(exp/'generated'/g['name'], g['rounds']['max']):
            kept, _ = count_round(exp, config, g, directory, kept)
        from .generated_exclusions import apply_exclusions
        kept = apply_exclusions(exp, config, g, kept)
        if config['population']['matching'] == 'subsample-to-dev':
            kept = subsample(kept, len(frozen[first_dev]), g['name'])
        write_csv(exp/f'results/llm-{g["name"]}-denominator.csv', [{k: r[k] for k in FIELDS} for r in kept], FIELDS)
        frozen[g['name']] = [{k: r[k] for k in ['class', 'method', 'kind', 'file', 'id']} for r in kept]
    write_json(exp/'results/frozen-denominators.json', frozen)
    sizes = {g: len(rows) for g, rows in frozen.items()}
    write_json(exp/'results/denominators.json', sizes)
    return 'Frozen denominators: '+', '.join(f'{g}={n}' for g, n in sizes.items())
