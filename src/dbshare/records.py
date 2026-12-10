"""town.dbshare.database records. Mirrors app/src/records.ts and the lexicon in
lexicons/town/dbshare/database.json."""

from __future__ import annotations

import re
import typing as t
import unicodedata
from datetime import datetime, timezone

COLLECTION = 'town.dbshare.database'
BLOB_CONTENT = f'{COLLECTION}#blobContent'

# Upload as this type: the OAuth blob scope is checked against the request's
# Content-Type, and the PDS sniffs SQLite files to the same type.
SQLITE_MIME = 'application/x-sqlite3'

APP_ORIGIN = 'https://dbshare.town'

# Field -> (maxLength in UTF-8 bytes, maxGraphemes or None), from the lexicon.
LIMITS: dict[str, tuple[int, int | None]] = {
    'name': (640, 64),
    'description': (3000, 300),
    'license': (100, None),
    'licenseText': (100000, None),
}
OPTIONAL_TEXT = ('description', 'license', 'licenseText')
METADATA = ('name', *OPTIONAL_TEXT, 'listed')


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _graphemes(text: str) -> int:
    """Approximate grapheme count: code points minus combining marks, joiners and
    variation selectors. Close enough to check the lexicon's limits."""
    skip = {'‍', '︎', '️'}
    return sum(1 for ch in text if ch not in skip and unicodedata.category(ch) not in ('Mn', 'Me'))


def validate(fields: t.Mapping[str, t.Any]) -> None:
    """Raise ValueError if a metadata field breaks the lexicon's limits."""
    for key, (max_bytes, max_graphemes) in LIMITS.items():
        value = fields.get(key)
        if value is None:
            continue
        if len(value.encode()) > max_bytes:
            raise ValueError(f'{key} is too long (max {max_bytes} bytes)')
        if max_graphemes and _graphemes(value) > max_graphemes:
            raise ValueError(f'{key} is too long (max {max_graphemes} characters)')
    if fields.get('name') is not None and not fields['name'].strip():
        raise ValueError('name must not be empty')


def blob_content(blob: dict[str, t.Any]) -> dict[str, t.Any]:
    # Use the ref exactly as uploadBlob returned it: the PDS records the sniffed
    # mime type and rejects records whose blob ref disagrees with it.
    return {'$type': BLOB_CONTENT, 'file': blob, 'format': 'sqlite'}


def new_record(fields: t.Mapping[str, t.Any], content: dict[str, t.Any]) -> dict[str, t.Any]:
    """A new record. Empty optional strings are dropped; listed is always explicit."""
    record: dict[str, t.Any] = {'$type': COLLECTION, 'name': fields['name'].strip()}
    for key in OPTIONAL_TEXT:
        value = (fields.get(key) or '').strip()
        if value:
            record[key] = value
    record['listed'] = fields.get('listed') is True
    record['content'] = content
    record['createdAt'] = now()
    return record


def updated_record(
    current: dict[str, t.Any],
    changes: t.Mapping[str, t.Any],
    content: dict[str, t.Any] | None = None,
) -> dict[str, t.Any]:
    """current with changes applied. A key missing from changes (or None) is kept;
    an empty string removes an optional field. Unknown fields are preserved."""
    record = dict(current)
    for key in METADATA:
        value = changes.get(key)
        if value is None:
            continue
        if key == 'listed':
            record['listed'] = bool(value)
        elif key == 'name':
            record['name'] = value.strip()
        elif value.strip():
            record[key] = value.strip()
        else:
            record.pop(key, None)
    if content is not None:
        record['content'] = content
    record['updatedAt'] = now()
    return record


def file_blob(record: t.Mapping[str, t.Any]) -> dict[str, t.Any] | None:
    content = record.get('content') or {}
    return content.get('file') if content.get('$type') == BLOB_CONTENT else None


def blob_cid(blob: t.Mapping[str, t.Any]) -> str | None:
    ref = blob.get('ref')
    return ref.get('$link') if isinstance(ref, dict) else ref


def page_url(authority: str, rkey: str) -> str:
    return f'{APP_ORIGIN}/@{authority}/{rkey}'


# rkey charset from atproto's record-key syntax; a TID for these records.
_RKEY = r'[A-Za-z0-9._:~-]{1,512}'


def parse_target(target: str) -> tuple[str | None, str]:
    """(authority or None, rkey) from an rkey, an at:// URI or a dbshare page URL."""
    target = target.strip()
    m = re.fullmatch(rf'at://([^/]+)/{re.escape(COLLECTION)}/({_RKEY})', target)
    if m:
        return m.group(1), m.group(2)
    m = re.fullmatch(rf'https?://[^/]+/@([^/]+)/({_RKEY})/?', target)
    if m and m.group(2) not in ('likes', 'private'):
        return m.group(1), m.group(2)
    if re.fullmatch(_RKEY, target):
        return None, target
    raise ValueError(f'not a database rkey, at:// URI or dbshare URL: {target}')
