"""The commands end to end against an in-process fake PDS, signed in with an
app password the way CI is."""

import hashlib
import json
import sqlite3

import httpx
import pytest
from click.testing import CliRunner

from dbshare import auth, cli
from dbshare.xrpc import Xrpc

DID = 'did:plc:testtesttesttesttesttest'
PDS = 'https://pds.test'


class FakePds:
    def __init__(self, upload_limit=10_000_000):
        self.records: dict[str, tuple[dict, str]] = {}
        self.blobs: dict[str, bytes] = {}
        self.upload_limit = upload_limit
        self.expire_next = False
        self.access = 'access-1'
        self.calls: list[str] = []
        self._n = 0

    def _next(self, prefix):
        self._n += 1
        return f'{prefix}{self._n:04d}'

    def handler(self, request: httpx.Request) -> httpx.Response:
        nsid = request.url.path.removeprefix('/xrpc/')
        self.calls.append(nsid)
        if nsid == 'com.atproto.server.createSession':
            body = json.loads(request.content)
            assert body == {'identifier': DID, 'password': 'app-pw'}
            return httpx.Response(200, json={'did': DID, 'handle': 'alice.test', 'accessJwt': self.access, 'refreshJwt': 'refresh-1'})
        if nsid == 'com.atproto.server.refreshSession':
            assert request.headers['Authorization'] == 'Bearer refresh-1'
            self.access = 'access-2'
            return httpx.Response(200, json={'accessJwt': self.access, 'refreshJwt': 'refresh-2'})
        if nsid == 'com.atproto.server.describeServer':
            return httpx.Response(200, json={'did': 'did:web:pds.test', 'blobUploadLimit': self.upload_limit})

        if self.expire_next:
            self.expire_next = False
            return httpx.Response(400, json={'error': 'ExpiredToken', 'message': 'expired'})
        assert request.headers['Authorization'] == f'Bearer {self.access}'

        q = dict(request.url.params)
        if nsid == 'com.atproto.repo.uploadBlob':
            assert request.headers['Content-Type'] == 'application/x-sqlite3'
            cid = 'bafk' + hashlib.sha256(request.content).hexdigest()[:20]
            self.blobs[cid] = request.content
            return httpx.Response(200, json={'blob': {'$type': 'blob', 'ref': {'$link': cid}, 'mimeType': 'application/x-sqlite3', 'size': len(request.content)}})
        if nsid == 'com.atproto.repo.createRecord':
            body = json.loads(request.content)
            rkey = self._next('3lrk')
            cid = self._next('bafyrec')
            self.records[rkey] = (body['record'], cid)
            return httpx.Response(200, json={'uri': f'at://{DID}/{body["collection"]}/{rkey}', 'cid': cid})
        if nsid == 'com.atproto.repo.getRecord':
            if q['rkey'] not in self.records:
                return httpx.Response(400, json={'error': 'RecordNotFound', 'message': 'Could not locate record'})
            value, cid = self.records[q['rkey']]
            return httpx.Response(200, json={'uri': f'at://{DID}/{q["collection"]}/{q["rkey"]}', 'cid': cid, 'value': value})
        if nsid in ('com.atproto.repo.putRecord', 'com.atproto.repo.deleteRecord'):
            body = json.loads(request.content)
            _, cid = self.records[body['rkey']]
            if body.get('swapRecord') != cid:
                return httpx.Response(400, json={'error': 'InvalidSwap', 'message': 'Record was at ' + cid})
            if nsid.endswith('deleteRecord'):
                del self.records[body['rkey']]
                return httpx.Response(200, json={})
            self.records[body['rkey']] = (body['record'], self._next('bafyrec'))
            return httpx.Response(200, json={'uri': '', 'cid': self.records[body['rkey']][1]})
        if nsid == 'com.atproto.repo.listRecords':
            recs = [{'uri': f'at://{DID}/{q["collection"]}/{k}', 'cid': c, 'value': v} for k, (v, c) in self.records.items()]
            return httpx.Response(200, json={'records': recs})
        return httpx.Response(501, json={'error': 'MethodNotImplemented'})


@pytest.fixture
def pds(monkeypatch, tmp_path):
    fake = FakePds()
    transport = httpx.MockTransport(fake.handler)
    monkeypatch.setattr(auth, 'Xrpc', lambda service, auth=None: Xrpc(service, auth, transport=transport))
    monkeypatch.setenv('DBSHARE_APP_PASSWORD', 'app-pw')
    monkeypatch.setenv('DBSHARE_IDENTIFIER', DID)
    monkeypatch.setenv('DBSHARE_PDS', PDS)
    monkeypatch.setenv('DBSHARE_CONFIG_DIR', str(tmp_path / 'config'))
    monkeypatch.chdir(tmp_path)
    return fake


def run(*args, input=None):
    result = CliRunner().invoke(cli.cli, list(args), input=input, catch_exceptions=False)
    return result


def make_db(path, rows=10):
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE t (x)')
    conn.executemany('INSERT INTO t VALUES (?)', [(i,) for i in range(rows)])
    conn.commit()
    conn.close()
    return str(path)


def test_publish_push_edit_ls_rm(pds, tmp_path):
    db = make_db(tmp_path / 'births.db')

    r = run('--json', 'publish', db, '--description', 'Births by county', '--license', 'CC0-1.0', '--listed')
    assert r.exit_code == 0, r.output
    out = json.loads(r.stdout)
    rkey = out['rkey']
    assert out['url'] == f'https://dbshare.town/@alice.test/{rkey}'
    record, _ = pds.records[rkey]
    assert record['name'] == 'births'
    assert record['listed'] is True
    assert record['content']['format'] == 'sqlite'

    # push to the page URL swaps the blob, keeps metadata
    make_db(tmp_path / 'births2.db', rows=500)
    first_blob = record['content']['file']['ref']['$link']
    r = run('push', str(tmp_path / 'births2.db'), out['url'])
    assert r.exit_code == 0, r.output
    record, _ = pds.records[rkey]
    assert record['content']['file']['ref']['$link'] != first_blob
    assert record['description'] == 'Births by county'
    assert record['updatedAt']

    r = run('edit', rkey, '--name', 'CA births', '--description', '', '--unlisted')
    assert r.exit_code == 0, r.output
    record, _ = pds.records[rkey]
    assert record['name'] == 'CA births' and 'description' not in record and record['listed'] is False

    r = run('ls')
    assert 'CA births' in r.output and 'unlisted' in r.output

    r = run('rm', out['uri'], '--yes')
    assert r.exit_code == 0, r.output
    assert rkey not in pds.records


def test_push_without_target(pds, tmp_path):
    r = run('push', make_db(tmp_path / 'a.db'))
    assert r.exit_code != 0 and 'database required' in r.output
    assert 'com.atproto.repo.uploadBlob' not in pds.calls


def test_push_to_someone_elses_database(pds, tmp_path):
    r = run('push', make_db(tmp_path / 'a.db'), 'https://dbshare.town/@bob.test/3lzzz')
    assert r.exit_code != 0 and 'belongs to bob.test' in r.output


def test_push_missing_record_fails_before_upload(pds, tmp_path):
    r = run('push', make_db(tmp_path / 'a.db'), '3lnope')
    assert r.exit_code != 0 and 'No database 3lnope' in r.output
    assert 'com.atproto.repo.uploadBlob' not in pds.calls


def test_over_upload_limit(pds, tmp_path):
    pds.upload_limit = 100
    r = run('publish', make_db(tmp_path / 'a.db'))
    assert r.exit_code != 0 and 'over your PDS upload limit' in r.output


def test_not_sqlite(pds, tmp_path):
    f = tmp_path / 'a.csv'
    f.write_text('a,b\n')
    r = run('publish', str(f))
    assert r.exit_code != 0 and 'not a SQLite database' in r.output


def test_expired_access_token_is_refreshed(pds, tmp_path):
    pds.expire_next = True
    r = run('ls')
    assert r.exit_code == 0, r.output
    assert 'com.atproto.server.refreshSession' in pds.calls


def test_concurrent_change_reports_invalid_swap(pds, tmp_path, monkeypatch):
    r = run('--json', 'publish', make_db(tmp_path / 'a.db'))
    rkey = json.loads(r.stdout)['rkey']
    real = pds.handler

    def racing(request):
        res = real(request)
        if request.url.path.endswith('getRecord'):  # someone else edits right after we read
            value, _ = pds.records[rkey]
            pds.records[rkey] = (value, 'bafyother')
        return res

    pds.handler = racing
    monkeypatch.setattr(auth, 'Xrpc', lambda service, auth=None: Xrpc(service, auth, transport=httpx.MockTransport(racing)))
    r = run('edit', rkey, '--name', 'x')
    assert r.exit_code != 0 and 'changed elsewhere' in r.output


def test_dry_run_needs_no_account_and_uploads_nothing(monkeypatch, tmp_path):
    monkeypatch.delenv('DBSHARE_APP_PASSWORD', raising=False)
    monkeypatch.setenv('DBSHARE_CONFIG_DIR', str(tmp_path / 'config'))  # no saved session
    r = run('--json', 'publish', make_db(tmp_path / 'births.db'), '--dry-run')
    assert r.exit_code == 0, r.output
    record = json.loads(r.stdout)['record']
    assert record['name'] == 'births' and record['listed'] is False
    assert record['content']['file']['size'] > 0


def test_prompts_when_only_a_file_is_given(pds, tmp_path, monkeypatch):
    from dbshare import prompts

    asked = []
    monkeypatch.setattr(prompts, 'can_prompt', lambda: True)
    monkeypatch.setattr(prompts, 'ask_metadata', lambda name, summary: asked.append((name, summary)) or
                        {'name': 'Asked', 'description': 'From prompts', 'license': 'CC0-1.0', 'licenseText': None, 'listed': True})
    r = run('--json', 'publish', make_db(tmp_path / 'births.db'))
    assert r.exit_code == 0, r.output
    assert asked and asked[0][0] == 'births' and '1 table (t)' in asked[0][1]
    record, _ = pds.records[json.loads(r.stdout)['rkey']]
    assert record['name'] == 'Asked' and record['listed'] is True and record['license'] == 'CC0-1.0'


def test_any_metadata_flag_skips_prompts(pds, tmp_path, monkeypatch):
    from dbshare import prompts

    monkeypatch.setattr(prompts, 'can_prompt', lambda: True)
    monkeypatch.setattr(prompts, 'ask_metadata', lambda *a: pytest.fail('should not prompt'))
    r = run('publish', make_db(tmp_path / 'births.db'), '--listed')
    assert r.exit_code == 0, r.output


def test_cancel_publishes_nothing(pds, tmp_path, monkeypatch):
    from dbshare import prompts

    monkeypatch.setattr(prompts, 'can_prompt', lambda: True)
    monkeypatch.setattr(prompts, 'ask_metadata', lambda *a: None)
    r = run('publish', make_db(tmp_path / 'births.db'))
    assert r.exit_code == 2
    assert 'com.atproto.repo.uploadBlob' not in pds.calls and not pds.records


def test_publish_empty_then_push(pds, tmp_path):
    r = run('--json', 'publish', '--empty', '--name', 'Congress legislators', '--license', 'CC0-1.0')
    assert r.exit_code == 0, r.output
    out = json.loads(r.stdout)
    record, _ = pds.records[out['rkey']]
    assert record['name'] == 'Congress legislators' and record['listed'] is False
    blob = pds.blobs[record['content']['file']['ref']['$link']]
    assert blob.startswith(b'SQLite format 3\x00') and len(blob) == 4096
    path = tmp_path / 'blank.db'
    path.write_bytes(blob)
    conn = sqlite3.connect(path)
    assert conn.execute('SELECT count(*) FROM sqlite_master').fetchone() == (0,)
    conn.close()

    r = run('push', make_db(tmp_path / 'real.db'), out['url'], '--listed')
    assert r.exit_code == 0, r.output
    record, _ = pds.records[out['rkey']]
    assert record['listed'] is True and record['license'] == 'CC0-1.0'
    assert record['content']['file']['size'] > 4096


@pytest.mark.parametrize('args, message', [
    (['--empty'], '--empty needs --name'),
    (['--empty', '--license', 'MIT'], '--empty needs --name'),
    ([], 'Missing argument FILE'),
    (['FILE', '--empty', '--name', 'x'], 'not both'),
])
def test_publish_empty_usage_errors(pds, tmp_path, args, message):
    args = [make_db(tmp_path / 'a.db') if a == 'FILE' else a for a in args]
    r = run('publish', *args)
    assert r.exit_code == 2 and message in r.output
    assert 'com.atproto.repo.uploadBlob' not in pds.calls


def test_publish_empty_prompts_for_name(pds, monkeypatch):
    from dbshare import prompts

    asked = []
    monkeypatch.setattr(prompts, 'can_prompt', lambda: True)
    monkeypatch.setattr(prompts, 'ask_metadata', lambda name, summary: asked.append((name, summary)) or
                        {'name': 'Asked', 'description': '', 'license': '', 'licenseText': None, 'listed': False})
    r = run('--json', 'publish', '--empty')
    assert r.exit_code == 0, r.output
    assert asked == [('', 'New empty database (no tables); `dbshare push` its data later.')]
    assert pds.records[json.loads(r.stdout)['rkey']][0]['name'] == 'Asked'


def test_prompt_disabled_env(monkeypatch):
    from dbshare import prompts

    monkeypatch.setenv('DBSHARE_PROMPT_DISABLED', '1')
    assert prompts.can_prompt() is False


# ---------- interactive edit, picking a database, rm --yes ----------


def interactive(monkeypatch, **fakes):
    from dbshare import prompts

    monkeypatch.setattr(prompts, 'can_prompt', lambda: True)
    for name, fake in fakes.items():
        monkeypatch.setattr(prompts, name, fake)


def publish_one(tmp_path, name='births', **flags):
    args = ['--json', 'publish', make_db(tmp_path / f'{name}.db'), '--name', name]
    return json.loads(run(*args).stdout)['rkey']


def test_rm_needs_yes_without_a_terminal(pds, tmp_path):
    rkey = publish_one(tmp_path)
    r = run('rm', rkey)
    assert r.exit_code != 0 and '--yes required when not running interactively' in r.output
    assert rkey in pds.records


def test_rm_asks_in_a_terminal(pds, tmp_path, monkeypatch):
    rkey = publish_one(tmp_path)
    interactive(monkeypatch)
    r = run('rm', rkey, input='n\n')
    assert r.exit_code == 2 and rkey in pds.records
    r = run('rm', rkey, input='y\n')
    assert r.exit_code == 0 and rkey not in pds.records


def test_missing_target_without_a_terminal(pds, tmp_path):
    for args in (['edit', '--name', 'x'], ['rm', '--yes']):
        r = run(*args)
        assert r.exit_code != 0 and 'database required when not running interactively' in r.output


def test_missing_target_picks_from_a_list(pds, tmp_path, monkeypatch):
    publish_one(tmp_path, 'first')
    second = publish_one(tmp_path, 'second')
    seen = {}

    def pick(choices, message):
        seen['labels'] = [label for _, label in choices]
        seen['message'] = message
        return second

    interactive(monkeypatch, pick_database=pick)
    r = run('edit', '--description', 'picked')
    assert r.exit_code == 0, r.output
    assert seen['message'] == 'Which database do you want to edit?'
    assert any(label.startswith('first  (') for label in seen['labels'])
    assert pds.records[second][0]['description'] == 'picked'


def test_cancelled_pick(pds, tmp_path, monkeypatch):
    rkey = publish_one(tmp_path)
    interactive(monkeypatch, pick_database=lambda *a: None)
    r = run('rm')
    assert r.exit_code == 2 and rkey in pds.records


def test_edit_with_no_flags_prompts_with_current_values(pds, tmp_path, monkeypatch):
    rkey = publish_one(tmp_path)
    seen = {}

    def ask(current):
        seen['current'] = current
        return {'description': 'Asked', 'listed': True}

    interactive(monkeypatch, ask_edits=ask)
    r = run('edit', rkey)
    assert r.exit_code == 0, r.output
    assert seen['current']['name'] == 'births'
    record, _ = pds.records[rkey]
    assert record['description'] == 'Asked' and record['listed'] is True and record['name'] == 'births'


def test_edit_with_no_changes_writes_nothing(pds, tmp_path, monkeypatch):
    rkey = publish_one(tmp_path)
    _, cid = pds.records[rkey]
    interactive(monkeypatch, ask_edits=lambda current: {'name': current['name']})
    r = run('edit', rkey)
    assert r.exit_code == 0 and 'No changes' in r.output
    assert pds.records[rkey][1] == cid
    assert 'com.atproto.repo.putRecord' not in pds.calls


def test_edit_cancel(pds, tmp_path, monkeypatch):
    rkey = publish_one(tmp_path)
    interactive(monkeypatch, ask_edits=lambda current: None)
    r = run('edit', rkey)
    assert r.exit_code == 2
    assert 'com.atproto.repo.putRecord' not in pds.calls
