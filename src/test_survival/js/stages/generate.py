"""generate for JavaScript: rounds of generation, each counted by parsing; then the populations are fixed."""
from datetime import datetime, timezone
import shutil

from ...config import legacy_stage_hash, stage_hash
from ...io import read_csv, read_json, write_json
from ...pipeline import log
from ...rules.stop import decision
from ...tool_source import verify as verify_tools
from ..generators.ktester import KTesterJavaScript
from ..generators.ouedraogo import OuedraogoJavaScript
from ..generators.testpilot import TestPilotJavaScript
from .population import count_round, freeze, generated

IMPLEMENTATIONS = {'ktester': KTesterJavaScript, 'ouedraogo': OuedraogoJavaScript, 'testpilot': TestPilotJavaScript}


def run(exp, config, group=None, force=False):
    ndev = len(read_csv(exp/'dev/dev-denominator.csv'))
    saved = read_json(exp/'state/generate.json', {})
    stage_current = saved.get('status') == 'completed' and saved.get('config_hash') == stage_hash(config, 'generate')
    summaries = []
    for g in config['generators']:
        if group and group != g['name']:
            continue
        if force:
            # A source error must leave the active rounds where they are.
            verify_tools(exp, config, g['name'])
            source = exp/'generated'/g['name']
            if source.exists():
                archive = exp/'work/generation-history'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')/g['name']
                archive.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(source, archive)
        digest = stage_hash(config, 'generate', g['name'])
        path = exp/'generated'/g['name']/'rounds.json'
        old = read_json(path, {})
        trusted = stage_current or saved.get('group_hashes', {}).get(g['name']) == digest
        if (trusted or old.get('config_hash') in (digest, legacy_stage_hash(config, 'generate', g['name']))) and old.get('stopped'):
            summaries.append(g['name']+': already generated')
            continue
        if not force:
            verify_tools(exp, config, g['name'])
        history, entries, kept, round_no = [], [], [], 1
        while True:
            result = IMPLEMENTATIONS[g['method']](exp, config, g).generate(round_no)
            label = f'round{round_no}'
            directory = exp/'generated'/g['name']/label
            kept, funnel = count_round(exp, config, g, directory, kept, files=result.files)
            history.append(funnel['files_with_tests'])
            action = decision(g['rounds'], round_no, history, len(kept), ndev)
            entries.append(dict(round=round_no, directory=label, funnel=funnel, model_calls=len(result.calls)))
            write_json(path, dict(config_hash=digest, rounds=entries, stopped=action if action != 'next' else None))
            log(exp, f'generate: {g["name"]} {label}: {funnel["files_with_tests"]}/{funnel["files"]} files with tests; {len(kept)} tests counted; {action}', config)
            if action == 'next':
                round_no += 1
            else:
                break
        summaries.append(g['name']+': '+action)
    # A group-only run leaves the populations to the run that generates the last group.
    summaries.append(freeze(exp, config) if generated(exp, config) else 'populations fixed once every group is generated')
    return '; '.join(summaries)
