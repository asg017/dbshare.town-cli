# Try the CLI, prompts included, against the in-memory fake PDS from test_cli.py:
#   uv run python tests/fake_cli.py edit
# It starts with two databases and prints every record on exit. Nothing leaves this machine.
import os, sys, sqlite3, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx, test_cli
from dbshare import auth, cli, records
from dbshare.xrpc import Xrpc
pds = test_cli.FakePds()
t = httpx.MockTransport(pds.handler)
auth.Xrpc = lambda service, auth=None: Xrpc(service, auth, transport=t)
os.environ.update(DBSHARE_APP_PASSWORD='app-pw', DBSHARE_IDENTIFIER=test_cli.DID, DBSHARE_PDS=test_cli.PDS, DBSHARE_CONFIG_DIR=tempfile.mkdtemp())
os.chdir(tempfile.mkdtemp())
blob = {'$type': 'blob', 'ref': {'$link': 'bafk1'}, 'mimeType': 'application/x-sqlite3', 'size': 48_000}
for name, lic in (('CA births', 'CC0-1.0'), ('LA parking tickets', 'LicenseRef-city')):
    rec = records.new_record({'name': name, 'license': lic, 'description': 'demo'}, records.blob_content(blob))
    pds.records[pds._next('3lrk')] = (rec, pds._next('bafyrec'))
try:
    cli.cli.main(sys.argv[1:], prog_name='dbshare', standalone_mode=True)
finally:
    for k, (v, _) in pds.records.items():
        print('RECORD', k, {f: v.get(f) for f in ('name', 'description', 'license', 'listed')})
