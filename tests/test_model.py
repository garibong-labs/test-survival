import json
import pytest
from test_survival.model.openrouter import OpenRouter


class Response:
    status=200
    def __init__(self,value):self.value=value
    def read(self):return json.dumps(self.value).encode()
    def __enter__(self):return self
    def __exit__(self,*args):pass


def test_private_credential_and_resumable_call_ledger(tmp_path,monkeypatch):
    key='fake-credential-for-unit-test'
    monkeypatch.setenv('SURVIVAL_TEST_KEY',key)
    model={'name':'test/model','env_key':'SURVIVAL_TEST_KEY','env_file':str(tmp_path/'missing')}
    calls=[]
    def request(req,timeout):
        calls.append(req)
        assert req.headers['Authorization']=='Bearer '+key
        return Response({'id':'request-1','model':'test/model','choices':[{'message':{'content':'test content'},'finish_reason':'stop'}],'usage':{'completion_tokens':2}})
    monkeypatch.setattr('urllib.request.urlopen',request)
    client=OpenRouter(model);params={'temperature':0.7,'max_tokens':10}
    record,text=client.complete('prompt',params,tmp_path/'call')
    assert record['status']=='ok' and text=='test content'
    assert client.complete('prompt',params,tmp_path/'call')==(record,text)
    assert len(calls)==1
    assert all(key not in p.read_text() for p in (tmp_path/'call').iterdir())
    with pytest.raises(RuntimeError,match='different request'):
        client.complete('different',params,tmp_path/'call')


def test_interrupted_and_credential_echo_are_not_logged(tmp_path,monkeypatch):
    key='fake-private-value'
    monkeypatch.setenv('SURVIVAL_TEST_KEY',key)
    client=OpenRouter({'name':'test/model','env_key':'SURVIVAL_TEST_KEY','env_file':str(tmp_path/'missing')})
    monkeypatch.setattr('urllib.request.urlopen',lambda *a,**k:Response({'choices':[{'message':{'content':key}}]}))
    record,text=client.complete('prompt',{'temperature':0,'max_tokens':10},tmp_path/'echo')
    assert record['status']=='credential-echo' and text==''
    assert all(key not in p.read_text() for p in (tmp_path/'echo').iterdir())
    p=tmp_path/'interrupted';p.mkdir();(p/'request.json').write_text('{}')
    with pytest.raises(RuntimeError,match='unknown outcome'):
        client.complete('prompt',{'temperature':0,'max_tokens':10},p)


@pytest.mark.parametrize('env_file', ['absent', None])
def test_credentials_without_an_env_file_use_only_process_environment(monkeypatch, env_file):
    from test_survival.model.credentials import _read, key_available
    config = {'env_key': 'SURVIVAL_TEST_KEY'}
    if env_file != 'absent':
        config['env_file'] = env_file
    monkeypatch.delenv('SURVIVAL_TEST_KEY', raising=False)
    assert _read(config) is None
    assert not key_available(config)
    monkeypatch.setenv('SURVIVAL_TEST_KEY', 'test-only-key')
    assert _read(config) == 'test-only-key'
    assert key_available(config)


def test_explicit_env_file_and_process_override(tmp_path, monkeypatch):
    from test_survival.model.credentials import _read
    path = tmp_path/'model.env'
    path.write_text('SURVIVAL_TEST_KEY="file-key"\n')
    config = {'env_key': 'SURVIVAL_TEST_KEY', 'env_file': str(path)}
    monkeypatch.delenv('SURVIVAL_TEST_KEY', raising=False)
    assert _read(config) == 'file-key'
    monkeypatch.setenv('SURVIVAL_TEST_KEY', 'process-key')
    assert _read(config) == 'process-key'


@pytest.mark.parametrize('nested', [False, True])
def test_resend_archives_only_interrupted_attempts_and_keeps_index(tmp_path, monkeypatch, nested):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta
    from hashlib import sha256
    from test_survival.io import read_json, write_json
    from test_survival.pipeline import run_session

    model = dict(name='fixture', env_key='TEST_MODEL_KEY')
    params = dict(temperature=0, max_tokens=10)
    monkeypatch.setenv('TEST_MODEL_KEY', 'offline-fake-key')
    requests = []
    def http(request, timeout):
        requests.append(json.loads(request.data)['messages'][0]['content'])
        return Response({'choices': [{'message': {'content': 'again'}}]})
    monkeypatch.setattr('urllib.request.urlopen', http)
    workspace = tmp_path/'results/policy/pools/native/1' if nested else tmp_path
    with run_session(tmp_path, resend_interrupted=True) as run:
        if nested:
            write_json(workspace/'state/run-owner.json', dict(experiment=str(tmp_path), run_id=run['run_id']))
        client = OpenRouter(model, exp=workspace)
        runs = workspace/'generated/native/round1/runs'
        completed = runs/'completed'
        client.complete('saved', params, completed)
        parent = runs/'retried'
        write_json(parent/'request.json', client.request('retry', params))
        write_json(parent/'run.json', dict(status='http-error'))
        (parent/'response.md').write_text('failed')
        preserved = {p:p.read_bytes() for folder in (completed, parent) for p in folder.iterdir()}
        attempts = {runs/'interrupted':'first', parent/'attempt-2':'retry'}
        for path, prompt in attempts.items():
            write_json(path/'request.json', client.request(prompt, params))
            (path/'partial').write_text(prompt)
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(client.complete, prompt, params, path) for path, prompt in attempts.items()]
            for future in futures:
                assert future.result()[1] == 'again'
        client.complete('saved', params, completed)
        assert sorted(requests) == ['first', 'retry', 'saved']
        assert preserved == {p:p.read_bytes() for p in preserved}
        history = read_json(tmp_path/'interrupted-ledgers/index.json')
        assert len(history) == 2
        assert {tmp_path/r['original_path'] for r in history} == set(attempts)
        for entry in history:
            path = tmp_path/entry['original_path']
            archive = tmp_path/entry['new_path']
            assert archive.relative_to(tmp_path).parts[0] == 'interrupted-ledgers'
            assert archive.relative_to(tmp_path).parts[2:] == path.relative_to(tmp_path).parts
            assert datetime.fromisoformat(entry['time']).utcoffset() == timedelta(0)
            assert entry['request_sha256'] == sha256((archive/'request.json').read_bytes()).hexdigest()
            assert (archive/'partial').read_text() == attempts[path]
            assert not (archive/'run.json').exists() and not (path/'partial').exists()
            assert read_json(path/'run.json')['status'] == 'ok'
    with run_session(tmp_path):
        client = OpenRouter(model, exp=tmp_path)
        write_json(tmp_path/'other/request.json', client.request('other', params))
        with pytest.raises(RuntimeError, match='unknown outcome.*--resend-interrupted'):
            client.complete('other', params, tmp_path/'other')
        assert len(requests) == 3


def test_index_write_failure_is_recovered_before_http(tmp_path, monkeypatch):
    from test_survival.io import read_json, write_json
    from test_survival.model import calls
    from test_survival.pipeline import run_session

    model = dict(name='fixture', env_key='TEST_MODEL_KEY')
    params = dict(temperature=0, max_tokens=10)
    ledger = tmp_path/'generated/call'
    monkeypatch.setenv('TEST_MODEL_KEY', 'offline-fake-key')
    write_json(ledger/'request.json', OpenRouter(model).request('same prompt', params))
    index = tmp_path/'interrupted-ledgers/index.json'
    requests = []
    def http(request, timeout):
        assert len(read_json(index)) == 1
        requests.append(request)
        return Response({'choices': [{'message': {'content': 'done'}}]})
    monkeypatch.setattr('urllib.request.urlopen', http)
    def fail_index(path, value):
        if path == index:
            raise OSError('index unavailable')
        write_json(path, value)
    with run_session(tmp_path, resend_interrupted=True), monkeypatch.context() as patch:
        patch.setattr(calls, 'write_json', fail_index)
        with pytest.raises(OSError, match='index unavailable'):
            OpenRouter(model, exp=tmp_path).complete('same prompt', params, ledger)
    assert not requests and not ledger.exists()
    with run_session(tmp_path):
        with pytest.raises(RuntimeError, match='unknown outcome.*--resend-interrupted'):
            OpenRouter(model, exp=tmp_path).complete('same prompt', params, ledger)
    assert not requests and (ledger/'request.json').exists()
    with run_session(tmp_path, resend_interrupted=True):
        OpenRouter(model, exp=tmp_path).complete('same prompt', params, ledger)
    entry, = read_json(index)
    assert (tmp_path/entry['new_path']/'request.json').is_file()
    assert not (tmp_path/'state/interrupted-ledger-move.json').exists()
    assert len(requests) == 1


def test_move_recovery_requires_consistent_experiment_paths(tmp_path):
    from test_survival.model.calls import recover_archive
    from test_survival.io import now, write_json
    write_json(tmp_path/'state/interrupted-ledger-move.json', dict(
        original_path='generated/round1/call', new_path='generated/round2/call', time=now()))
    saved = tmp_path/'generated/round2/call/run.json'
    write_json(saved, {'status': 'ok'})
    with pytest.raises(RuntimeError, match='inconsistent archive path'):
        recover_archive(tmp_path)
    assert saved.is_file()


def test_half_of_a_surrogate_pair_from_parsed_json_is_written_sent_and_saved(tmp_path, monkeypatch):
    # JSON may hold half of a surrogate pair as an escape: a model writes "\ud800" as the input of a case for a
    # function that encodes UTF-8, and a JSON parser hands it on as a character UTF-8 cannot hold.
    from test_survival.io import atomic_text, read_json, well_formed, write_json
    from test_survival.js.generators.ktester import TestCases
    lone = json.loads('"a\\ud800b"')
    with pytest.raises(UnicodeEncodeError):
        lone.encode('utf-8')
    assert well_formed(lone) == 'a\\ud800b' and well_formed('가 \U0001f600 plain') == '가 \U0001f600 plain'
    # A JSON file keeps the value, plain or compressed, and other characters stay as they are.
    value = {'input': [lone, '가', 'back\\slash', '\\'+lone]}
    for name in ('value.json', 'value.json.gz'):
        write_json(tmp_path/name, value)
        assert read_json(tmp_path/name) == value
    assert '가' in (tmp_path/'value.json').read_text(encoding='utf-8')
    atomic_text(tmp_path/'prompt.md', 'call it with '+lone)
    assert (tmp_path/'prompt.md').read_text(encoding='utf-8') == 'call it with a\\ud800b'
    # The cases of a KTester target go into its next prompt as JSON text: the text says the same cases.
    cases = TestCases()
    cases.merge(json.loads('[{"group": "lone surrogate", "cases": [{"input": ["\\ud800"], "expected": "\\ufffd"}]}]'))
    assert json.loads(well_formed(str(cases))) == cases.to_list()
    # A prompt that holds one is sent, hashed and saved as the same text, and a saved call is found again;
    # a reply that holds one comes back as text that can be written.
    key = 'fake-credential-for-unit-test'
    monkeypatch.setenv('SURVIVAL_TEST_KEY', key)
    model = {'name': 'test/model', 'env_key': 'SURVIVAL_TEST_KEY', 'env_file': str(tmp_path/'missing')}
    sent = []

    def request(req, timeout):
        sent.append(json.loads(req.data))
        return Response({'id': 'request-1', 'model': 'test/model', 'usage': {},
                         'choices': [{'message': {'content': 'reply '+lone}, 'finish_reason': 'stop'}]})
    monkeypatch.setattr('urllib.request.urlopen', request)
    client, params = OpenRouter(model), {'temperature': 0.5, 'max_tokens': 10}
    prompt = 'cases:\n'+str(cases)
    record, text = client.complete(prompt, params, tmp_path/'call')
    assert record['status'] == 'ok' and text == 'reply a\\ud800b'
    assert sent[0]['messages'][0]['content'] == well_formed(prompt)
    assert read_json(tmp_path/'call/request.json')['messages'][0]['content'] == well_formed(prompt)
    assert (tmp_path/'call/response.md').read_text(encoding='utf-8') == text
    assert client.complete(prompt, params, tmp_path/'call') == (record, text) and len(sent) == 1


def test_configured_request_fields_are_sent_and_bound_to_the_ledger(tmp_path, monkeypatch):
    from test_survival.config import validate
    monkeypatch.setenv('SURVIVAL_TEST_KEY', 'fake-credential-for-unit-test')
    sent = []
    def request(req, timeout):
        sent.append(json.loads(req.data))
        return Response({'provider': 'P', 'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]})
    monkeypatch.setattr('urllib.request.urlopen', request)
    base = {'name': 'sample', 'project': {'repo': '/project'}, 'anchor': 'v1'}
    model = lambda **more: validate({**base, 'model': {'name': 'test/model', 'env_key': 'SURVIVAL_TEST_KEY', **more}})['model']
    params = {'temperature': 0.7, 'max_tokens': 10}
    # Without the setting the body is the four fields it always was.
    OpenRouter(model()).complete('prompt', params, tmp_path/'plain')
    assert set(sent[-1]) == {'model', 'temperature', 'max_tokens', 'messages'}
    fields = {'provider': {'quantizations': ['fp8']}, 'reasoning': {'effort': 'high'}}
    client = OpenRouter(model(request=fields))
    record, _ = client.complete('prompt', params, tmp_path/'pinned')
    assert sent[-1] == {'model': 'test/model', 'temperature': 0.7, 'max_tokens': 10,
                        'messages': [{'role': 'user', 'content': 'prompt'}], **fields}
    assert json.loads((tmp_path/'pinned/request.json').read_text()) == sent[-1] and record['provider'] == 'P'
    # A saved call answers only the request it was made with.
    assert client.complete('prompt', params, tmp_path/'pinned')[0] == record and len(sent) == 2
    with pytest.raises(RuntimeError, match='different request'):
        OpenRouter(model()).complete('prompt', params, tmp_path/'pinned')
    with pytest.raises(RuntimeError, match='different request'):
        client.complete('prompt', params, tmp_path/'plain')
