"""A push rebases onto the remote branch first (#257).

``commit_and_push`` pushed without pulling: once the remote had a commit the
working copy didn't, the push was rejected, and the rejection wasn't noticed
(GitPython's ``push`` doesn't raise), so the status said pushed while the
remote never got the commit. Now it runs ``git pull --rebase`` before the push;
a conflict aborts the rebase and is a coded ``git_push_conflict``, and a
failed push leaves the changes pending instead of in a local commit no later
push would send.
"""
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import git as gitpython
import pytest

from src.common.git import GIT_PUSH_CONFLICT, GIT_PUSH_REJECTED, GitService


@pytest.fixture
def run(tmp_path):
    """git with an empty hooks directory and an identity, for the throwaway repos."""
    no_hooks = tmp_path / 'no-hooks'
    no_hooks.mkdir()

    def run(*args, cwd=None):
        return subprocess.run(
            ('git', '-c', f'core.hooksPath={no_hooks}', '-c', 'user.email=t@example.com',
             '-c', 'user.name=t', *args),
            cwd=cwd, check=True, capture_output=True, text=True,
        ).stdout
    return run


def _remote(tmp_path: Path, run, seeded: bool = True) -> Path:
    bare = tmp_path / 'remote.git'
    run('init', '--bare', '-b', 'main', str(bare))
    if seeded:
        seed = tmp_path / 'seed'
        run('init', '-b', 'main', str(seed))
        (seed / 'contracts').mkdir()
        (seed / 'contracts' / 'orders.yaml').write_text('version: 1\n')
        run('add', '.', cwd=seed)
        run('commit', '-m', 'init', cwd=seed)
        run('push', str(bare), 'main', cwd=seed)
    return bare


def _service(tmp_path: Path, bare: Path, run) -> GitService:
    settings = SimpleNamespace(
        DATABRICKS_VOLUME=str(tmp_path / 'volume'), DATABRICKS_CATALOG='main',
        DATABRICKS_SCHEMA='gov', GIT_WORK_DIR=None, GIT_REPO_URL=f'file://{bare}',
        GIT_BRANCH='main', GIT_USERNAME=None, GIT_PASSWORD=None,
    )
    service = GitService(settings)
    assert service.clone().clone_status.value == 'cloned'
    for key, value in (('core.hooksPath', str(tmp_path / 'no-hooks')),
                       ('user.email', 'ontos@example.com'), ('user.name', 'ontos')):
        run('config', key, value, cwd=service.repo_dir)
    return service


def _push_from_elsewhere(tmp_path: Path, bare: Path, run, path: str, text: str) -> None:
    other = tmp_path / 'other'
    if not other.exists():
        run('clone', str(bare), str(other))
    run('pull', cwd=other)
    target = other / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    run('add', '.', cwd=other)
    run('commit', '-m', f'edit {path}', cwd=other)
    run('push', 'origin', 'main', cwd=other)


def _remote_log(bare: Path, run) -> list:
    return run('log', '--format=%s', 'main', cwd=bare).split('\n')[:-1]


def test_a_push_to_a_remote_that_moved_on_rebases_and_pushes(tmp_path, run):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    _push_from_elsewhere(tmp_path, bare, run, 'products/sales.yaml', 'name: sales\n')
    service.save_text('orders.yaml', 'version: 2\n', subdir='contracts')

    status = service.commit_and_push('Ontos change')

    assert status.error_message is None
    assert _remote_log(bare, run) == ['Ontos change', 'edit products/sales.yaml', 'init']
    assert status.pending_changes_count == 0
    assert (service.repo_dir / 'products' / 'sales.yaml').exists()


def test_a_conflict_aborts_the_rebase_and_is_a_coded_error(tmp_path, run):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    _push_from_elsewhere(tmp_path, bare, run, 'contracts/orders.yaml', 'version: remote\n')
    service.save_text('orders.yaml', 'version: ontos\n', subdir='contracts')

    status = service.commit_and_push('Ontos change')

    assert status.error_code == GIT_PUSH_CONFLICT
    assert status.error_params == {'branch': 'main', 'files': 'contracts/orders.yaml', 'count': 1}
    assert 'conflict' in status.error_message
    git_dir = service.repo_dir / '.git'
    assert not (git_dir / 'rebase-merge').exists() and not (git_dir / 'rebase-apply').exists()
    # Nothing pushed, and the change still pending in the working copy
    assert _remote_log(bare, run) == ['edit contracts/orders.yaml', 'init']
    assert (service.repo_dir / 'contracts' / 'orders.yaml').read_text() == 'version: ontos\n'
    pending = service.get_status()
    assert [(f.path, f.change_type) for f in pending.changed_files] == [('contracts/orders.yaml', 'modified')]


def test_after_the_conflict_is_resolved_in_the_remote_the_push_goes_through(tmp_path, run):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    _push_from_elsewhere(tmp_path, bare, run, 'contracts/orders.yaml', 'version: remote\n')
    service.save_text('orders.yaml', 'version: ontos\n', subdir='contracts')
    assert service.commit_and_push('Ontos change').error_code == GIT_PUSH_CONFLICT
    # Someone takes the app's version in the remote
    _push_from_elsewhere(tmp_path, bare, run, 'contracts/orders.yaml', 'version: ontos\n')
    service.save_text('notes.yaml', 'a: 1\n', subdir='contracts')

    status = service.commit_and_push('Ontos change, again')

    assert status.error_message is None
    assert _remote_log(bare, run)[0] == 'Ontos change, again'
    assert run('show', 'main:contracts/notes.yaml', cwd=bare) == 'a: 1\n'


def test_the_first_push_to_an_empty_remote_creates_the_branch(tmp_path, run):
    bare = _remote(tmp_path, run, seeded=False)
    service = _service(tmp_path, bare, run)
    service.save_text('orders.yaml', 'version: 1\n', subdir='contracts')

    status = service.commit_and_push('First export')

    assert status.error_message is None
    # The clone of an empty remote made its first commit
    assert _remote_log(bare, run) == ['First export', 'Initial commit from Ontos']


def test_a_push_the_remote_refuses_is_coded_and_keeps_the_changes_pending(tmp_path, run):
    bare = _remote(tmp_path, run)
    # Its own hooks: a global core.hooksPath would replace them
    run('config', 'core.hooksPath', str(bare / 'hooks'), cwd=bare)
    hook = bare / 'hooks' / 'pre-receive'
    hook.write_text('#!/bin/sh\necho "protected branch" >&2\nexit 1\n')
    hook.chmod(0o755)
    service = _service(tmp_path, bare, run)
    service.save_text('orders.yaml', 'version: 2\n', subdir='contracts')

    status = service.commit_and_push('Ontos change')

    assert status.error_code == GIT_PUSH_REJECTED
    assert _remote_log(bare, run) == ['init']
    # The commit is undone: a second push commits the change again
    assert service.get_status().pending_changes_count == 1
    hook.unlink()
    assert service.commit_and_push('Ontos change').error_message is None
    assert _remote_log(bare, run) == ['Ontos change', 'init']


def test_nothing_to_commit_pushes_nothing(tmp_path, run):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)

    status = service.commit_and_push()

    assert status.error_message == 'No changes to commit'
    assert _remote_log(bare, run) == ['init']


def test_the_pull_runs_before_the_push():
    """With a mocked repository: ``pull --rebase`` comes first, then the push."""
    service = GitService.__new__(GitService)
    service._settings = SimpleNamespace(GIT_BRANCH='main', GIT_REPO_URL='file:///r.git',
                                        GIT_USERNAME=None, GIT_PASSWORD=None)
    service._clone_status = MagicMock(value='cloned')
    service._repo = repo = MagicMock()
    service._repo_dir = Path('/nowhere')
    service._volume_export_path = None
    service._volume_sync_failures = {}
    service._last_sync = None
    service._set_error = MagicMock()
    order = []
    repo.git.ls_remote.return_value = 'abc\trefs/heads/main'
    repo.git.pull.side_effect = lambda *args: order.append(('pull',) + args)
    origin = repo.remote.return_value
    origin.push.side_effect = lambda branch: order.append(('push', branch)) or MagicMock()

    with patch.object(GitService, 'is_cloned', True), \
            patch.object(GitService, 'get_status', return_value=SimpleNamespace(error_message=None)), \
            patch.object(gitpython.Actor, 'committer', return_value=gitpython.Actor('o', 'o@x')):
        service.commit_and_push('m')

    assert order == [('pull', '--rebase', 'origin', 'main'), ('push', 'main')]


def test_a_push_refused_after_a_rebase_keeps_only_the_apps_change_pending(tmp_path, run):
    bare = _remote(tmp_path, run)
    run('config', 'core.hooksPath', str(bare / 'hooks'), cwd=bare)
    service = _service(tmp_path, bare, run)
    _push_from_elsewhere(tmp_path, bare, run, 'products/sales.yaml', 'name: sales\n')
    hook = bare / 'hooks' / 'pre-receive'
    hook.write_text('#!/bin/sh\nexit 1\n')
    hook.chmod(0o755)
    service.save_text('orders.yaml', 'version: 2\n', subdir='contracts')

    status = service.commit_and_push('Ontos change')

    assert status.error_code == GIT_PUSH_REJECTED
    # Rebased onto the remote's commit, then undone: the remote's file isn't a local change
    pending = service.get_status()
    assert [(f.path, f.change_type) for f in pending.changed_files] == [('contracts/orders.yaml', 'modified')]
    assert run('log', '--format=%s', cwd=service.repo_dir).split('\n')[0] == 'edit products/sales.yaml'


def test_a_remote_that_moves_between_the_pull_and_the_push_is_rebased_onto_again(tmp_path, run, monkeypatch):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    real_rebase = service._rebase_onto_remote
    calls = []

    def rebase_then_someone_pushes(branch):
        real_rebase(branch)
        calls.append(branch)
        if len(calls) == 1:
            _push_from_elsewhere(tmp_path, bare, run, 'products/late.yaml', 'name: late\n')

    monkeypatch.setattr(service, '_rebase_onto_remote', rebase_then_someone_pushes)
    service.save_text('orders.yaml', 'version: 2\n', subdir='contracts')

    status = service.commit_and_push('Ontos change')

    assert status.error_message is None
    assert len(calls) == 2
    assert _remote_log(bare, run) == ['Ontos change', 'edit products/late.yaml', 'init']


def _commit_locally(service, run, text: str) -> None:
    """A commit of the app's that a run stopped before pushing."""
    service.save_text('orders.yaml', text, subdir='contracts')
    run('commit', '-am', 'Ontos change, not pushed', cwd=service.repo_dir)


def test_a_rebase_left_by_an_earlier_run_is_aborted_before_the_commit(tmp_path, run):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    _commit_locally(service, run, 'version: 2\n')
    _push_from_elsewhere(tmp_path, bare, run, 'products/sales.yaml', 'name: sales\n')
    run('fetch', 'origin', cwd=service.repo_dir)
    # A real rebase that stopped half way: on the app's commit, HEAD detached
    run('-c', 'sequence.editor=perl -pi -e "s/^pick/edit/"', 'rebase', '-i', 'origin/main', cwd=service.repo_dir)
    assert (service.repo_dir / '.git' / 'rebase-merge').exists()
    # Deliveries since: a tracked file changed, a new file
    service.save_text('orders.yaml', 'version: 3\n', subdir='contracts')
    service.save_text('new.yaml', 'name: new\n', subdir='products')

    status = service.commit_and_push('Ontos change')

    assert status.error_message is None, status.error_message
    git_dir = service.repo_dir / '.git'
    assert not (git_dir / 'rebase-merge').exists() and not (git_dir / 'rebase-apply').exists()
    assert _remote_log(bare, run) == ['Ontos change', 'Ontos change, not pushed',
                                      'edit products/sales.yaml', 'init']
    # Nothing written during the leftover rebase is lost
    assert run('show', 'main:contracts/orders.yaml', cwd=bare) == 'version: 3\n'
    assert run('show', 'main:products/new.yaml', cwd=bare) == 'name: new\n'
    assert run('rev-parse', '--abbrev-ref', 'HEAD', cwd=service.repo_dir).strip() == 'main'


def test_a_rebase_left_on_a_conflict_is_aborted_and_new_files_are_kept(tmp_path, run):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    _commit_locally(service, run, 'version: ontos\n')
    _push_from_elsewhere(tmp_path, bare, run, 'contracts/orders.yaml', 'version: remote\n')
    with pytest.raises(subprocess.CalledProcessError):
        run('pull', '--rebase', 'origin', 'main', cwd=service.repo_dir)
    assert (service.repo_dir / '.git' / 'rebase-merge').exists()
    service.save_text('new.yaml', 'name: new\n', subdir='products')

    status = service.commit_and_push('Ontos change')

    # The app's commit still conflicts with the remote: a conflict of this push
    assert status.error_code == GIT_PUSH_CONFLICT
    git_dir = service.repo_dir / '.git'
    assert not (git_dir / 'rebase-merge').exists() and not (git_dir / 'rebase-apply').exists()
    assert (service.repo_dir / 'products' / 'new.yaml').read_text() == 'name: new\n'
    assert '<<<<<<<' not in (service.repo_dir / 'contracts' / 'orders.yaml').read_text()


def test_a_file_written_during_a_push_waits_for_it(tmp_path, run, monkeypatch):
    """The push runs in a worker thread: a delivery's write in another thread
    waits for it, rather than land half way through its rebase."""
    import threading

    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    real_rebase = service._rebase_onto_remote
    in_rebase, events = threading.Event(), []

    def slow_rebase(branch):
        in_rebase.set()
        threading.Event().wait(0.3)
        real_rebase(branch)
        events.append('rebased')

    monkeypatch.setattr(service, '_rebase_onto_remote', slow_rebase)
    service.save_text('orders.yaml', 'version: 2\n', subdir='contracts')
    pusher = threading.Thread(target=lambda: events.append(service.commit_and_push('Ontos change').error_message))
    pusher.start()
    assert in_rebase.wait(5)

    service.save_text('late.yaml', 'name: late\n', subdir='products')
    events.append('written')
    pusher.join(5)

    assert events == ['rebased', None, 'written']
    # Not in the push: still pending for the next one
    assert [f.path for f in service.get_status().changed_files] == ['products/late.yaml']


# --- #1956 follow-up: changes made during a leftover rebase that don't apply -------

def _leftover_rebase_with_a_clashing_delivery(tmp_path, run):
    """A rebase left stopped half way on top of a remote commit that rewrote
    contracts/orders.yaml, and a delivery since that rewrote the same line."""
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    service.save_text('sales.yaml', 'name: sales\n', subdir='products')
    run('add', '.', cwd=service.repo_dir)
    run('commit', '-m', 'Ontos change, not pushed', cwd=service.repo_dir)
    _push_from_elsewhere(tmp_path, bare, run, 'contracts/orders.yaml', 'version: remote\n')
    run('fetch', 'origin', cwd=service.repo_dir)
    run('-c', 'sequence.editor=perl -pi -e "s/^pick/edit/"', 'rebase', '-i', 'origin/main', cwd=service.repo_dir)
    assert (service.repo_dir / '.git' / 'rebase-merge').exists()
    # On the detached HEAD the file is the remote's; the delivery rewrites that line
    service.save_text('orders.yaml', 'version: 3\n', subdir='contracts')
    return bare, service


def test_changes_that_do_not_apply_after_the_abort_fail_the_push_coded(tmp_path, run):
    from src.common.git import GIT_LEFTOVER_REBASE_CONFLICT

    bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    remote_before = _remote_log(bare, run)

    status = service.commit_and_push('Ontos change')

    assert status.error_code == GIT_LEFTOVER_REBASE_CONFLICT, status.error_message
    assert status.error_params['files'] == 'contracts/orders.yaml'
    assert status.error_params['count'] == 1
    # Nothing was pushed
    assert _remote_log(bare, run) == remote_before
    # The changes are kept: the snapshot under refs/stash, the working copy not reset
    snapshot = status.error_params['snapshot']
    assert run('rev-parse', 'refs/stash', cwd=service.repo_dir).strip() == snapshot
    assert 'version: 3' in run('show', f'{snapshot}:contracts/orders.yaml', cwd=service.repo_dir)
    assert 'version: 3' in (service.repo_dir / 'contracts' / 'orders.yaml').read_text()
    git_dir = service.repo_dir / '.git'
    assert not (git_dir / 'rebase-merge').exists() and not (git_dir / 'rebase-apply').exists()


def test_a_push_refuses_while_those_changes_are_unresolved(tmp_path, run):
    """The next push doesn't commit the conflict markers: it fails the same way."""
    from src.common.git import GIT_LEFTOVER_REBASE_CONFLICT

    bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    first = service.commit_and_push('Ontos change')
    remote_before = _remote_log(bare, run)

    again = service.commit_and_push('Ontos change')

    assert again.error_code == GIT_LEFTOVER_REBASE_CONFLICT
    assert again.error_params['files'] == 'contracts/orders.yaml'
    assert again.error_params['snapshot'] == first.error_params['snapshot']
    assert _remote_log(bare, run) == remote_before
    assert '<<<<<<<' not in run('show', 'main:contracts/orders.yaml', cwd=bare)


def test_the_push_route_answers_409_with_the_coded_error(tmp_path, run):
    import asyncio

    from fastapi import HTTPException

    from src.common.git import GIT_LEFTOVER_REBASE_CONFLICT
    from src.routes import settings_routes

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    with patch('src.common.git.get_git_service', return_value=service), \
            pytest.raises(HTTPException) as answered:
        from fastapi import BackgroundTasks
        asyncio.run(settings_routes.push_git_repository(
            request=MagicMock(), background_tasks=BackgroundTasks(), db=MagicMock(),
            audit_manager=MagicMock(),
            current_user=SimpleNamespace(username='admin', email='admin@example.com'),
            commit_message=None, manager=MagicMock(), _=True,
        ))

    assert answered.value.status_code == 409
    assert answered.value.detail['code'] == GIT_LEFTOVER_REBASE_CONFLICT
    assert answered.value.detail['params']['files'] == 'contracts/orders.yaml'


def test_the_leftover_rebase_conflict_is_translated_in_every_locale():
    import json

    from src.common.git import GIT_LEFTOVER_REBASE_CONFLICT

    locales = Path(__file__).resolve().parents[4] / 'frontend' / 'src' / 'i18n' / 'locales'
    files = sorted(locales.glob('*/settings.json'))
    assert len(files) == 8
    for path in files:
        text = json.loads(path.read_text())['git']['errors'].get(GIT_LEFTOVER_REBASE_CONFLICT, '')
        assert all(f'{{{{{p}}}}}' in text for p in ('branch', 'files', 'snapshot')), path
        assert not text.startswith('__TODO__'), path


# --- Isaac review of the follow-up ------------------------------------------------

def test_a_later_delivery_of_the_file_resolves_the_kept_conflict(tmp_path, run):
    """The conflict isn't stuck in the index: once the file has no conflict markers
    (a delivery rewrites the whole file), the next push takes it."""
    from src.common.git import GIT_LEFTOVER_REBASE_CONFLICT

    bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    assert service.commit_and_push('Ontos change').error_code == GIT_LEFTOVER_REBASE_CONFLICT
    # The status still reads with unmerged files
    assert service.get_status().pending_changes_count >= 1

    service.save_text('orders.yaml', 'version: remote\n', subdir='contracts')
    status = service.commit_and_push('Ontos change')

    assert status.error_message is None, status.error_message
    assert run('show', 'main:products/sales.yaml', cwd=bare) == 'name: sales\n'
    assert '<<<<<<<' not in run('show', 'main:contracts/orders.yaml', cwd=bare)
    # The kept snapshot is let go once its conflict is resolved and pushed
    assert 'leftover rebase' not in run('stash', 'list', cwd=service.repo_dir)
    assert not (service.repo_dir / '.git' / 'ontos-kept-snapshot').exists()


def test_a_file_that_still_has_conflict_markers_keeps_the_push_refused(tmp_path, run):
    from src.common.git import GIT_LEFTOVER_REBASE_CONFLICT

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    first = service.commit_and_push('Ontos change')
    assert '<<<<<<<' in (service.repo_dir / 'contracts' / 'orders.yaml').read_text()

    again = service.commit_and_push('Ontos change')

    assert again.error_code == GIT_LEFTOVER_REBASE_CONFLICT
    assert again.error_params['snapshot'] == first.error_params['snapshot']


def test_a_failed_stash_store_still_fails_the_push_coded(tmp_path, run, monkeypatch):
    from src.common.git import GIT_LEFTOVER_REBASE_CONFLICT

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    git_class = type(service._repo.git)
    real = git_class._call_process

    def call(self, method, *args, **kwargs):
        if method == 'stash' and args and args[0] == 'store':
            raise gitpython.GitCommandError('git stash store', 1)
        return real(self, method, *args, **kwargs)

    monkeypatch.setattr(git_class, '_call_process', call)

    status = service.commit_and_push('Ontos change')

    assert status.error_code == GIT_LEFTOVER_REBASE_CONFLICT
    assert status.error_params['snapshot']  # still named, as a commit


# --- #2092 follow-up: a re-clone never deletes a kept leftover-rebase change -------

def test_a_clone_is_refused_while_a_leftover_rebase_change_is_kept(tmp_path, run):
    from src.common.git import GIT_CLONE_LEFTOVER_REBASE_KEPT, GIT_LEFTOVER_REBASE_CONFLICT

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    pushed = service.commit_and_push('Ontos change')
    assert pushed.error_code == GIT_LEFTOVER_REBASE_CONFLICT
    snapshot = pushed.error_params['snapshot']

    status = service.clone()

    assert status.error_code == GIT_CLONE_LEFTOVER_REBASE_KEPT, status.error_message
    assert status.error_params == {'ref': 'stash@{0}'}
    # The working copy is as it was: still cloned, the kept ref and the conflict there
    assert status.clone_status.value == 'cloned' and service.is_cloned
    assert run('rev-parse', 'stash@{0}', cwd=service.repo_dir).strip() == snapshot
    assert 'version: 3' in run('show', f'{snapshot}:contracts/orders.yaml', cwd=service.repo_dir)
    assert '<<<<<<<' in (service.repo_dir / 'contracts' / 'orders.yaml').read_text()
    assert (service.repo_dir / '.git' / 'ontos-kept-snapshot').read_text().strip() == snapshot


def test_a_clone_is_refused_after_a_restart_too(tmp_path, run):
    """A new service (the app restarted) on the same working copy refuses as well."""
    from src.common.git import GIT_CLONE_LEFTOVER_REBASE_KEPT

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    service.commit_and_push('Ontos change')

    restarted = GitService(service._settings)
    status = restarted.clone()

    assert status.error_code == GIT_CLONE_LEFTOVER_REBASE_KEPT
    assert run('stash', 'list', cwd=service.repo_dir).count('leftover rebase') == 1


def test_a_clone_works_without_a_kept_ref(tmp_path, run):
    bare = _remote(tmp_path, run)
    service = _service(tmp_path, bare, run)
    (service.repo_dir / 'stray.txt').write_text('local only\n')

    status = service.clone()

    assert status.clone_status.value == 'cloned' and status.error_code is None, status.error_message
    assert not (service.repo_dir / 'stray.txt').exists()  # a fresh clone


def test_a_clone_works_once_the_kept_change_is_discarded(tmp_path, run):
    """Discarded in the repository: the stash entry dropped and the conflict reset."""
    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    service.commit_and_push('Ontos change')
    run('stash', 'drop', 'stash@{0}', cwd=service.repo_dir)
    run('reset', '--hard', cwd=service.repo_dir)

    status = service.clone()

    assert status.clone_status.value == 'cloned' and status.error_code is None, status.error_message


def test_a_clone_is_refused_while_the_conflict_is_there_even_with_the_entry_dropped(tmp_path, run):
    from src.common.git import GIT_CLONE_LEFTOVER_REBASE_KEPT

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    snapshot = service.commit_and_push('Ontos change').error_params['snapshot']
    run('stash', 'drop', 'stash@{0}', cwd=service.repo_dir)

    status = service.clone()

    assert status.error_code == GIT_CLONE_LEFTOVER_REBASE_KEPT
    assert status.error_params == {'ref': snapshot}


def test_the_clone_route_answers_400_with_the_coded_refusal(tmp_path, run):
    import asyncio

    from fastapi import BackgroundTasks, HTTPException

    from src.common.git import GIT_CLONE_LEFTOVER_REBASE_KEPT
    from src.routes import settings_routes

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    service.commit_and_push('Ontos change')
    with patch('src.common.git.get_git_service', return_value=service), \
            pytest.raises(HTTPException) as answered:
        asyncio.run(settings_routes.clone_git_repository(
            request=MagicMock(), background_tasks=BackgroundTasks(), db=MagicMock(),
            audit_manager=MagicMock(),
            current_user=SimpleNamespace(username='admin', email='admin@example.com'),
            manager=MagicMock(), _=True,
        ))

    assert answered.value.status_code == 400
    assert answered.value.detail['code'] == GIT_CLONE_LEFTOVER_REBASE_KEPT
    assert answered.value.detail['params'] == {'ref': 'stash@{0}'}


def test_the_clone_refusal_is_translated_in_every_locale():
    import json

    from src.common.git import GIT_CLONE_LEFTOVER_REBASE_KEPT

    locales = Path(__file__).resolve().parents[4] / 'frontend' / 'src' / 'i18n' / 'locales'
    files = sorted(locales.glob('*/settings.json'))
    assert len(files) == 8
    for path in files:
        text = json.loads(path.read_text())['git']['errors'].get(GIT_CLONE_LEFTOVER_REBASE_KEPT, '')
        assert '{{ref}}' in text and not text.startswith('__TODO__'), path


def test_a_clone_is_refused_while_the_resolution_is_not_pushed(tmp_path, run):
    """Isaac: the entry dropped and the conflict resolved and staged, not pushed yet."""
    from src.common.git import GIT_CLONE_LEFTOVER_REBASE_KEPT

    _bare, service = _leftover_rebase_with_a_clashing_delivery(tmp_path, run)
    snapshot = service.commit_and_push('Ontos change').error_params['snapshot']
    run('stash', 'drop', 'stash@{0}', cwd=service.repo_dir)
    (service.repo_dir / 'contracts' / 'orders.yaml').write_text('version: 3\n')
    run('add', 'contracts/orders.yaml', cwd=service.repo_dir)

    status = service.clone()

    assert status.error_code == GIT_CLONE_LEFTOVER_REBASE_KEPT
    assert status.error_params == {'ref': snapshot}
    assert (service.repo_dir / 'contracts' / 'orders.yaml').read_text() == 'version: 3\n'
