# dbshare CLI

Publish SQLite databases on [dbshare.town](https://dbshare.town) from the command
line. Files go to your own PDS as blobs, described by a `town.dbshare.database`
record, exactly as the web app does it.

```sh
uv tool install .            # or: uvx --from . dbshare …
dbshare login you.bsky.social
dbshare publish births.db --name "CA births" --license CC0-1.0 --listed --save
dbshare push births.db       # later: replace the file, keep the metadata
```

## Commands

| Command | |
|---|---|
| `login HANDLE [--no-browser]` | Sign in with OAuth. `--no-browser` prints the URL and has you paste back the redirect, for SSH sessions. |
| `logout [HANDLE]` | Revoke and forget the saved session. |
| `whoami` | Account, PDS and sign-in method in use. |
| `publish FILE [meta] [--save]` | Upload and create a new database. `--save` writes `dbshare.json` with its rkey. |
| `push FILE [TARGET] [meta]` | Upload a new file for an existing database. |
| `edit [TARGET] [meta]` | Change metadata only. |
| `ls` | Your databases. |
| `rm [TARGET]` | Delete a database record. |

Metadata options: `--name`, `--description`, `--license`, `--license-file`,
`--listed/--unlisted`. On `push` and `edit` only the options you pass change;
`--description ""` removes a description.

`TARGET` is an rkey, an `at://` URI or a dbshare.town page URL. Without it, the
rkey comes from `dbshare.json` in the current folder (`--project` to point
elsewhere). `--json` on any command prints machine-readable output.

Before uploading, the CLI checks that the file is SQLite and under your PDS's
`blobUploadLimit`. If the database is in WAL mode or has an uncheckpointed `-wal`
file, it uploads a rollback-journal copy instead, as the lexicon requires.
`--check` also runs `PRAGMA quick_check`.

## Signing in

**Locally: OAuth.** `dbshare login` uses an atproto loopback client (client ID
`http://localhost`, no hosted metadata), runs a one-shot server on `127.0.0.1`
for the redirect, and asks only for `repo:town.dbshare.database` and
`blob:application/x-sqlite3`. The session (tokens plus its DPoP key) is saved,
owner-readable only, in `sessions.json` in the config folder
(`~/Library/Application Support/dbshare` on macOS, `~/.config/dbshare` on Linux,
or `$DBSHARE_CONFIG_DIR`). Public clients get sessions of at most two weeks, so
expect to sign in again about that often.

**In CI: app passwords.** atproto OAuth has no headless flow, so set:

- `DBSHARE_IDENTIFIER`: handle or DID
- `DBSHARE_APP_PASSWORD`: an app password (Settings → Privacy and security → App passwords on Bluesky)
- `DBSHARE_PDS` (optional): skip resolving the PDS from the DID document

When `DBSHARE_APP_PASSWORD` is set it wins over any saved OAuth session. An app
password can write any record in the account, not just dbshare ones; use a
separate account if that matters.

## GitHub Actions

Publish once locally with `--save` and commit `dbshare.json`, then:

```yaml
- uses: <owner>/dbshare.town/cli@main
  with:
    file: data/births.db
    identifier: you.bsky.social
    app-password: ${{ secrets.DBSHARE_APP_PASSWORD }}
```

Without `dbshare.json` or a `target`, the action publishes a new database each
run. Outputs: `rkey`, `url`, `uri`.

## Not yet

- Private databases (the `space:` scope). The CLI asks only for public writes.
- Streaming uploads: the file is read into memory (fine up to the usual
  100 MB–300 MB PDS limits).
- Formats other than SQLite.

## Development

```sh
cd cli && uv run pytest
```

`tests/test_cli.py` drives every command against an in-process fake PDS with
app-password auth.
