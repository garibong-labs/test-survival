import shutil
from datetime import datetime,timezone
from ..config import stage_hash,legacy_stage_hash
from ..generators.ktester_tool import KTesterTool, verified_archives
from ..generators.ouedraogo_native import OuedraogoNative
from ..generators.testpilot_native import TestPilotNative
from ..io import read_csv,read_json,write_json
from ..model.request import bind, check_groups
from ..pipeline import log
from ..rules.stop import decision
from ..tool_source import verify as verify_tools
from .population import count_round, freeze


def run(exp,config,group=None,force=False,population=True):
    """Generate each group's rounds, then fix the populations (a policy pool counts its own)."""
    from ..adapters.java_maven import JavaMavenAdapter
    JavaMavenAdapter(exp,config).setup_runner()
    ndev=len(read_csv(exp/'dev/dev-denominator.csv'))
    saved=read_json(exp/'state/generate.json',{})
    stage_current=saved.get('status')=='completed' and saved.get('config_hash')==stage_hash(config,'generate')
    summaries=[]
    if force or not stage_current:
        # Before this run generates or keeps anything: no group has rounds that were generated with
        # other model.request fields, except those this run generates again from nothing.
        check_groups(exp, config, [g['name'] for g in config['generators'] if force and group in (None, g['name'])])
    for g in config['generators']:
        if group and group!=g['name']:continue
        if force:
            # A source error must leave the active rounds where they are.
            verify_tools(exp,config,g['name'])
            source=exp/'generated'/g['name']
            if source.exists():
                archive=exp/'work/generation-history'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')/g['name']
                archive.parent.mkdir(parents=True,exist_ok=True);shutil.move(source,archive)
                work = exp/'work/ktester'/g['name']
                if g['method'] == 'ktester' and work.exists():
                    work.rename(archive.parent/('worker-'+g['name']))
        digest=stage_hash(config,'generate',g['name'])
        path=exp/'generated'/g['name']/'rounds.json'
        old=read_json(path,{})
        trusted=stage_current or saved.get('group_hashes',{}).get(g['name'])==digest
        verified = g['method'] != 'ktester' or verified_archives(path.parent, g['rounds']['max'])
        if verified and (trusted or old.get('config_hash') in (digest, legacy_stage_hash(config, 'generate', g['name']))) and old.get('stopped'):
            summaries.append(g['name']+': already generated');continue
        if not force:verify_tools(exp,config,g['name'])
        bind(exp, config, g['name'])
        history=[];entries=[];kept=[];round_no=1
        while True:
            implementation = {'ktester': KTesterTool, 'ouedraogo': OuedraogoNative, 'testpilot': TestPilotNative}
            generator = implementation[g['method']](exp, config, g)
            result=generator.generate(round_no)
            label=f'round{round_no}'
            directory=exp/'generated'/g['name']/label
            kept,funnel=count_round(exp,config,g,directory,kept)
            # Rounds that produced no file with a countable test stop the group.
            history.append(funnel['files_with_tests'])
            action=decision(g['rounds'],round_no,history,len(kept),ndev)
            entries.append(dict(round=round_no,directory=label,funnel=funnel,model_calls=len(result.calls)))
            if g['method'] == 'ouedraogo':
                entries[-1]['import_hints'] = g['prompt'].get('import_hints', False)
            write_json(path,dict(config_hash=digest,rounds=entries,stopped=action if action!='next' else None))
            post = funnel.get('post_process')
            repair = f"; post-process {post['visited']}/{post['total']} visited, {post['skipped']} skipped" if post else ''
            log(exp,f'generate: {g["name"]} {label}: {funnel["files_with_tests"]} files with tests; {len(kept)} tests counted{repair}; {action}',config)
            if action=='next':round_no+=1
            else:break
        summaries.append(g['name']+': '+action)
    # Every round is counted again from its saved record, so a population
    # setting change or an imported round needs no generation.
    # A group-only run leaves the populations to the run that generates the last group.
    if population and all((read_json(exp/'generated'/g['name']/'rounds.json') or {}).get('stopped') for g in config['generators']):
        summaries.append(freeze(exp,config))
    elif population:
        summaries.append('populations fixed once every group is generated')
    return '; '.join(summaries)
