"""A thin XRPC client over httpx.

Records are plain JSON dicts here, not SDK models: the PDS wants blob refs back
exactly as uploadBlob returned them, and town.dbshare.* has no generated models.
"""

from __future__ import annotations

import typing as t

import httpx

USER_AGENT = 'dbshare-cli'


class XrpcError(Exception):
    def __init__(self, nsid: str, status: int, error: str | None, message: str | None) -> None:
        self.nsid = nsid
        self.status = status
        self.error = error
        self.message = message
        detail = ': '.join(p for p in (error, message) if p) or f'HTTP {status}'
        super().__init__(f'{nsid} failed ({status}): {detail}')


class Xrpc:
    def __init__(
        self,
        service: str,
        auth: httpx.Auth | None = None,
        timeout: float = 120.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.service = service.rstrip('/')
        self._http = httpx.Client(auth=auth, timeout=timeout, headers={'User-Agent': USER_AGENT}, transport=transport)

    def close(self) -> None:
        self._http.close()

    def _url(self, nsid: str) -> str:
        return f'{self.service}/xrpc/{nsid}'

    def query(self, nsid: str, **params: t.Any) -> dict[str, t.Any]:
        clean = {k: v for k, v in params.items() if v is not None}
        return _json(nsid, self._http.get(self._url(nsid), params=clean))

    def procedure(
        self,
        nsid: str,
        body: dict[str, t.Any] | None = None,
        *,
        content: bytes | None = None,
        content_type: str | None = None,
    ) -> dict[str, t.Any]:
        if content is not None:
            headers = {'Content-Type': content_type or 'application/octet-stream'}
            res = self._http.post(self._url(nsid), content=content, headers=headers)
        else:
            res = self._http.post(self._url(nsid), json=body if body is not None else {})
        return _json(nsid, res)


def _json(nsid: str, res: httpx.Response) -> dict[str, t.Any]:
    if res.is_success:
        return res.json() if res.content else {}
    error = message = None
    try:
        data = res.json()
        error, message = data.get('error'), data.get('message')
    except ValueError:
        message = res.text[:200] or None
    raise XrpcError(nsid, res.status_code, error, message)


class BearerAuth(httpx.Auth):
    """App-password session auth: refreshes the access token once when it has expired."""

    requires_response_body = True

    def __init__(self, service: str, access: str, refresh: str) -> None:
        self.service = service.rstrip('/')
        self.access = access
        self.refresh = refresh

    def auth_flow(self, request: httpx.Request) -> t.Generator[httpx.Request, httpx.Response, None]:
        request.headers['Authorization'] = f'Bearer {self.access}'
        response = yield request
        if response.status_code == 400 and _error_code(response) == 'ExpiredToken':
            refresh = httpx.Request(
                'POST',
                f'{self.service}/xrpc/com.atproto.server.refreshSession',
                headers={'Authorization': f'Bearer {self.refresh}', 'User-Agent': USER_AGENT},
            )
            refreshed = yield refresh
            if refreshed.is_success:
                data = refreshed.json()
                self.access, self.refresh = data['accessJwt'], data['refreshJwt']
                request.headers['Authorization'] = f'Bearer {self.access}'
                yield request


def _error_code(response: httpx.Response) -> str | None:
    try:
        return response.json().get('error')
    except ValueError:
        return None
