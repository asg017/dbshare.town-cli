"""dbshare: publish SQLite databases to your atproto PDS from the command line."""

from __future__ import annotations

import functools
import json
import os
import typing as t
from pathlib import Path

import click

from . import auth, prompts, records, sqlite_prep
from .records import COLLECTION, SQLITE_MIME
from .xrpc import XrpcError

PROJECT_FILE = 'dbshare.json'


class Ctx:
    def __init__(self, account: str | None, as_json: bool) -> None:
        self.account_flag = account
        self.as_json = as_json
        self._account: auth.Account | None = None

    def account(self) -> auth.Account:
        self._account = self._account or auth.current_account(self.account_flag)
        return self._account


pass_ctx = click.make_pass_decorator(Ctx)


def handle_errors(fn: t.Callable[..., t.Any]) -> t.Callable[..., t.Any]:
    @functools.wraps(fn)
    def wrapper(*args: t.Any, **kwargs: t.Any) -> t.Any:
        try:
            return fn(*args, **kwargs)
        except XrpcError as e:
            hint = ''
            if e.error in ('InvalidToken', 'ScopeMissingError', 'InsufficientScope') or e.status == 403:
                hint = ' (Does the sign-in cover this? Try `dbshare login` again.)'
            if e.error == 'InvalidSwap':
                hint = ' (The record changed elsewhere since it was read. Run the command again.)'
            raise click.ClickException(f'{e}{hint}') from e
        except (ValueError, OSError) as e:
            raise click.ClickException(str(e)) from e
        except KeyboardInterrupt:
            raise click.Abort() from None

    return wrapper


def emit(ctx: Ctx, data: dict[str, t.Any], human: str) -> None:
    click.echo(json.dumps(data, indent=2) if ctx.as_json else human)


@click.group()
@click.version_option(package_name='dbshare')
@click.option('--account', envvar='DBSHARE_ACCOUNT', help='Handle or DID of a signed-in account (default: the last one).')
@click.option('--json', 'as_json', is_flag=True, help='Print results as JSON.')
@click.pass_context
def cli(click_ctx: click.Context, account: str | None, as_json: bool) -> None:
    """Publish SQLite databases on dbshare.town, stored on your own PDS.

    \b
    Sign in for local use:   dbshare login you.bsky.social
    In CI, set instead:      DBSHARE_IDENTIFIER and DBSHARE_APP_PASSWORD
    """
    click_ctx.obj = Ctx(account, as_json)


# ---------- accounts ----------


@cli.command()
@click.argument('identifier')
@click.option('--no-browser', is_flag=True, help="Print the sign-in URL and paste the result back (for SSH sessions).")
@pass_ctx
@handle_errors
def login(ctx: Ctx, identifier: str, no_browser: bool) -> None:
    """Sign in with OAuth. IDENTIFIER is your handle or DID.

    Asks only to write dbshare database records and upload SQLite files.
    Sessions last up to two weeks; then sign in again.
    """
    acct = auth.login(identifier, open_browser=not no_browser)
    emit(ctx, {'did': acct.did, 'handle': acct.handle, 'pds': acct.pds}, f'Signed in as {acct.authority} ({acct.did}).')


@cli.command()
@click.argument('identifier', required=False)
@pass_ctx
@handle_errors
def logout(ctx: Ctx, identifier: str | None) -> None:
    """Revoke and forget a saved sign-in (default: the current account)."""
    did = auth.logout(identifier or ctx.account_flag)
    emit(ctx, {'did': did}, f'Signed out {did}.' if did else 'Not signed in.')


@cli.command()
@pass_ctx
@handle_errors
def whoami(ctx: Ctx) -> None:
    """Show the account commands act as."""
    a = ctx.account()
    emit(
        ctx,
        {'did': a.did, 'handle': a.handle, 'pds': a.pds, 'auth': a.method},
        f'{a.authority}\n  did:  {a.did}\n  pds:  {a.pds}\n  auth: {a.method}',
    )


# ---------- metadata options ----------


def metadata_options(required_name: bool = False) -> t.Callable[[t.Callable[..., t.Any]], t.Callable[..., t.Any]]:
    def decorate(fn: t.Callable[..., t.Any]) -> t.Callable[..., t.Any]:
        options = [
            click.option('--name', '-n', help='Display name (max 64 characters).' + (' Default: the file name.' if required_name else '')),
            click.option('--description', '-d', help='Description (max 300 characters). "" removes it.'),
            click.option('--license', '-l', 'license_', help='License, preferably an SPDX identifier such as CC-BY-4.0.'),
            click.option('--license-file', type=click.File('r'), help='Full license text, read from a file.'),
            click.option('--listed/--unlisted', default=None, help='Ask to appear in dbshare search and listings (default: unlisted).'),
        ]
        for option in reversed(options):
            fn = option(fn)
        return fn

    return decorate


def collect_fields(name: str | None, description: str | None, license_: str | None, license_file: t.TextIO | None, listed: bool | None) -> dict[str, t.Any]:
    fields = {
        'name': name,
        'description': description,
        'license': license_,
        'licenseText': license_file.read() if license_file else None,
        'listed': listed,
    }
    records.validate({k: v for k, v in fields.items() if k != 'listed'})
    return fields


# ---------- uploading ----------


def upload(acct: auth.Account, path: str, check: bool) -> dict[str, t.Any]:
    with sqlite_prep.prepare(path, check=check) as prepared:
        show_notes(prepared)
        return upload_prepared(acct, path, prepared)


def show_notes(prepared: sqlite_prep.Prepared) -> None:
    for note in prepared.notes:
        click.secho(note, fg='yellow', err=True)


def upload_prepared(acct: auth.Account, path: str, prepared: sqlite_prep.Prepared) -> dict[str, t.Any]:
    size = os.path.getsize(prepared.path)
    limit = acct.xrpc.query('com.atproto.server.describeServer').get('blobUploadLimit')
    if isinstance(limit, int) and size > limit:
        raise click.ClickException(f'{path} is {_mb(size)}, over your PDS upload limit of {_mb(limit)}.')
    click.echo(f'Uploading {_mb(size)}…', err=True)
    data = Path(prepared.path).read_bytes()
    blob = acct.xrpc.procedure('com.atproto.repo.uploadBlob', content=data, content_type=SQLITE_MIME)['blob']
    return records.blob_content(blob)


def _mb(n: int) -> str:
    for unit, size in (('GB', 1e9), ('MB', 1e6), ('kB', 1e3)):
        if n >= size:
            return f'{n / size:.1f} {unit}'
    return f'{n} bytes'


def result(acct: auth.Account, rkey: str, record: dict[str, t.Any]) -> dict[str, t.Any]:
    blob = records.file_blob(record) or {}
    return {
        'uri': f'at://{acct.did}/{COLLECTION}/{rkey}',
        'rkey': rkey,
        'url': records.page_url(acct.authority, rkey),
        'name': record.get('name'),
        'listed': record.get('listed', False),
        'size': blob.get('size'),
        'blob': records.blob_cid(blob) if blob else None,
    }


# ---------- targets and dbshare.json ----------


def read_project(path: str) -> dict[str, t.Any] | None:
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return None


def cancelled(what: str = 'Nothing was changed.') -> t.NoReturn:
    click.echo(f'Cancelled. {what}', err=True)
    raise click.exceptions.Exit(2)  # gh exits 2 on cancel too


def resolve_target(acct: auth.Account, target: str | None, project: str, verb: str = 'use') -> str:
    """The rkey from TARGET, else dbshare.json, else (in a terminal) a list to pick from."""
    if target:
        authority, rkey = records.parse_target(target)
        if authority and authority not in (acct.did, acct.handle):
            raise click.ClickException(f'{target} belongs to {authority}, not to {acct.authority}.')
        return rkey
    saved = read_project(project)
    if not saved:
        if not prompts.can_prompt():
            raise click.ClickException(
                f'database required when not running interactively: pass its rkey or URL, '
                f'or run from a folder with a {PROJECT_FILE} (see `dbshare publish --save`).'
            )
        rows = list_databases(acct)
        if not rows:
            raise click.ClickException('You have no databases yet. Publish one with `dbshare publish FILE`.')
        picked = prompts.pick_database([(r['rkey'], database_label(r)) for r in rows], f'Which database do you want to {verb}?')
        if picked is None:
            cancelled()
        return picked
    if saved.get('did') != acct.did:
        raise click.ClickException(f"{project} is for {saved.get('did')}, but you're signed in as {acct.did}.")
    return saved['rkey']


def list_databases(acct: auth.Account) -> list[dict[str, t.Any]]:
    rows: list[dict[str, t.Any]] = []
    cursor = None
    while True:
        page = acct.xrpc.query('com.atproto.repo.listRecords', repo=acct.did, collection=COLLECTION, limit=100, cursor=cursor)
        for r in page.get('records', []):
            row = result(acct, r['uri'].rsplit('/', 1)[-1], r['value'])
            row['updated'] = (r['value'].get('updatedAt') or r['value'].get('createdAt') or '')[:10]
            rows.append(row)
        cursor = page.get('cursor')
        if not page.get('records') or not cursor:
            break
    return rows


def database_label(row: dict[str, t.Any]) -> str:
    size = _mb(row['size']) if row['size'] else '?'
    flag = 'listed' if row['listed'] else 'unlisted'
    when = f", {row['updated']}" if row.get('updated') else ''
    return f"{row['name']}  ({size}, {flag}{when}, {row['rkey']})"


def get_record(acct: auth.Account, rkey: str) -> tuple[dict[str, t.Any], str]:
    try:
        data = acct.xrpc.query('com.atproto.repo.getRecord', repo=acct.did, collection=COLLECTION, rkey=rkey)
    except XrpcError as e:
        if e.error == 'RecordNotFound':
            raise click.ClickException(f'No database {rkey} in {acct.authority}.') from e
        raise
    return data['value'], data['cid']


project_option = click.option('--project', default=PROJECT_FILE, show_default=True, help='File that remembers which database this folder publishes.')
check_option = click.option('--check', is_flag=True, help='Run PRAGMA quick_check before uploading.')


# ---------- commands ----------


@cli.command()
@click.argument('file', type=click.Path(exists=True, dir_okay=False))
@metadata_options(required_name=True)
@click.option('--save', is_flag=True, help=f'Write the new rkey to {PROJECT_FILE}, so `dbshare push FILE` updates it later.')
@project_option
@check_option
@click.option('--dry-run', is_flag=True, help="Check the file and show the record that would be created. Doesn't sign in or upload.")
@pass_ctx
@handle_errors
def publish(ctx: Ctx, file: str, name: str | None, description: str | None, license_: str | None, license_file: t.TextIO | None, listed: bool | None, save: bool, project: str, check: bool, dry_run: bool) -> None:
    """Upload FILE and create a new database record.

    \b
    In a terminal, with no metadata options, it asks for the name, description,
    license and listing, then confirms before publishing (like `gh release
    create`). Pass any metadata option, pipe stdin/stdout, or set
    DBSHARE_PROMPT_DISABLED to skip the questions; the name then defaults to
    the file name.
    """
    given = any(v is not None for v in (name, description, license_, license_file, listed))
    fields = collect_fields(name or Path(file).stem, description, license_, license_file, listed)
    if save and Path(project).exists():
        raise click.ClickException(f'{project} already exists. Use `dbshare push` to update that database, or remove the file.')
    # Sign-in problems show up before any questions are asked.
    acct = None if dry_run else ctx.account()
    with sqlite_prep.prepare(file, check=check) as prepared:
        show_notes(prepared)
        if not given and prompts.can_prompt():
            try:
                answers = prompts.ask_metadata(Path(file).stem, describe(file, prepared.path))
            except KeyboardInterrupt:
                raise click.Abort() from None
            if answers is None:
                cancelled('Nothing was published.')
            fields = answers
        if dry_run:
            size = os.path.getsize(prepared.path)
            placeholder = {'$type': 'blob', 'ref': {'$link': '<cid after upload>'}, 'mimeType': SQLITE_MIME, 'size': size}
            record = records.new_record(fields, records.blob_content(placeholder))
            if ctx.as_json:
                click.echo(json.dumps({'dryRun': True, 'record': record}, indent=2))
            else:
                click.echo(f'Dry run: would upload {_mb(size)} and create this {COLLECTION} record:\n')
                click.echo(json.dumps(record, indent=2, ensure_ascii=False))
                if save:
                    click.echo(f'\nand write the new rkey to {project}.')
            return
        assert acct is not None
        content = upload_prepared(acct, file, prepared)
    record = records.new_record(fields, content)
    data = acct.xrpc.procedure('com.atproto.repo.createRecord', {'repo': acct.did, 'collection': COLLECTION, 'record': record})
    rkey = data['uri'].rsplit('/', 1)[-1]
    out = result(acct, rkey, record)
    if save:
        Path(project).write_text(json.dumps({'did': acct.did, 'rkey': rkey, 'url': out['url']}, indent=2) + '\n')
    emit(ctx, out, f"Published {record['name']}\n  {out['url']}\n  rkey: {rkey}" + (f'\n  saved to {project}' if save else ''))


def describe(file: str, path: str) -> str:
    """One line about the file, shown above the questions."""
    import sqlite3

    size = _mb(os.path.getsize(path))
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        finally:
            conn.close()
    except sqlite3.Error:
        return f'{file}: {size}'
    shown = ', '.join(tables[:5]) + (', …' if len(tables) > 5 else '')
    return f"{file}: {size}, {len(tables)} table{'s' if len(tables) != 1 else ''}" + (f' ({shown})' if tables else '')


@cli.command()
@click.argument('file', type=click.Path(exists=True, dir_okay=False))
@click.argument('target', required=False)
@metadata_options()
@project_option
@check_option
@pass_ctx
@handle_errors
def push(ctx: Ctx, file: str, target: str | None, name: str | None, description: str | None, license_: str | None, license_file: t.TextIO | None, listed: bool | None, project: str, check: bool) -> None:
    """Replace the file of an existing database with FILE.

    TARGET is the database's rkey, at:// URI or dbshare.town URL; without it,
    the rkey comes from dbshare.json. Metadata options change those fields too.
    """
    changes = collect_fields(name, description, license_, license_file, listed)
    acct = ctx.account()
    rkey = resolve_target(acct, target, project, 'replace the file of')
    current, cid = get_record(acct, rkey)  # before uploading, so a wrong rkey fails fast
    content = upload(acct, file, check)
    record = records.updated_record(current, changes, content)
    acct.xrpc.procedure('com.atproto.repo.putRecord', {'repo': acct.did, 'collection': COLLECTION, 'rkey': rkey, 'record': record, 'swapRecord': cid})
    out = result(acct, rkey, record)
    emit(ctx, out, f"Updated {record['name']}\n  {out['url']}")


@cli.command()
@click.argument('target', required=False)
@metadata_options()
@project_option
@pass_ctx
@handle_errors
def edit(ctx: Ctx, target: str | None, name: str | None, description: str | None, license_: str | None, license_file: t.TextIO | None, listed: bool | None, project: str) -> None:
    """Change a database's metadata without uploading a new file.

    \b
    In a terminal, with no metadata options, it asks which fields to change
    and offers their current values to edit (like `gh pr edit`).
    """
    changes = collect_fields(name, description, license_, license_file, listed)
    interactive = all(v is None for v in changes.values())
    if interactive and not prompts.can_prompt():
        raise click.ClickException('Nothing to change: pass --name, --description, --license, --license-file or --listed/--unlisted.')
    acct = ctx.account()
    rkey = resolve_target(acct, target, project, 'edit')
    current, cid = get_record(acct, rkey)
    if interactive:
        click.echo(f"Editing {current.get('name')} ({rkey})", err=True)
        answers = prompts.ask_edits(current)
        if answers is None:
            cancelled()
        changes = answers
    record = records.updated_record(current, changes)
    if {k: record.get(k) for k in records.METADATA} == {k: current.get(k) for k in records.METADATA}:
        emit(ctx, result(acct, rkey, current), 'No changes.')
        return
    acct.xrpc.procedure('com.atproto.repo.putRecord', {'repo': acct.did, 'collection': COLLECTION, 'rkey': rkey, 'record': record, 'swapRecord': cid})
    out = result(acct, rkey, record)
    emit(ctx, out, f"Updated {record['name']}\n  {out['url']}")


@cli.command(name='ls')
@pass_ctx
@handle_errors
def ls(ctx: Ctx) -> None:
    """List your databases."""
    acct = ctx.account()
    rows = list_databases(acct)
    if ctx.as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        click.echo('No databases yet. Publish one with `dbshare publish FILE`.')
    for r in rows:
        size = _mb(r['size']) if r['size'] else '?'
        flag = 'listed' if r['listed'] else 'unlisted'
        click.echo(f"{r['rkey']}  {r['name']}  ({size}, {flag})\n  {r['url']}")


@cli.command()
@click.argument('target', required=False)
@project_option
@click.option('--yes', '-y', is_flag=True, help="Don't ask for confirmation.")
@pass_ctx
@handle_errors
def rm(ctx: Ctx, target: str | None, project: str, yes: bool) -> None:
    """Delete a database record. Its file is removed from your PDS later.

    Asks first in a terminal; elsewhere --yes is required.
    """
    if not yes and not prompts.can_prompt():
        raise click.ClickException('--yes required when not running interactively')
    acct = ctx.account()
    rkey = resolve_target(acct, target, project, 'delete')
    current, cid = get_record(acct, rkey)
    if not yes and not click.confirm(f"Delete {current.get('name')} ({rkey})? This can't be undone", default=False):
        cancelled()
    acct.xrpc.procedure('com.atproto.repo.deleteRecord', {'repo': acct.did, 'collection': COLLECTION, 'rkey': rkey, 'swapRecord': cid})
    if not target and (saved := read_project(project)) and saved.get('rkey') == rkey:
        Path(project).unlink()
    emit(ctx, {'deleted': f'at://{acct.did}/{COLLECTION}/{rkey}'}, f"Deleted {current.get('name')}.")


def main() -> None:
    cli()
