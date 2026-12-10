import sqlite3

import pytest

from dbshare import sqlite_prep


def make_db(path, wal=False, keep_open=False):
    conn = sqlite3.connect(path)
    if wal:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA wal_autocheckpoint=0')
    conn.execute('CREATE TABLE t (x)')
    conn.executemany('INSERT INTO t VALUES (?)', [(i,) for i in range(100)])
    conn.commit()
    if keep_open:
        return conn
    conn.close()
    return None


def header(path):
    with open(path, 'rb') as f:
        return f.read(100)


def test_rollback_journal_db_uploads_as_is(tmp_path):
    db = tmp_path / 'a.db'
    make_db(db)
    with sqlite_prep.prepare(str(db), check=True) as p:
        assert p.path == str(db)
        assert p.notes == []


def test_wal_db_with_pending_wal_gets_a_checkpointed_copy(tmp_path):
    db = tmp_path / 'w.db'
    conn = make_db(db, wal=True, keep_open=True)  # open connection keeps the -wal file
    try:
        assert (tmp_path / 'w.db-wal').stat().st_size > 0
        with sqlite_prep.prepare(str(db)) as p:
            assert p.path != str(db)
            assert p.notes
            assert not sqlite_prep.is_wal_header(header(p.path))
            out = sqlite3.connect(p.path)
            assert out.execute('SELECT count(*) FROM t').fetchone() == (100,)
            out.close()
            copy = p.path
        assert not __import__('os').path.exists(copy)  # cleaned up
    finally:
        conn.close()


def test_wal_header_alone_triggers_copy(tmp_path):
    db = tmp_path / 'w.db'
    make_db(db, wal=True)  # closing checkpoints and removes -wal, header stays WAL
    assert sqlite_prep.is_wal_header(header(db))
    with sqlite_prep.prepare(str(db)) as p:
        assert p.path != str(db)
        assert not sqlite_prep.is_wal_header(header(p.path))


def test_not_sqlite(tmp_path):
    f = tmp_path / 'x.csv'
    f.write_text('a,b\n1,2\n')
    with pytest.raises(sqlite_prep.NotSqlite):
        sqlite_prep.prepare(str(f))
