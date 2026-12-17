"""The suite's git calls ignore the developer's own git config.

``_hermetic_git_config`` (``src/tests/conftest.py``) gives the suite a global
git config of its own, for the git CLI and GitPython, and no user or system
one: a developer's global ``core.hooksPath`` with a failing hook, or no identity
at all, doesn't reach the throwaway repos of the git tests (the app's clone, the
bare remotes).
"""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import git as gitpython
import pytest


def _git(*args, cwd=None):
    return subprocess.run(('git', *args), cwd=cwd, check=True, capture_output=True, text=True).stdout


def test_the_global_config_is_the_suites(tmp_path):
    assert os.environ['GIT_CONFIG_NOSYSTEM'] == '1'
    listed = _git('config', '--global', '--list').splitlines()
    assert 'user.name=Ontos Tests' in listed
    assert not any(line.startswith('core.hookspath') for line in listed)
    # GitPython's own lookups: the same file, and no user or system config
    _git('init', str(tmp_path / 'repo'))
    repo = gitpython.Repo(tmp_path / 'repo')
    assert repo._get_config_path('global') == os.environ['GIT_CONFIG_GLOBAL']
    assert repo._get_config_path('user') == os.devnull
    assert repo._get_config_path('system') == os.devnull
    with repo.config_reader() as config:
        assert config.get_value('user', 'name') == 'Ontos Tests'
        assert config.get_value('core', 'hooksPath', default='') == ''


def test_a_commit_without_a_local_identity_uses_the_suites(tmp_path):
    from src.common.git import GitService

    bare = tmp_path / 'remote.git'
    _git('init', '--bare', '-b', 'main', str(bare))
    settings = SimpleNamespace(
        DATABRICKS_VOLUME=str(tmp_path / 'volume'), DATABRICKS_CATALOG='main',
        DATABRICKS_SCHEMA='gov', GIT_WORK_DIR=None, GIT_REPO_URL=f'file://{bare}',
        GIT_BRANCH='main', GIT_USERNAME=None, GIT_PASSWORD=None,
    )
    service = GitService(settings)

    # The clone of an empty remote commits, with GitPython
    assert service.clone().clone_status.value == 'cloned'

    first = gitpython.Repo(service.repo_dir).head.commit
    assert first.message == 'Initial commit from Ontos'
    assert first.committer.name == 'Ontos Tests'


@pytest.mark.skipif(sys.platform == 'win32', reason='shell hooks')
def test_a_developers_failing_global_hooks_do_not_fail_the_git_tests(tmp_path):
    """The case the fixture is for, end to end: the git tests run in a pytest of
    their own under a HOME whose global config runs a failing hook on every
    commit, push and ref update (the bare remotes' too)."""
    home = tmp_path / 'home'
    hooks = home / 'hooks'
    hooks.mkdir(parents=True)
    for name in ('pre-commit', 'commit-msg', 'pre-push', 'pre-receive', 'reference-transaction'):
        hook = hooks / name
        hook.write_text(f'#!/bin/sh\necho "global {name} hook" >&2\nexit 1\n')
        hook.chmod(0o755)
    (home / '.gitconfig').write_text(f'[core]\n\thooksPath = {hooks}\n')
    (home / '.config' / 'git').mkdir(parents=True)
    (home / '.config' / 'git' / 'config').write_text(f'[core]\n\thooksPath = {hooks}\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'PYTEST_'))}
    env['HOME'] = str(home)
    env['XDG_CONFIG_HOME'] = str(home / '.config')
    tests = Path(__file__).parent
    project = tests.parents[3]  # the directory of pyproject.toml, as the suite runs

    done = subprocess.run(
        (sys.executable, '-m', 'pytest', '-q', '--no-cov', '-p', 'no:cacheprovider',
         '-p', 'no:xdist', str(tests / 'test_git_pull_before_push.py'),
         '-k', 'empty_remote or remote_that_moved_on or remote_refuses'),
        cwd=project, env=env, capture_output=True, text=True, timeout=300,
    )

    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
    assert '3 passed' in done.stdout
