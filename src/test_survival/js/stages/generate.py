"""generate for JavaScript: rounds of generation, each counted by parsing; then the populations are fixed."""
from datetime import datetime, timezone
import shutil

from ...config import legacy_stage_hash, stage_hash
from ...io import read_csv, read_json, write_json
from ...model.request import bind, check_groups
from ...pipeline import log
from ...rules.stop import decision
from ...tool_source import verify as verify_tools
from ..generators.ktester import (KTesterJavaScript, other_limit as ktester_other_limit, other_repair as ktester_other_repair,
                                  other_rule as ktester_other_rule)
from ..generators.ouedraogo import OuedraogoJavaScript
from ..generators.testpilot import TestPilotJavaScript, check_runs, check_targets, other_rule
from .population import count_round, freeze, generated_files

IMPLEMENTATIONS = {'ktester': KTesterJavaScript, 'ouedraogo': OuedraogoJavaScript, 'testpilot': TestPilotJavaScript}


def saved_rounds(exp, config, generator, record):
    """What the stop rule saw after a group's last saved round: the files with
    tests of every round, and the tests counted over all rounds."""
    history, kept = [], []
    for entry in record['rounds']:
        directory = exp/'generated'/generator['name']/entry['directory']
        counted = read_json(directory/'population.json')
        if counted is None:
            # A round generated before tests were counted here (see freeze).
            count_round(exp, config, generator, directory, [], files=generated_files(exp, directory))
            counted = read_json(directory/'population.json')
        known = {row['id'] for row in kept}
        kept.extend(row for row in counted['kept'] if row['id'] not in known)
        history.append(counted['funnel']['files_with_tests'])
    return history, kept


def standing_stop(exp, config, generator, record, ndev):
    """The stop of a group's saved rounds as the stop rule decides it now, with
    what the rule saw; 'next' when the saved rounds no longer end generation.

    The group's fingerprint does not cover the number of developer tests, which
    a repeated scope can change, so a stop decided by that number is decided again."""
    history, kept, action = [], [], record['stopped']
    if action == 'dev-matched':
        history, kept = saved_rounds(exp, config, generator, record)
        action = decision(generator['rounds'], len(record['rounds']), history, len(kept), ndev)
    return action, history, kept


def unfinished(exp, config):
    """The generator groups whose saved rounds do not end generation: no stop is
    recorded, or the number of developer tests no longer supports the stop."""
    ndev = len(read_csv(exp/'dev/dev-denominator.csv'))
    names = []
    for g in config['generators']:
        record = read_json(exp/'generated'/g['name']/'rounds.json') or {}
        if not record.get('stopped') or standing_stop(exp, config, g, record, ndev)[0] == 'next':
            names.append(g['name'])
    return names


def run(exp, config, group=None, force=False):
    ndev = len(read_csv(exp/'dev/dev-denominator.csv'))
    saved = read_json(exp/'state/generate.json', {})
    stage_current = saved.get('status') == 'completed' and saved.get('config_hash') == stage_hash(config, 'generate')
    summaries = []
    checked = []

    def retained():
        # Once, before this run makes or fixes anything: the TestPilot and KTester rounds it
        # keeps, of every group and not only the one asked for, chose their targets by the
        # rule of this version, the KTester ones repaired their files by its rule and asked
        # for answers of the length configured now, and the
        # TestPilot ones were made as this configuration makes them (the number of processes,
        # the time limit). A group this run generates again from nothing has no round to keep.
        # The error names a rerun that works: for one group with such a round that group,
        # for several all groups, since generating one again would stop at the next.
        if not checked:
            checked.append(True)
            # Nor is a round kept that was generated with other model.request fields, of any method.
            check_groups(exp, config, [other['name'] for other in config['generators'] if force and group in (None, other['name'])])
            chose, repaired = 'chose its targets by another rule', 'repaired its files by another rule'
            rules = dict(testpilot=[(other_rule, chose)], ktester=[(ktester_other_rule, chose), (ktester_other_repair, repaired),
                                                                      (ktester_other_limit, 'was generated with another params.max_tokens')])
            ruled = [other for other in config['generators'] if other['method'] in rules]

            def unkept(other):
                if any(rule(exp, other) for rule, _ in rules[other['method']]):
                    return True
                try:
                    if other['method'] == 'testpilot':
                        check_runs(exp, config, other)
                except RuntimeError:
                    return True
                return False

            old = [other['name'] for other in ruled if unkept(other)]
            for other in ruled:
                if not (force and group in (None, other['name'])):
                    for rule, did in rules[other['method']]:
                        check_targets(exp, other, old, rule, did)
                    if other['method'] == 'testpilot':
                        check_runs(exp, config, other, old)

    # A generate stage that is complete keeps its rounds as they are, unless this run adds to them.
    if force or not stage_current:
        retained()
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
        history, entries, kept, round_no = [], [], [], 1
        if (trusted or old.get('config_hash') in (digest, legacy_stage_hash(config, 'generate', g['name']))) and old.get('stopped'):
            # The rounds already generated stay, also when generation continues.
            action, history, kept = standing_stop(exp, config, g, old, ndev)
            if action != 'next':
                if action != old['stopped']:
                    write_json(path, dict(old, stopped=action))
                summaries.append(g['name']+': already generated')
                continue
            entries, round_no = list(old['rounds']), len(old['rounds'])+1
            log(exp, f'generate: {g["name"]}: {len(kept)} tests counted no longer match {ndev} developer tests; '
                     f'continuing with round{round_no}', config)
        if not force:
            verify_tools(exp, config, g['name'])
        retained()
        bind(exp, config, g['name'])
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
    # A group-only run leaves the populations to the run that generates the last
    # group, and does not generate for the groups it was not asked for.
    waiting = unfinished(exp, config)
    summaries.append('populations fixed once every group is generated (not yet: '+', '.join(waiting)+')' if waiting else freeze(exp, config))
    return '; '.join(summaries)
