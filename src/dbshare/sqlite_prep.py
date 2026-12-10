"""Check a SQLite file before upload, and make a rollback-journal copy when needed.

The lexicon's sqlite format is "rollback-journal mode (WAL must be checkpointed)":
readers such as Datasette Lite open the single file, so WAL-mode headers and
uncheckpointed -wal sidecars must not be uploaded.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from dataclasses import dataclass, field

HEADER = b'SQLite format 3\x00'


class NotSqlite(ValueError):
    pass


@dataclass
class Prepared:
    path: str  # what to upload
    notes: list[str] = field(default_factory=list)
    _tempdir: tempfile.TemporaryDirectory[str] | None = None

    def cleanup(self) -> None:
        if self._tempdir is not None:
            self._tempdir.cleanup()

    def __enter__(self) -> Prepared:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()


def is_wal_header(header: bytes) -> bool:
    # Bytes 18 and 19: file format write/read versions, 2 means WAL.
    return len(header) >= 20 and (header[18] == 2 or header[19] == 2)


def prepare(path: str, check: bool = False) -> Prepared:
    with open(path, 'rb') as f:
        header = f.read(100)
    if not header.startswith(HEADER):
        raise NotSqlite(f'{path} is not a SQLite database')

    wal_file = f'{path}-wal'
    has_wal = os.path.exists(wal_file) and os.path.getsize(wal_file) > 0
    needs_copy = is_wal_header(header) or has_wal

    if check:
        _quick_check(path)

    if not needs_copy:
        return Prepared(path)

    tempdir = tempfile.TemporaryDirectory(prefix='dbshare-')
    out = os.path.join(tempdir.name, os.path.basename(path))
    # The backup API reads through the WAL, so the copy has every committed page.
    src = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    dst = sqlite3.connect(out)
    try:
        src.backup(dst)
        dst.execute('PRAGMA journal_mode=DELETE')
    finally:
        dst.close()
        src.close()
    reason = 'uncheckpointed -wal file' if has_wal else 'WAL mode'
    return Prepared(out, [f'{reason}: uploading a rollback-journal copy'], tempdir)


def _quick_check(path: str) -> None:
    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        rows = [r[0] for r in conn.execute('PRAGMA quick_check')]
    finally:
        conn.close()
    if rows != ['ok']:
        raise ValueError(f'{path} failed PRAGMA quick_check: {"; ".join(rows[:5])}')


def empty() -> Prepared:
    """A blank SQLite database (one page, no tables) in a temporary folder, for
    publishing a placeholder whose file is replaced later."""
    tempdir = tempfile.TemporaryDirectory(prefix='dbshare-')
    out = os.path.join(tempdir.name, 'empty.db')
    conn = sqlite3.connect(out)
    try:
        conn.execute('VACUUM')  # writes the header page; a bare connect leaves 0 bytes
    finally:
        conn.close()
    return Prepared(out, [], tempdir)
