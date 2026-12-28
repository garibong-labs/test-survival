"""Import archived generated sources or a developer baseline with file provenance."""
import hashlib
from pathlib import Path
import re
import shutil

from .config import load, stage_hash, canonical_hash, UniqueLoader
from .display import load_display_settings
import yaml
from .io import now, read_json, write_json
from .model.request import BOUND, begun, bound, request_options
from .pipeline import PipelineError, invalidate, log, run_lock


def round_key(path):
    match=re.fullmatch(r'round(\d+)(?:-retry(\d*))?',path.name)
    return (int(match[1]),int(match[2] or (1 if '-retry' in path.name else 0))) if match else (10**9,0)


def rounds(group_dir, maximum=None):
    """List active archives without deleting evidence above the configured cap."""
    return sorted((p for p in group_dir.glob('round*') if p.is_dir() and re.fullmatch(r'round\d+(?:-retry\d*)?',p.name)
                   and (maximum is None or round_key(p)[0] <= maximum)),key=round_key)


def import_experiment(exp, source, what, *, display=None):
    display = display or load_display_settings()
    exp,source=Path(exp).resolve(),Path(source).resolve()
    if exp==source or exp.is_relative_to(source) or source.is_relative_to(exp):
        raise PipelineError('Import source and destination must be separate experiment folders')
    config=load(exp)
    selections=what.split(',')
    if not selections or set(selections)-{'generated','dev-baseline','dev-results'}:
        raise PipelineError('--what: allowed values: generated,dev-baseline,dev-results')
    with run_lock(exp):
        imports=read_json(exp/'state/import.json',{})
        for selection in selections:
            if selection == 'dev-results':
                from .dev_results import import_results
                imports[selection] = import_results(exp, source, config)
                write_json(exp/'state/import.json', imports)
                log(exp, f'import dev-results: copied {len(imports[selection]["files"])} files from {source}', display=display)
                continue
            copied={}
            def copy(src,dst):
                if not src.is_file():
                    raise FileNotFoundError(src)
                dst.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(src,dst)
                copied[str(dst.relative_to(exp))]=hashlib.sha256(dst.read_bytes()).hexdigest()
            if selection=='generated':
                # Archived source YAML may use removed options; only group names
                # identify importable directories. Never execute that configuration.
                source_config=yaml.load((source/'experiment.yaml').read_text(),Loader=UniqueLoader) if (source/'experiment.yaml').exists() else None
                names={g['name'] for g in source_config['generators']} if source_config else {p.name for p in (source/'generated').iterdir() if p.is_dir()}
                from .rules.ktester_round import reusable_round
                for g in config['generators']:
                    if g['method'] == 'ktester' and g['name'] in names:
                        for directory in rounds(source/'generated'/g['name'], g['rounds']['max']):
                            if not reusable_round(directory, read_json(directory/'run.json', {})):
                                raise PipelineError(f'Cannot import an unverified KTester post-process: {directory}. Generate this group again.')
                # The imported rounds get the hash of this configuration, so they are rounds generated with its
                # model.request fields (model/request.py; a group that says none was generated with none), and
                # they are not laid over rounds of other fields. Every group is looked at before a file is copied.
                fields=request_options(config['model'])
                for g in config['generators']:
                    name=g['name']
                    if name not in names:
                        continue
                    made=bound(source,name)
                    if made!=fields:
                        raise PipelineError(f'Cannot import generated/{name}: its rounds were generated with other model.request fields than '
                                            f'this experiment configures ({source/"generated"/name/BOUND} says which; without that file, none). '
                                            'Nothing was imported.')
                    if begun(exp,name) and bound(exp,name)!=made:
                        raise PipelineError(f'Cannot import generated/{name} over the rounds this experiment has of that group: they were '
                                            f'generated with other model.request fields ({exp/"generated"/name/BOUND} says which; without '
                                            f'that file, none). Move {exp/"generated"/name} away first. Nothing was imported.')
                imported=[]
                for g in config['generators']:
                    name=g['name']
                    if name not in names:
                        continue
                    src=source/'generated'/name;dest=exp/'generated'/name
                    if not fields:
                        # What a run that stopped before its first round said is not what the imported rounds say.
                        (dest/BOUND).unlink(missing_ok=True)
                    for f in sorted(src.rglob('*')):
                        if f.is_file():
                            copy(f,dest/f.relative_to(src))
                    entries=[]
                    for ordinal,directory in enumerate(rounds(dest, g['rounds']['max']),1):
                        from .stages.population import normalize_funnel
                        funnel=normalize_funnel(read_json(directory/'funnel.json'))
                        if funnel is None:
                            raise FileNotFoundError(directory/'funnel.json')
                        n,retry=round_key(directory)
                        entries.append(dict(round=ordinal,archived_round=n,archived_retry=retry,directory=directory.name,funnel=funnel,source='imported'))
                    if not entries:
                        raise FileNotFoundError(src/'round*')
                    write_json(dest/'rounds.json',dict(source='imported',source_path=str(src),config_hash=stage_hash(config,'generate',name),rounds=entries,stopped='imported'))
                    imported.append(name)
                # The generate stage still fixes the populations: the next run
                # counts the imported rounds without generating them again.
                status='pending'
                invalidate(exp,'generate')
                write_json(exp/'state/generate.json',dict(status=status,config_hash=stage_hash(config,'generate'),started=now(),finished=now(),notes='Imported groups: '+', '.join(imported),source_hash=canonical_hash(copied),group_hashes={g['name']:stage_hash(config,'generate',g['name']) for g in config['generators'] if g['name'] in imported}))
            else:
                from .dev_results import UNMAPPED_AUDIT, refresh_unmapped_metadata
                if config['dev'].get('discovery', 'source') == 'build':
                    discovery = read_json(source/'results/dev-build-discovery.json', {})
                    if not discovery.get('complete'):
                        raise PipelineError('dev-baseline: build discovery requires a build-discovered source baseline')
                    for name in ('results/dev-build-discovery.json', 'dev/dev-not-run-by-build.csv', 'dev/build-report-unmapped.csv'):
                        copy(source/name, exp/name)
                for name in ['dev-methods-all.csv','dev-denominator.csv']:
                    copy(source/'dev'/name,exp/'dev'/name)
                if (source/UNMAPPED_AUDIT).exists():
                    copy(source/UNMAPPED_AUDIT,exp/UNMAPPED_AUDIT)
                else:
                    (exp/UNMAPPED_AUDIT).unlink(missing_ok=True)
                refresh_unmapped_metadata(exp)
                invalidate(exp,'prepare')
                prepare=read_json(exp/'state/prepare.json',{})
                prepare['dev_baseline']=dict(status='completed',source_hash=canonical_hash(copied))
                write_json(exp/'state/prepare.json',prepare)
            imports[selection]=dict(source=str(source),files=copied,source_sha256=canonical_hash(copied),imported=now())
            write_json(exp/'state/import.json',imports)
            log(exp,f'import {selection}: copied {len(copied)} files from {source}', display=display)
