import pytest

from dbshare import records

BLOB = {'$type': 'blob', 'ref': {'$link': 'bafkrei'}, 'mimeType': 'application/x-sqlite3', 'size': 10}


def test_new_record_tidies_and_makes_listed_explicit():
    rec = records.new_record({'name': '  Births ', 'description': '  ', 'license': 'CC0-1.0'}, records.blob_content(BLOB))
    assert rec['$type'] == 'town.dbshare.database'
    assert rec['name'] == 'Births'
    assert 'description' not in rec
    assert rec['license'] == 'CC0-1.0'
    assert rec['listed'] is False
    assert rec['content'] == {'$type': 'town.dbshare.database#blobContent', 'file': BLOB, 'format': 'sqlite'}
    assert rec['createdAt'].endswith('Z')


def test_updated_record_patches_only_given_fields():
    current = {'$type': 'town.dbshare.database', 'name': 'A', 'description': 'old', 'license': 'MIT',
               'listed': True, 'content': {'x': 1}, 'createdAt': 't0', 'futureField': 42}
    rec = records.updated_record(current, {'description': '', 'name': ' B ', 'listed': None})
    assert rec['name'] == 'B'
    assert 'description' not in rec  # "" removes
    assert rec['license'] == 'MIT'  # untouched
    assert rec['listed'] is True
    assert rec['content'] == {'x': 1}
    assert rec['futureField'] == 42  # unknown fields survive
    assert rec['createdAt'] == 't0' and rec['updatedAt']
    assert current['description'] == 'old'  # not mutated


def test_updated_record_swaps_content():
    rec = records.updated_record({'name': 'A', 'content': {'old': True}}, {}, records.blob_content(BLOB))
    assert records.file_blob(rec) == BLOB
    assert records.blob_cid(BLOB) == 'bafkrei'


@pytest.mark.parametrize('fields', [
    {'name': 'x' * 65},
    {'name': '   '},
    {'description': 'é' * 301},
    {'license': 'x' * 101},
])
def test_validate_rejects(fields):
    with pytest.raises(ValueError):
        records.validate(fields)


def test_validate_counts_graphemes_not_code_points():
    # 64 "e + combining acute" pairs: 128 code points, 64 graphemes.
    records.validate({'name': 'é' * 64})


@pytest.mark.parametrize('target,expected', [
    ('3lxyzabc2s22', (None, '3lxyzabc2s22')),
    ('at://did:plc:abc/town.dbshare.database/3lxyz', ('did:plc:abc', '3lxyz')),
    ('https://dbshare.town/@alice.bsky.social/3lxyz', ('alice.bsky.social', '3lxyz')),
    ('https://dbshare.town/@did:plc:abc/3lxyz/', ('did:plc:abc', '3lxyz')),
])
def test_parse_target(target, expected):
    assert records.parse_target(target) == expected


@pytest.mark.parametrize('target', [
    'https://dbshare.town/@alice/likes',
    'at://did:plc:abc/app.bsky.feed.post/3lxyz',
    'not a key',
])
def test_parse_target_rejects(target):
    with pytest.raises(ValueError):
        records.parse_target(target)
