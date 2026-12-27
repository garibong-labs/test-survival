"""Developer populations; class-name matching follows the archived rule."""


def ran(row):
    """Whether the build ran the method at t in some baseline run, passing or not.

    Every such method is frozen and runs at t in survive: one that does not
    pass there is counted at t and not followed after it. Skipped (disabled)
    and absent methods did not run and stay out.
    """
    runs = [v for k, v in row.items() if k.startswith('run') and k[3:].isdigit()]
    return any(set(str(v).split(',')) - {'absent', 'skipped', ''} for v in runs)


def identity(row):
    return {k: row[k] for k in ('class', 'method', 'kind', 'file', 'declaring_class', 'declaring_file') if row.get(k)}


def unmapped_note(count):
    return (f'{count} unmapped baseline cases excluded from all Dev denominators '
            '(dev.unmapped: exclude); see dev/dev-unmapped-excluded.csv.') if count else ''


def denominator(methods, mode, scope, production_names):
    if mode not in ['project','scope-targeted']:
        raise ValueError('Use per-method coverage observations for coverage-scoped denominators')
    def targeted(cls):
        pkg, _, simple = cls.rpartition('.')
        for selected in scope:
            cp, _, name = selected['class'].rpartition('.')
            if pkg != cp or not simple.startswith(name) or not simple.endswith('Test'):
                continue
            suffix = simple[len(name):-4]
            if not suffix or suffix not in production_names:
                return True
        return False
    return [identity(r) for r in methods
            if ran(r) and (mode=='project' or targeted(r['class']))]


def coverage_scoped(methods, coverage):
    observations={(r['class'],r['method']):r for r in coverage}
    if len(observations)!=len(coverage):
        raise ValueError('Duplicate per-method coverage observation')
    kept,excluded=[],[]
    for row in methods:
        if not ran(row):continue
        method=identity(row)
        observation=observations.get((row['class'],row['method']))
        if observation is None:raise ValueError('Missing per-method coverage observation')
        count=int(observation['scope_lines_covered']);status=observation['status']
        # A method that fails alone at t still enters when it reached a scope
        # line; survive counts it at t and does not follow it after.
        if count>0:kept.append(method)
        else:excluded.append({**method,'status':status,'scope_lines_covered':count,'reason':'no-scope-line-covered'})
    return kept,excluded


def validate_derived_subsets(groups, denominators):
    for group in groups:
        source=group.get('derive_from')
        if source is None:continue
        parent={(r['class'],r['method']) for r in denominators[source]}
        child={(r['class'],r['method']) for r in denominators[group['name']]}
        if not child<=parent:
            raise ValueError('dev.groups.'+group['name']+'.derive_from: denominator must be a subset of '+source)


def derive_record(source, group, denominator):
    from copy import deepcopy
    wanted={r['id'] for r in denominator}
    if source['status']=='skipped-untouched':
        return {**source,'group':group,'derived_from':source['group']}
    available={r['id'] for r in source['methods']}
    if not wanted<=available:raise ValueError('Derived denominator is absent from source raw methods')
    result=deepcopy(source)
    result.update(group=group,derived_from=source['group'],requested_ids=[r['id'] for r in denominator],
                  methods=[m for m in result['methods'] if m['id'] in wanted])
    result['files']=[{**part,'methods':[m for m in part['methods'] if m['id'] in wanted]}
                     for part in result['files'] if any(m['id'] in wanted for m in part['methods'])]
    return result



def frozen_method(row):
    file=row.get('file') or 'dev/src-test-t/java/'+row['class'].split('$',1)[0].replace('.','/')+'.java'
    return {**row,'file':file,'id':'|'.join([file,row['class'],row['method']])}


def denominator_file(group, index):
    return 'dev/dev-denominator.csv' if index==0 else 'dev/'+group['name']+'-denominator.csv'
