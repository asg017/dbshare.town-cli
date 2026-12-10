"""Signing in: OAuth (loopback client) for people, app passwords for CI."""

from __future__ import annotations

import json
import os
import typing as t
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import click
from atproto_identity.resolver import IdResolver
from atproto_oauth import JsonFileStore, OAuthClient, OAuthSession
from atproto_oauth.exceptions import OAuthError

from .records import COLLECTION, SQLITE_MIME
from .xrpc import BearerAuth, Xrpc

# Narrower than the web app's: only database records and SQLite uploads.
SCOPE = f'atproto repo:{COLLECTION} blob:{SQLITE_MIME}'


class AuthError(click.ClickException):
    pass


def config_dir() -> Path:
    override = os.environ.get('DBSHARE_CONFIG_DIR')
    return Path(override) if override else Path(click.get_app_dir('dbshare'))


def _settings_path() -> Path:
    return config_dir() / 'config.json'


def _read_settings() -> dict[str, t.Any]:
    try:
        return json.loads(_settings_path().read_text())
    except FileNotFoundError:
        return {}


def _write_settings(settings: dict[str, t.Any]) -> None:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + '\n')


@dataclass
class Account:
    did: str
    handle: str | None
    pds: str
    xrpc: Xrpc
    method: str  # 'oauth' or 'app-password'

    @property
    def authority(self) -> str:
        """For dbshare page links: the handle when known, else the DID."""
        return self.handle if self.handle and self.handle != 'handle.invalid' else self.did


# ---------- identity ----------

_resolver: IdResolver | None = None


def resolver() -> IdResolver:
    global _resolver
    _resolver = _resolver or IdResolver(plc_url=os.environ.get('DBSHARE_PLC_URL'), timeout=10)
    return _resolver


def resolve(identifier: str) -> tuple[str, str | None, str]:
    """(did, handle, pds) for a handle or DID."""
    identifier = identifier.strip().removeprefix('@')
    if identifier.startswith('did:'):
        did = identifier
    else:
        did = resolver().handle.resolve(identifier)
        if not did:
            raise AuthError(f"Couldn't resolve the handle {identifier}. Try the account's DID instead.")
    data = resolver().did.resolve_atproto_data(did)
    if not data.pds:
        raise AuthError(f'No PDS found in the DID document of {did}.')
    return did, data.handle, data.pds


# ---------- OAuth ----------


def oauth_client() -> OAuthClient:
    store = JsonFileStore(config_dir() / 'sessions.json')
    config_dir().mkdir(parents=True, exist_ok=True)
    return OAuthClient.loopback(scope=SCOPE, session_store=store)


def login(identifier: str, open_browser: bool = True) -> Account:
    client = oauth_client()
    try:
        if open_browser:

            def show(url: str) -> None:
                click.echo('Opening your browser to sign in. If it does not open, visit:\n')
                click.echo(f'  {url}\n')
                webbrowser.open(url)

            session = client.login_with_browser(identifier, open_url=show)
        else:
            session = _login_by_paste(client, identifier)
    except OAuthError as e:
        raise AuthError(f'Sign-in failed: {e}') from e

    perms = session.permissions
    if not (perms.allows_repo(COLLECTION, 'create') and perms.allows_blob(SQLITE_MIME)):
        click.secho(
            'Warning: the granted permissions do not cover uploading databases. '
            'Run `dbshare login` again and approve every permission.',
            fg='yellow',
            err=True,
        )
    settings = _read_settings()
    settings['account'] = session.did
    _write_settings(settings)
    return _oauth_account(session)


def _login_by_paste(client: OAuthClient, identifier: str) -> OAuthSession:
    """For machines without a browser: the user signs in elsewhere, the redirect to
    127.0.0.1 fails to load, and they paste its URL back here."""
    url = client.authorize(identifier)
    click.echo('Open this URL in any browser and sign in:\n')
    click.echo(f'  {url}\n')
    click.echo("Afterwards the browser goes to a 127.0.0.1 page that won't load. Copy that page's full URL.")
    pasted = click.prompt('Paste the URL here').strip()
    params = dict(parse_qsl(urlsplit(pasted).query))
    if not params:
        raise AuthError('That URL has no sign-in response in it.')
    return client.callback(params).session


def logout(identifier: str | None) -> str | None:
    client = oauth_client()
    settings = _read_settings()
    did = _did_for(identifier) if identifier else settings.get('account')
    if not did:
        return None
    try:
        client.revoke(did)
    except OAuthError:
        pass  # revoked on the server or not: the stored session is gone either way
    if settings.get('account') == did:
        settings.pop('account')
        _write_settings(settings)
    return did


def _did_for(identifier: str) -> str:
    return identifier if identifier.startswith('did:') else resolve(identifier)[0]


def _oauth_account(session: OAuthSession) -> Account:
    try:
        handle = resolver().did.resolve_atproto_data(session.did).handle
    except Exception:
        handle = None
    return Account(session.did, handle, session.pds_endpoint, Xrpc(session.pds_endpoint, session.httpx_auth), 'oauth')


def oauth_account(identifier: str | None) -> Account:
    did = _did_for(identifier) if identifier else _read_settings().get('account')
    if not did:
        raise AuthError('Not signed in. Run `dbshare login <handle>`, or set DBSHARE_IDENTIFIER and DBSHARE_APP_PASSWORD.')
    try:
        session = oauth_client().restore(did)
    except OAuthError as e:
        raise AuthError(f'The saved sign-in for {did} no longer works ({e}). Run `dbshare login` again.') from e
    return _oauth_account(session)


# ---------- app passwords ----------


def app_password_account(identifier: str, password: str, pds: str | None = None) -> Account:
    did, handle, doc_pds = resolve(identifier) if not pds else (identifier, None, pds)
    pds = pds or doc_pds
    xrpc = Xrpc(pds)
    try:
        data = xrpc.procedure('com.atproto.server.createSession', {'identifier': did, 'password': password})
    finally:
        xrpc.close()
    auth = BearerAuth(pds, data['accessJwt'], data['refreshJwt'])
    return Account(data['did'], data.get('handle') or handle, pds, Xrpc(pds, auth), 'app-password')


# ---------- picking one ----------


def current_account(account: str | None = None) -> Account:
    """App password from the environment when set (CI), else the saved OAuth session."""
    password = os.environ.get('DBSHARE_APP_PASSWORD')
    if password:
        identifier = os.environ.get('DBSHARE_IDENTIFIER') or account
        if not identifier:
            raise AuthError('DBSHARE_APP_PASSWORD is set, so DBSHARE_IDENTIFIER (a handle or DID) must be too.')
        return app_password_account(identifier, password, os.environ.get('DBSHARE_PDS'))
    return oauth_account(account)
