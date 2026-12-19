"""Auto-commit of the Git working copy (#259): off by default, on a timer, never
during a Sync All."""
import asyncio
import threading
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.controller import git_auto_commit as auto
from src.controller.git_auto_commit import GitAutoCommitWorker, auto_commit_message, interval_seconds


def test_the_message_sums_up_the_changed_files():
    when = datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)

    message = auto_commit_message([
        'contracts/orders-v1-0-0.yaml', 'contracts/customers-v2-0-0.yaml', 'products/sales-v1-0-0.yaml',
        'config/hr-domain.yaml', 'config/admin-role.yaml', 'config/pii-namespace.yaml', 'README.md',
    ], now=when)

    assert message == (
        'Ontos auto-sync: 7 files changed (2 contracts, 1 domain, 1 other file, 1 product, '
        '1 role, 1 tag namespace) at 2026-12-12 10:00:00 UTC')
    assert auto_commit_message(['products/a.yaml'], now=when) == (
        'Ontos auto-sync: 1 file changed (1 product) at 2026-12-12 10:00:00 UTC')


@pytest.mark.parametrize('value, seconds', [(60, 60), (1, 10), (10 ** 9, 86400), ('x', 60), (None, 60)])
def test_the_interval_is_kept_in_its_range(value, seconds):
    assert interval_seconds(SimpleNamespace(GIT_AUTO_COMMIT_INTERVAL=value)) == seconds


def test_the_setting_is_off_by_default():
    from src.common.config import Settings

    assert Settings.model_fields['GIT_AUTO_COMMIT'].default is False
    assert Settings.model_fields['GIT_AUTO_COMMIT_INTERVAL'].default == 60


def _git(paths):
    git = MagicMock(is_cloned=True)
    git.get_status.return_value = SimpleNamespace(changed_files=[SimpleNamespace(path=p) for p in paths])
    git.commit_and_push.return_value = SimpleNamespace(error_message=None, error_code=None)
    git.requeue_unpushed_commits.return_value = 0
    return git


def _worker(git, settings=None, delivery=None):
    settings = settings or SimpleNamespace(GIT_AUTO_COMMIT=True, GIT_AUTO_COMMIT_INTERVAL=60)
    delivery = delivery or SimpleNamespace(is_syncing=False, git_lock=threading.RLock())
    return GitAutoCommitWorker(settings=lambda: settings, git_service=lambda: git,
                               delivery_service=lambda: delivery)


def test_changes_are_committed_and_pushed_with_the_summary():
    git = _git(['contracts/orders-v1-0-0.yaml', 'products/sales-v1-0-0.yaml'])

    _worker(git).commit_pending()

    (message,), _ = git.commit_and_push.call_args
    assert message.startswith('Ontos auto-sync: 2 files changed (1 contract, 1 product) at ')


def test_nothing_is_committed_without_changes():
    git = _git([])

    assert _worker(git).commit_pending() is None
    git.commit_and_push.assert_not_called()


def test_nothing_is_committed_when_the_setting_is_off_or_the_repository_isnt_cloned():
    git = _git(['contracts/a.yaml'])
    _worker(git, settings=SimpleNamespace(GIT_AUTO_COMMIT=False, GIT_AUTO_COMMIT_INTERVAL=60)).commit_pending()
    git.is_cloned = False
    _worker(git).commit_pending()

    git.commit_and_push.assert_not_called()


def test_a_tick_during_a_sync_all_commits_nothing():
    git = _git(['contracts/a.yaml'])

    _worker(git, delivery=SimpleNamespace(is_syncing=True, git_lock=threading.RLock())).commit_pending()

    git.commit_and_push.assert_not_called()


def test_a_tick_while_files_are_written_commits_nothing():
    git = _git(['contracts/a.yaml'])
    lock = threading.RLock()
    held, release = threading.Event(), threading.Event()

    def writer():
        with lock:
            held.set()
            release.wait(5)

    thread = threading.Thread(target=writer)
    thread.start()
    held.wait(5)
    try:
        _worker(git, delivery=SimpleNamespace(is_syncing=False, git_lock=lock)).commit_pending()
    finally:
        release.set()
        thread.join(5)

    git.commit_and_push.assert_not_called()


def test_a_sync_all_holds_the_lock_a_commit_needs(monkeypatch):
    from src.controller.delivery_service import DeliveryService

    git = MagicMock(is_cloned=True)
    service = DeliveryService(settings=SimpleNamespace(), git_service=git)
    seen = []
    worker = GitAutoCommitWorker(
        settings=lambda: SimpleNamespace(GIT_AUTO_COMMIT=True, GIT_AUTO_COMMIT_INTERVAL=60),
        git_service=lambda: _git(['contracts/a.yaml']), delivery_service=lambda: service,
    )

    def sync_type(*args):
        # A tick in the middle of the sync, from another thread
        thread = threading.Thread(target=lambda: seen.append(worker.commit_pending()))
        thread.start()
        thread.join(5)

    service._sync_all = lambda db: sync_type()
    # Not stopped by is_syncing: by the working-copy lock the sync holds
    monkeypatch.setattr(type(service), 'is_syncing', property(lambda self: False))
    service.sync_all(MagicMock())

    assert seen == [None]


def test_the_timer_commits_after_the_interval(monkeypatch):
    git = _git(['contracts/a.yaml'])
    monkeypatch.setattr(auto, 'interval_seconds', lambda settings: 0.05)

    async def scenario():
        worker = _worker(git)
        worker.attach(asyncio.get_running_loop())
        assert worker.is_running
        await asyncio.sleep(0.3)
        await worker.shutdown()
        return worker

    worker = asyncio.run(scenario())

    assert git.commit_and_push.call_count >= 2
    assert not worker.is_running


def test_the_task_starts_and_stops_when_the_setting_changes(monkeypatch):
    git = _git([])
    settings = SimpleNamespace(GIT_AUTO_COMMIT=False, GIT_AUTO_COMMIT_INTERVAL=60)

    async def scenario():
        worker = _worker(git, settings=settings)
        worker.attach(asyncio.get_running_loop())
        states = [worker.is_running]
        settings.GIT_AUTO_COMMIT = True
        # From a worker thread, as a settings save does
        await asyncio.to_thread(worker.apply_settings)
        await asyncio.sleep(0.05)
        states.append(worker.is_running)
        settings.GIT_AUTO_COMMIT = False
        worker.apply_settings()
        await asyncio.sleep(0.05)
        states.append(worker.is_running)
        await worker.shutdown()
        return states

    assert asyncio.run(scenario()) == [False, True, False]


def test_a_new_interval_applies_from_the_change(monkeypatch):
    git = _git(['contracts/a.yaml'])
    settings = SimpleNamespace(GIT_AUTO_COMMIT=True, GIT_AUTO_COMMIT_INTERVAL=3600)
    monkeypatch.setattr(auto, 'interval_seconds', lambda s: s.GIT_AUTO_COMMIT_INTERVAL)

    async def scenario():
        worker = _worker(git, settings=settings)
        worker.attach(asyncio.get_running_loop())
        await asyncio.sleep(0.05)
        settings.GIT_AUTO_COMMIT_INTERVAL = 0.05
        worker.apply_settings()
        await asyncio.sleep(0.3)
        await worker.shutdown()

    asyncio.run(scenario())

    assert git.commit_and_push.call_count >= 1


def test_the_settings_save_persists_validates_and_applies(db_session, monkeypatch):
    from src.common.config import Settings
    from src.controller.settings_manager import SettingsManager
    from src.repositories.app_settings_repository import app_settings_repo

    applied = []
    monkeypatch.setattr(auto.get_auto_commit_worker(), 'apply_settings', lambda: applied.append(1))
    settings = Settings.model_construct(GIT_AUTO_COMMIT=False, GIT_AUTO_COMMIT_INTERVAL=60)
    manager = SettingsManager.__new__(SettingsManager)
    manager._db = db_session
    manager._settings = settings

    settings.DELIVERY_MODE_INDIRECT = False
    for bad in ({'git_auto_commit_interval': 5}, {'git_auto_commit_interval': 10.9},
                {'git_auto_commit_interval': 'soon'}, {'git_auto_commit': 'maybe'}):
        with pytest.raises(ValueError):
            # Refused before anything is saved: the delivery mode isn't changed either
            manager._update_settings({'delivery_mode_indirect': True, **bad}, [])
    # Unicode digits get the coded message, not int()'s (Isaac review)
    for bad in ('²', '١٢٠'):
        with pytest.raises(ValueError, match='whole number of seconds'):
            manager._update_settings({'git_auto_commit_interval': bad}, [])
    assert settings.DELIVERY_MODE_INDIRECT is False
    assert 'DELIVERY_MODE_INDIRECT' not in app_settings_repo.get_all(db_session)
    manager._update_settings({'git_auto_commit': 'false'}, [])
    assert settings.GIT_AUTO_COMMIT is False
    manager._update_settings({'git_auto_commit': True, 'git_auto_commit_interval': 120}, [])

    assert (settings.GIT_AUTO_COMMIT, settings.GIT_AUTO_COMMIT_INTERVAL) == (True, 120)
    assert app_settings_repo.get_all(db_session)['GIT_AUTO_COMMIT'] == 'true'
    assert app_settings_repo.get_all(db_session)['GIT_AUTO_COMMIT_INTERVAL'] == '120'
    assert applied == [1]


def test_a_status_that_failed_commits_nothing():
    git = _git(['contracts/a.yaml'])
    git.get_status.return_value = SimpleNamespace(changed_files=[], error_message='bad object HEAD')

    assert _worker(git).commit_pending() is None
    git.commit_and_push.assert_not_called()


@pytest.mark.parametrize('value, seconds', [('5', 10), ('100000', 86400), ('abc', 60), ('120', 120)])
def test_an_interval_from_the_environment_is_brought_into_range(value, seconds):
    from src.common.config import Settings

    assert Settings._auto_commit_interval_in_range(value) == seconds


def test_a_commit_whose_push_failed_is_pushed_by_the_next_tick(tmp_path):
    """Without #257 a failed push leaves its commit, and the working copy is clean:
    the next tick takes the unpushed commit back and pushes it."""
    import subprocess

    from src.common.git import GitService

    no_hooks = tmp_path / 'no-hooks'
    no_hooks.mkdir()

    def run(*args, cwd=None):
        return subprocess.run(('git', '-c', f'core.hooksPath={no_hooks}', '-c', 'user.email=t@x',
                               '-c', 'user.name=t', *args), cwd=cwd, check=True,
                              capture_output=True, text=True).stdout

    bare, seed = tmp_path / 'remote.git', tmp_path / 'seed'
    run('init', '--bare', '-b', 'main', str(bare))
    run('init', '-b', 'main', str(seed))
    (seed / 'readme.yaml').write_text('a: 1\n')
    run('add', '.', cwd=seed)
    run('commit', '-m', 'init', cwd=seed)
    run('push', str(bare), 'main', cwd=seed)
    git = GitService(SimpleNamespace(
        DATABRICKS_VOLUME=str(tmp_path / 'volume'), DATABRICKS_CATALOG='main', DATABRICKS_SCHEMA='gov',
        GIT_WORK_DIR=None, GIT_REPO_URL=f'file://{bare}', GIT_BRANCH='main',
        GIT_USERNAME=None, GIT_PASSWORD=None))
    assert git.clone().clone_status.value == 'cloned'
    for key, value in (('core.hooksPath', str(no_hooks)), ('user.email', 'o@x'), ('user.name', 'o')):
        run('config', key, value, cwd=git.repo_dir)
    # A push that failed after its commit
    git.save_text('orders-v1-0-0.yaml', 'v: 1\n', subdir='contracts')
    run('add', '-A', cwd=git.repo_dir)
    run('commit', '-m', 'push failed', cwd=git.repo_dir)
    assert git.get_status().pending_changes_count == 0

    result = _worker(git).commit_pending()

    assert result is not None and not result.error_message
    log = run('log', '--format=%s', 'main', cwd=bare).splitlines()
    assert log[0].startswith('Ontos auto-sync: 1 file changed (1 contract)') and log[1] == 'init'
    assert run('show', 'main:contracts/orders-v1-0-0.yaml', cwd=bare) == 'v: 1\n'
    # Nothing left: the tick after does nothing
    assert _worker(git).commit_pending() is None


def _cloned(tmp_path):
    """A bare remote with one commit, the app's clone of it, and a ``run`` helper."""
    import subprocess

    from src.common.git import GitService

    no_hooks = tmp_path / 'no-hooks'
    no_hooks.mkdir()

    def run(*args, cwd=None):
        return subprocess.run(('git', '-c', f'core.hooksPath={no_hooks}', '-c', 'user.email=t@x',
                               '-c', 'user.name=t', *args), cwd=cwd, check=True,
                              capture_output=True, text=True).stdout

    bare, seed = tmp_path / 'remote.git', tmp_path / 'seed'
    run('init', '--bare', '-b', 'main', str(bare))
    run('init', '-b', 'main', str(seed))
    (seed / 'readme.yaml').write_text('a: 1\n')
    run('add', '.', cwd=seed)
    run('commit', '-m', 'init', cwd=seed)
    run('push', str(bare), 'main', cwd=seed)
    git = GitService(SimpleNamespace(
        DATABRICKS_VOLUME=str(tmp_path / 'volume'), DATABRICKS_CATALOG='main', DATABRICKS_SCHEMA='gov',
        GIT_WORK_DIR=None, GIT_REPO_URL=f'file://{bare}', GIT_BRANCH='main',
        GIT_USERNAME=None, GIT_PASSWORD=None))
    assert git.clone().clone_status.value == 'cloned'
    for key, value in (('core.hooksPath', str(no_hooks)), ('user.email', 'o@x'), ('user.name', 'o')):
        run('config', key, value, cwd=git.repo_dir)
    return git, run, seed, bare


def test_unpushed_commits_on_a_remote_that_moved_on_are_not_taken_back(tmp_path):
    """Isaac review: the remote branch moved ahead (and was fetched) while a local commit
    is unpushed. A soft reset onto it would stage a revert of the remote's commits."""
    git, run, seed, bare = _cloned(tmp_path)
    git.save_text('orders-v1-0-0.yaml', 'v: 1\n', subdir='contracts')
    run('add', '-A', cwd=git.repo_dir)
    run('commit', '-m', 'push failed', cwd=git.repo_dir)
    # Someone else pushes, and the working copy fetches it
    run('pull', str(bare), 'main', cwd=seed)
    (seed / 'other.yaml').write_text('b: 2\n')
    run('add', '.', cwd=seed)
    run('commit', '-m', 'remote change', cwd=seed)
    run('push', str(bare), 'main', cwd=seed)
    run('fetch', 'origin', cwd=git.repo_dir)
    head = run('rev-parse', 'HEAD', cwd=git.repo_dir)

    assert git.requeue_unpushed_commits() == 0

    assert run('rev-parse', 'HEAD', cwd=git.repo_dir) == head
    assert run('diff', '--cached', '--name-only', cwd=git.repo_dir) == ''


def test_unpushed_commits_are_not_taken_back_during_a_rebase(tmp_path):
    """Isaac review: a leftover rebase (detached HEAD) is the abort's to undo, not the requeue's."""
    git, run, _seed, _bare = _cloned(tmp_path)
    git.save_text('orders-v1-0-0.yaml', 'v: 1\n', subdir='contracts')
    run('add', '-A', cwd=git.repo_dir)
    run('commit', '-m', 'local', cwd=git.repo_dir)
    run('checkout', '--detach', cwd=git.repo_dir)

    assert git.requeue_unpushed_commits() == 0
    assert run('diff', '--cached', '--name-only', cwd=git.repo_dir) == ''
