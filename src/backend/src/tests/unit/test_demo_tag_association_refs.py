"""Demo packs reference tags by name in entity_tag_associations (#1502 review).

The demo tag inserts use ON CONFLICT DO NOTHING, for the (namespace_id, name) key and for
the fixed id alike (a reload after a demo tag was renamed or moved). When a tag with the
same name already exists under another id, the insert is skipped and an association that
names the demo's fixed id violates the tags FK, so the demo load fails. Associations resolve
the tag by name and namespace instead.
"""
import re
from pathlib import Path

import pytest

DATA_DIR = Path(__file__).resolve().parents[2] / 'data'
DEMO_FILES = sorted(
    path for path in DATA_DIR.glob('demo_data_*.sql')
    if 'INSERT INTO entity_tag_associations' in path.read_text(encoding='utf-8')
)
ASSOCIATION_STATEMENT = re.compile(r"INSERT INTO entity_tag_associations[^;]*;", re.DOTALL)
# (id, tag_id, entity_id, entity_type, ...): the tag is the second value of an asset row
ASSET_ROW = re.compile(
    r"^\('[0-9a-f-]{36}', (?P<tag>\(SELECT[^\n]*?\)|'[^']*'), '[^']*', 'asset'",
    re.MULTILINE,
)


@pytest.mark.parametrize('path', DEMO_FILES, ids=lambda p: p.name)
def test_asset_tag_associations_resolve_the_tag_by_name(path):
    text = path.read_text(encoding='utf-8')
    tags = [
        match.group('tag')
        for statement in ASSOCIATION_STATEMENT.findall(text)
        for match in ASSET_ROW.finditer(statement)
    ]
    assert tags, f'{path.name} has no asset tag associations to check'
    fixed_ids = [tag for tag in tags if not tag.startswith('(SELECT id FROM tags WHERE name = ')]
    assert fixed_ids == [], f'{path.name} references a tag by a fixed id: {fixed_ids[:2]}'


TAG_INSERT = re.compile(r"INSERT INTO tags \(id,[^;]*;", re.DOTALL)


@pytest.mark.parametrize('path', DEMO_FILES, ids=lambda p: p.name)
def test_tag_inserts_skip_any_conflict(path):
    statements = TAG_INSERT.findall(path.read_text(encoding='utf-8'))
    assert statements, f'{path.name} inserts no tags'
    for statement in statements:
        assert statement.rstrip().endswith('ON CONFLICT DO NOTHING;'), statement[-120:]
