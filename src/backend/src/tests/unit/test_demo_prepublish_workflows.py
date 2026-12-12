"""The demo pre-publish gates ship inactive, marked as examples (#996).

Their ``before_publish`` trigger blocks a publication until the gate succeeded
for the entity's current version. Loading a pack must not start blocking
publications, so the gates ship inactive, with a note saying how to use them;
their steps end the run (no links to steps that don't exist).
"""
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from src.db_models.process_workflows import ProcessWorkflowDb
from src.utils.demo_data_sql import _HEAD_RE, _find_statement_end

DATA_DIR = Path(__file__).resolve().parents[2] / 'data'
PACKS = sorted(DATA_DIR.glob('demo_data_*.sql'))
GATE_IDS = {
    '02a00101-0002-4000-8000-000000000001',  # FSI  BCBS 239 Pre-Publish Attestation
    '02a00101-0004-4000-8000-000000000001',  # AUTO OTA / Connected Services Release Gate
    '02a00101-0001-4000-8000-000000000001',  # HLS  IRB Approval Gate
    '02a00102-0001-4000-8000-000000000002',  # HLS  HIPAA PHI Pre-Publish Check
}


def workflow_inserts(pack: Path):
    """The pack's process_workflows INSERTs, runnable on the test database."""
    sql = pack.read_text(encoding='utf-8')
    for m in _HEAD_RE.finditer(sql):
        if m.group('table') == 'process_workflows':
            statement = sql[m.start():_find_statement_end(sql, m.end())]
            yield re.sub(r'\bNOW\(\)', 'CURRENT_TIMESTAMP', statement)


def load_pack_workflows(db, pack: Path):
    for statement in workflow_inserts(pack):
        db.execute(text(statement))
    db.flush()


def test_the_packs_are_found():
    assert {p.stem for p in PACKS} >= {
        'demo_data_auto', 'demo_data_fsi', 'demo_data_hls', 'demo_data_mfg', 'demo_data_retail',
    }


@pytest.mark.parametrize('pack', PACKS, ids=lambda p: p.stem)
def test_no_pack_ships_an_active_before_publish_workflow(db_session, pack):
    load_pack_workflows(db_session, pack)

    rows = db_session.query(ProcessWorkflowDb).all()
    gates = [r for r in rows if json.loads(r.trigger_config)['type'] == 'before_publish']
    assert {r.id for r in gates} <= GATE_IDS
    for row in gates:
        assert row.is_active is False, row.name
        assert 'Example only, inactive: activate it' in row.description, row.name
        assert 'does not exist' not in row.description, row.name


def test_all_four_gates_are_still_shipped(db_session):
    for pack in PACKS:
        load_pack_workflows(db_session, pack)

    found = db_session.query(ProcessWorkflowDb).filter(ProcessWorkflowDb.id.in_(GATE_IDS)).all()
    assert len(found) == 4


def test_the_other_demo_workflows_keep_their_state(db_session):
    load_pack_workflows(db_session, DATA_DIR / 'demo_data_fsi.sql')

    aml = db_session.get(ProcessWorkflowDb, '02a00102-0002-4000-8000-000000000002')
    assert aml.name == 'AML Model Validation Gate'
    assert aml.is_active is True


# --- Installs that loaded an earlier version of a pack ----------------------------
# The INSERTs are ON CONFLICT DO NOTHING, so a reload doesn't change existing rows;
# the packs deactivate a gate in place only while it is still the shipped one.

DEACTIVATION = re.compile(
    r"^UPDATE process_workflows SET is_active = false\nWHERE id = '(?P<id>[^']+)'\n.*?;$",
    re.M | re.S,
)
NOTE = re.compile(
    r"^UPDATE process_workflows SET description = '(?:[^']|'')*'\nWHERE id = '(?P<id>[^']+)'\n"
    r".*?;$",
    re.M | re.S,
)
DESCRIPTION_CASE = re.compile(
    r"^UPDATE process_workflows SET description = CASE\n.*?\n  ELSE description END\n"
    r"WHERE id IN \([^)]*\);$",
    re.M | re.S,
)
EARLIER = {  # id -> (pack, name, trigger, description an earlier version shipped)
    '02a00101-0002-4000-8000-000000000001': (
        'fsi', 'BCBS 239 Pre-Publish Attestation',
        '{"type": "before_publish", "entity_types": ["data_product"]}',
        'Requires CRO sign-off before any risk product is published, per BCBS 239 principles.'),
    '02a00101-0004-4000-8000-000000000001': (
        'auto', 'OTA / Connected Services Release Gate',
        '{"type": "before_publish", "entity_types": ["data_product"]}',
        'Multi-stage approval gate before any connected-vehicle release: cybersecurity '
        'review, functional safety sign-off, program manager approval.'),
    '02a00101-0001-4000-8000-000000000001': (
        'hls', 'IRB Approval Gate',
        '{"type": "before_publish", "entity_types": ["data_product"]}',
        'Block publishing of clinical research data products until IRB approval is on file.'),
    '02a00102-0001-4000-8000-000000000002': (
        'hls', 'HIPAA PHI Pre-Publish Check',
        '{"type": "before_publish", "entity_types": ["data_product", "data_contract"]}',
        'Checks that HIPAA-scoped data products are tagged as de-identified, then requires '
        'Privacy Officer review, before any HLS data product is exposed to consumers.'),
}
HIPAA_OLDEST = ('Validates that PHI is de-identified or covered by a signed BAA before any '
                'HLS data product is exposed to consumers.')


def _earlier_gate(db, gate_id, **edit):
    _, name, trigger, description = EARLIER[gate_id]
    db.add(ProcessWorkflowDb(
        id=gate_id, name=edit.get('name', name), trigger_config=edit.get('trigger', trigger),
        description=edit.get('description', description), is_active=edit.get('active', True),
    ))
    db.flush()


def _reload_upgrades(db, pack):
    """The pack's in-place workflow upgrades, in file order (what a reload runs)."""
    sql = (DATA_DIR / f'demo_data_{pack}.sql').read_text(encoding='utf-8')
    statements = sorted(
        [(m.start(), m.group(0)) for m in DEACTIVATION.finditer(sql)]
        + [(m.start(), m.group(0)) for m in NOTE.finditer(sql)]
        + [(m.start(), m.group(0)) for m in DESCRIPTION_CASE.finditer(sql)]
    )
    for _, statement in statements:
        db.execute(text(statement))
    db.expire_all()


def test_every_gate_has_a_deactivation_and_a_note_update():
    found, noted = set(), set()
    for pack in {v[0] for v in EARLIER.values()}:
        sql = (DATA_DIR / f'demo_data_{pack}.sql').read_text(encoding='utf-8')
        found |= {m.group('id') for m in DEACTIVATION.finditer(sql)}
        noted |= {m.group('id') for m in NOTE.finditer(sql)}
    assert found == noted == GATE_IDS == set(EARLIER)


@pytest.mark.parametrize('gate_id', sorted(EARLIER))
def test_an_earlier_shipped_gate_is_deactivated_and_noted(db_session, gate_id):
    _earlier_gate(db_session, gate_id)

    _reload_upgrades(db_session, EARLIER[gate_id][0])

    row = db_session.get(ProcessWorkflowDb, gate_id)
    assert row.is_active is False
    assert row.description.startswith(EARLIER[gate_id][3])
    assert 'Example only, inactive: activate it' in row.description


EARLIER_NOTE = (' Example only, inactive: the before_publish trigger it is written for does not '
                'exist yet (a blocking pre-publish gate is planned after signed manifests, issue '
                '#997), so the workflow never runs.')


@pytest.mark.parametrize('gate_id', sorted(EARLIER))
def test_the_earlier_note_is_replaced(db_session, gate_id):
    """A gate loaded with #1319's note (that the trigger doesn't exist) gets the current one."""
    _earlier_gate(db_session, gate_id, description=EARLIER[gate_id][3] + EARLIER_NOTE,
                  active=False)

    _reload_upgrades(db_session, EARLIER[gate_id][0])

    row = db_session.get(ProcessWorkflowDb, gate_id)
    assert row.is_active is False
    assert row.description.startswith(EARLIER[gate_id][3])
    assert 'Example only, inactive: activate it' in row.description
    assert 'does not exist' not in row.description


@pytest.mark.parametrize('gate_id', sorted(EARLIER))
def test_an_active_gate_keeps_its_text(db_session, gate_id):
    """An admin switched it on: its text isn't changed to say it's inactive."""
    text = EARLIER[gate_id][3] + EARLIER_NOTE
    _earlier_gate(db_session, gate_id, description=text, active=True)

    _reload_upgrades(db_session, EARLIER[gate_id][0])

    row = db_session.get(ProcessWorkflowDb, gate_id)
    assert row.is_active is True and row.description == text


def _step_rows(pack):
    """The pack's workflow_steps INSERT rows: (id, workflow_id, step_id, on_pass, on_fail)."""
    sql = (DATA_DIR / f'demo_data_{pack}.sql').read_text(encoding='utf-8')
    rows = re.findall(
        r"\('(?P<id>[^']+)', '(?P<wf>[^']+)', '(?P<step>[^']+)',[^\n]*\n[^\n]*\n[^\n]*\n"
        r" (?P<on_pass>NULL|'[^']*'),\s+(?P<on_fail>NULL|'[^']*'), \d",
        sql,
    )
    return [(i, wf, step, None if a == 'NULL' else a.strip("'"), None if b == 'NULL' else b.strip("'"))
            for i, wf, step, a, b in rows]


@pytest.mark.parametrize('pack', ['fsi', 'auto', 'hls'])
def test_the_gates_steps_link_only_to_their_own_steps(pack):
    rows = [r for r in _step_rows(pack) if r[1] in GATE_IDS]
    assert rows
    for gate in {r[1] for r in rows}:
        steps = {r[2] for r in rows if r[1] == gate}
        for _, _, step, on_pass, on_fail in (r for r in rows if r[1] == gate):
            assert on_pass in steps | {None}, (gate, step, on_pass)
            assert on_fail in steps | {None}, (gate, step, on_fail)


STEP_LINKS = re.compile(r"^UPDATE workflow_steps SET on_(?:pass|fail) = NULL WHERE .*?;$", re.M | re.S)


@pytest.mark.parametrize('pack', ['fsi', 'auto', 'hls'])
def test_an_install_s_shipped_links_are_cleared_and_edited_ones_kept(db_session, pack):
    from src.db_models.process_workflows import WorkflowStepDb

    rows = [r for r in _step_rows(pack) if r[1] in GATE_IDS]
    for gate in {r[1] for r in rows}:
        _earlier_gate(db_session, gate)
    shipped = {'approve', 'reject', 'block'}
    for i, (row_id, wf, step, on_pass, on_fail) in enumerate(rows):
        # The earlier pack's links; the first step's on_fail an admin pointed elsewhere
        db_session.add(WorkflowStepDb(
            id=row_id, workflow_id=wf, step_id=step, name=step, step_type='approval',
            on_pass=on_pass or 'approve', on_fail='admin_step' if i == 0 else (on_fail or 'reject'),
            order=i,
        ))
    db_session.flush()
    sql = (DATA_DIR / f'demo_data_{pack}.sql').read_text(encoding='utf-8')
    for statement in STEP_LINKS.findall(sql):
        db_session.execute(text(statement))
    db_session.expire_all()

    for i, (row_id, _wf, _step, on_pass, on_fail) in enumerate(rows):
        row = db_session.get(WorkflowStepDb, row_id)
        assert row.on_pass == on_pass
        assert row.on_fail == ('admin_step' if i == 0 else on_fail)
        assert row.on_pass not in shipped and row.on_fail not in shipped


def test_a_link_to_a_step_an_admin_added_under_that_id_is_kept(db_session):
    from src.db_models.process_workflows import WorkflowStepDb

    gate = '02a00101-0002-4000-8000-000000000001'  # FSI BCBS 239
    _earlier_gate(db_session, gate)
    db_session.add_all([
        WorkflowStepDb(id='02b00102-0002-4000-8000-000000000002', workflow_id=gate,
                       step_id='cro_attest', name='CRO', step_type='approval',
                       on_pass='approve', on_fail='reject', order=1),
        # The admin added the step the shipped links point to
        WorkflowStepDb(id=str(__import__('uuid').uuid4()), workflow_id=gate,
                       step_id='approve', name='Publish note', step_type='notification', order=2),
    ])
    db_session.flush()
    sql = (DATA_DIR / 'demo_data_fsi.sql').read_text(encoding='utf-8')
    for statement in STEP_LINKS.findall(sql):
        db_session.execute(text(statement))
    db_session.expire_all()

    row = db_session.get(WorkflowStepDb, '02b00102-0002-4000-8000-000000000002')
    assert row.on_pass == 'approve'   # a real step now
    assert row.on_fail is None        # still pointed nowhere


def test_the_oldest_hipaa_text_is_upgraded_too(db_session):
    gate_id = '02a00102-0001-4000-8000-000000000002'
    _earlier_gate(db_session, gate_id, description=HIPAA_OLDEST)

    _reload_upgrades(db_session, 'hls')

    row = db_session.get(ProcessWorkflowDb, gate_id)
    assert row.is_active is False
    assert row.description.startswith(EARLIER[gate_id][3])
    assert 'Example only, inactive: activate it' in row.description


@pytest.mark.parametrize('gate_id', sorted(EARLIER))
@pytest.mark.parametrize('edit', [
    {'name': 'Our own gate'},
    {'trigger': '{"type": "on_request_publish", "entity_types": ["data_product"]}'},
    {'description': 'Our own text'},
], ids=['renamed', 're-triggered', 're-described'])
def test_a_gate_an_admin_edited_is_kept(db_session, gate_id, edit):
    _earlier_gate(db_session, gate_id, **edit)

    _reload_upgrades(db_session, EARLIER[gate_id][0])

    row = db_session.get(ProcessWorkflowDb, gate_id)
    assert row.is_active is True
    assert 'Example only' not in row.description


@pytest.mark.parametrize('gate_id', sorted(EARLIER))
def test_a_gate_re_activated_after_this_change_is_kept(db_session, gate_id):
    load_pack_workflows(db_session, DATA_DIR / f'demo_data_{EARLIER[gate_id][0]}.sql')
    row = db_session.get(ProcessWorkflowDb, gate_id)
    row.is_active = True
    db_session.flush()

    _reload_upgrades(db_session, EARLIER[gate_id][0])

    assert db_session.get(ProcessWorkflowDb, gate_id).is_active is True
