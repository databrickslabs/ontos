"""Git Sync All writes access-policy releases (#258): the files Indirect delivery wrote, unchanged.

Releases are immutable deployment records. Sync All writes the release file that
the release's last Indirect delivery wrote, with the same content, so a Sync All
after a delivery (or a second one) changes nothing. It never adds a file for a
release that wasn't delivered to Git, because the CI that applies the repository
would then apply a draft, or a release that shipped Direct only, again.
"""
import subprocess
from types import SimpleNamespace

import yaml
import pytest
from sqlalchemy.orm import Session

from src.common.git import GitService
from src.controller.delivery_service import DeliveryMode, DeliveryService
from src.db_models.access_policies import AccessPolicyReleaseDb
from src.file_models import FileModelRegistry
from src.file_models.access_policies import (
    GIT_SNAPSHOT_KEY,
    AccessPolicyReleaseFileModel,
    releases_in_git,
)

from src.tests.integration.test_access_policy_releases import (  # noqa: F401  (fixtures)
    ADMIN,
    AUTHOR,
    SALES,
    Delivery,
    FakeGit,
    FakeGrants,
    _active_policy,
    _approved_release,
    policies,
    rm,
)

MODEL = AccessPolicyReleaseFileModel


def _document(record):
    return MODEL.wrap_as_resource(record, MODEL.to_yaml_dict(record))


def _as_read_back(document):
    """The document as Sync All reads the file back (``save_yaml`` dumps, Sync All ``safe_load``s)."""
    return yaml.safe_load(yaml.dump(document, default_flow_style=False, sort_keys=False, allow_unicode=True))


def _reloaded(db: Session):
    db.flush()
    db.expire_all()  # updated_at moves on every flush of the row; the file must not


def test_the_fetcher_returns_the_release_as_its_indirect_delivery_wrote_it(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    git = FakeGit()
    release = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                         Delivery([DeliveryMode.INDIRECT], git=git))
    (subdir, filename, written), = git.saved
    # The release moves on after the delivery: confirmed applied, so status, ledger and timestamps change
    rm.confirm_applied(db_session, release.id, ADMIN, "merged PR #42")
    _reloaded(db_session)

    record, = releases_in_git(db_session)

    assert (MODEL.SUBDIRECTORY, MODEL.get_filename(record)) == (subdir, filename)
    assert _document(record) == _as_read_back(written)
    assert _document(record)["metadata"]["id"] == release.id


def test_a_redelivery_is_what_sync_all_writes_afterwards(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    release = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                         Delivery([DeliveryMode.DIRECT], FakeGrants(fail_on={"main.sales.orders"})))
    assert releases_in_git(db_session) == []  # shipped Direct only: no Git file

    git = FakeGit()
    rm.deliver(db_session, release.id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=git))
    _reloaded(db_session)

    record, = releases_in_git(db_session)
    assert _document(record) == _as_read_back(git.saved[-1][2])
    # The remaining change only, as delivered; not the release's compile-time diff
    assert [g["securable_name"] for g in _document(record)["spec"]["changes"]["grant"]] == ["main.sales.orders"]


def test_a_later_direct_only_redelivery_does_not_change_what_sync_all_writes(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    git = FakeGit()
    release = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                         Delivery([DeliveryMode.INDIRECT], git=git))
    # A Direct-only re-delivery that re-based the release: new plan and source policies, no Git write
    row = db_session.get(AccessPolicyReleaseDb, release.id)
    row.plan = rm.compile(db_session, row.target, include_deprecated=True)["plan"]  # what the re-base recompiled
    other = _active_policy(policies, db_session, SALES, name="Another")  # still in force: a stale source is refused
    row.source_policies = [{"id": other.id, "name": "Another"}]
    row.notes = "edited later"
    rm.deliver(db_session, release.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    _reloaded(db_session)

    record, = releases_in_git(db_session)
    assert _document(record) == _as_read_back(git.saved[0][2])


def test_releases_not_delivered_to_git_are_not_exported(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    draft = rm.create_release(db_session, "uc", AUTHOR)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    _reloaded(db_session)

    db_session.refresh(draft)
    assert draft.delivered_at is None and not draft.delivery_results
    assert releases_in_git(db_session) == []


def test_a_failed_git_write_is_not_a_git_delivery(policies, rm, db_session: Session):
    class BrokenGit(FakeGit):
        def save_yaml(self, filename, data, subdir=None):
            return False

    _active_policy(policies, db_session, SALES)
    release = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                         Delivery([DeliveryMode.INDIRECT], git=BrokenGit()))

    assert GIT_SNAPSHOT_KEY not in release.delivery_results[-1]
    assert releases_in_git(db_session) == []


def test_a_discarded_release_leaves_git(policies, rm, db_session: Session):
    """A discarded release is no longer meant to ship: Sync All drops its file (an orphan), so a CI that applies the
    repository can't apply it again (#1085 review)."""
    _active_policy(policies, db_session, SALES)
    git = FakeGit()
    release = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                         Delivery([DeliveryMode.INDIRECT], git=git))
    rm.change_status(db_session, release.id, "discarded", ADMIN)
    _reloaded(db_session)

    assert releases_in_git(db_session) == []


def test_a_release_git_delivered_before_the_snapshot_was_stored_is_still_exported(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    release = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                         Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    row = db_session.get(AccessPolicyReleaseDb, release.id)
    row.delivery_results = [{k: v for k, v in e.items() if k != GIT_SNAPSHOT_KEY} for e in row.delivery_results]
    _reloaded(db_session)

    # Not deleted as an orphan: written from the row, the closest record there is
    record, = releases_in_git(db_session)
    assert record.id == release.id


def test_the_fetcher_is_registered_with_sync_all():
    if not hasattr(FileModelRegistry, "register_fetcher"):
        pytest.skip("no Sync All fetcher registry before Git Sync All (#258)")
    assert FileModelRegistry.get_fetcher(MODEL.ENTITY_TYPE) is releases_in_git


@pytest.fixture
def cloned(tmp_path) -> GitService:
    """A working copy of an empty repository, the way the Git settings clone one."""
    no_hooks = tmp_path / 'no-hooks'
    no_hooks.mkdir()

    def run(*args, cwd=None):
        subprocess.run(('git', '-c', f'core.hooksPath={no_hooks}', '-c', 'user.email=t@example.com',
                        '-c', 'user.name=t', *args), cwd=cwd, check=True, capture_output=True)

    bare, seed = tmp_path / 'remote.git', tmp_path / 'seed'
    run('init', '--bare', '-b', 'main', str(bare))
    run('init', '-b', 'main', str(seed))
    (seed / 'README.md').write_text('governance\n')
    run('add', '.', cwd=seed)
    run('commit', '-m', 'init', cwd=seed)
    run('push', str(bare), 'main', cwd=seed)
    service = GitService(SimpleNamespace(
        DATABRICKS_VOLUME=str(tmp_path / 'volume'), DATABRICKS_CATALOG='main', DATABRICKS_SCHEMA='gov',
        GIT_WORK_DIR=None, GIT_REPO_URL=f'file://{bare}', GIT_BRANCH='main',
        GIT_USERNAME=None, GIT_PASSWORD=None,
    ))
    assert service.clone().clone_status.value == 'cloned'
    return service


def test_sync_all_after_a_delivery_changes_no_release_file(policies, rm, db_session: Session, cloned):
    if not hasattr(DeliveryService, "sync_all"):
        pytest.skip("no Sync All before Git Sync All (#258)")

    class GitDelivery(Delivery):
        def __init__(self, modes, grants=None):
            super().__init__(modes, grants=grants, git=cloned)

    _active_policy(policies, db_session, SALES)
    delivered = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                           GitDelivery([DeliveryMode.INDIRECT]))
    path = f"{MODEL.SUBDIRECTORY}/{MODEL.get_filename(delivered)}"
    written = (cloned.repo_dir / path).read_text()
    rm.confirm_applied(db_session, delivered.id, ADMIN, "merged PR #42")
    # A later release that shipped Direct only: no file in Git, and Sync All adds none
    _active_policy(policies, db_session, {"permission": [
        {"target": "uc:main.sales.customers", "action": "read", "assignee": "group:analysts"}]}, name="Customers")
    direct = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                        GitDelivery([DeliveryMode.DIRECT], grants=FakeGrants()))
    _reloaded(db_session)
    service = DeliveryService(settings=SimpleNamespace(), git_service=cloned)

    first = service.sync_all(db_session)
    second = service.sync_all(db_session)

    releases = [p for p in first.written + first.deleted + second.written + second.deleted
                if p.startswith(MODEL.SUBDIRECTORY)]
    assert releases == [] and first.errors == [] and second.errors == []
    assert first.by_type[MODEL.ENTITY_TYPE]["unchanged"] == 1
    assert (cloned.repo_dir / path).read_text() == written
    assert not (cloned.repo_dir / MODEL.SUBDIRECTORY / MODEL.get_filename(direct)).exists()
