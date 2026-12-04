import json
import yaml
from test_survival.dashboard.build import build,per_group,testpilot_ss as read_testpilot


def test_legacy_column_mapping_and_coverage(tmp_path):
    p=tmp_path/'project/experiments/old';(p/'results').mkdir(parents=True)
    (p/'results/llm-survival.csv').write_text('index,sha,alive_count\n0,abc,10\n1,def,4\n')
    (p/'results/changed-lines.csv').write_text('all_executable_changed_lines,all_llm_covered\n5,3\n10,5\n')
    result=per_group(p)
    assert result['denominators']=={'llm':10}
    assert result['coverage']['llm']=={'covered':8,'executable':15}


def test_self_contained_safe_embedded_data(tmp_path):
    p=tmp_path/'project/experiments/test';(p/'results').mkdir(parents=True)
    (p/'results/survival-by-commit.csv').write_text('n,sha7,tags,llm_cum,dev_cum_subtests\n0,abc,v1,10,20\n1,def,,5,15\n')
    config=tmp_path/'experiments.yaml'
    config.write_text(yaml.safe_dump({'experiments':[{'path':str(p),'title':'</script><script>bad</script>','layout':'testpilot-ss'}]}))
    build(config,tmp_path/'out')
    html=(tmp_path/'out/index.html').read_text()
    assert '</script><script>bad' not in html
    assert '\\u003c/script' in html
    assert read_testpilot(p)['coverage']=={'dev':None,'llm':None}
    assert 'src="http' not in html and 'href="http' not in html


def test_dashboard_expands_home_paths_before_resolving_relative_paths(tmp_path, monkeypatch):
    import os.path
    from test_survival.dashboard.build import READERS
    config = tmp_path/'experiments.yaml'
    config.write_text(yaml.safe_dump({'experiments': [{'path': '~/project/experiments/test', 'layout': 'unified'}]}))
    original_expand = os.path.expanduser
    monkeypatch.setattr(os.path, 'expanduser', lambda path: str(tmp_path) if path == '~' else str(tmp_path/path[2:]) if path.startswith('~/') else original_expand(path))
    seen = []
    def reader(path):
        seen.append(path)
        return {'project': 'portable'}
    monkeypatch.setitem(READERS, 'unified', reader)
    build('~/experiments.yaml', '~/out')
    assert seen == [tmp_path/'project/experiments/test']
    assert (tmp_path/'out/index.html').exists()


def test_dashboard_reports_unresolvable_home_paths(tmp_path, monkeypatch):
    import pytest
    from pathlib import Path
    from test_survival.config import ConfigError
    original = Path.expanduser
    def expand(path):
        if str(path).startswith('~'):
            raise RuntimeError('Could not determine home directory.')
        return original(path)
    monkeypatch.setattr(Path, 'expanduser', expand)
    with pytest.raises(ConfigError, match='experiments path: cannot expand'):
        build('~unresolvable/experiments.yaml', tmp_path/'out')
    with pytest.raises(ConfigError, match='dashboard output: cannot expand'):
        build(tmp_path/'experiments.yaml', '~unresolvable/out')
    config = tmp_path/'experiments.yaml'
    config.write_text(yaml.safe_dump({'experiments': [{'path': '~unresolvable/project', 'layout': 'unified'}]}))
    with pytest.raises(ConfigError, match=r'experiments\[0\].path: cannot expand'):
        build(config, tmp_path/'out')


def test_dashboard_names_the_metric_of_each_experiment(tmp_path):
    """`<group>_alive` is the passing count under the per-commit rule and the
    never-failed count in files of the removed cumulative rule."""
    from test_survival.dashboard.build import unified
    paths={}
    for name,extra in [('new',',dev_broken,dev_recovered,dev_never_failed'),('old',',dev_lost')]:
        p=tmp_path/f'project/experiments/{name}';(p/'results').mkdir(parents=True);paths[name]=p
        values={'new':[',0,0,2',',1,0,1',',0,1,1'],'old':[',0',',1',',0']}[name]
        alive={'new':[2,1,2],'old':[2,1,1]}[name]
        (p/'results/survival.csv').write_text(f'index,sha,dev_alive{extra}\n'+''.join(f'{i},s{i},{alive[i]}{values[i]}\n' for i in range(3)))
        (p/'results/denominators.json').write_text(json.dumps({'dev':2}))
    assert unified(paths['new'])['rule']=='per-commit' and unified(paths['old'])['rule']=='cumulative'
    assert per_group_rule(tmp_path)=='cumulative'
    config=tmp_path/'experiments.yaml'
    config.write_text(yaml.safe_dump({'experiments':[{'path':str(p),'title':n,'layout':'unified'} for n,p in paths.items()]}))
    build(config,tmp_path/'out')
    html=(tmp_path/'out/index.html').read_text()
    data=json.loads(html.split('<script id="data" type="application/json">')[1].split('</script>')[0])
    assert [e['rule'] for e in data]==['per-commit','cumulative']
    assert 'Final survivors' not in html and 'Passing at the last evaluated commit' in html and 'Never failed up to the last evaluated commit' in html


def per_group_rule(tmp_path):
    p=tmp_path/'legacy/experiments/old';(p/'results').mkdir(parents=True)
    (p/'results/llm-survival.csv').write_text('index,sha,alive_count\n0,abc,10\n1,def,4\n')
    return per_group(p)['rule']
