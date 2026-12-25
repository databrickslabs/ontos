"""Git service for managing YAML file exports in a Git repository.

This service supports the Indirect delivery mode by persisting governance changes
as YAML files in a Git repository whose exports also land in a Unity Catalog Volume.

Git needs a real filesystem for its working copy. A Unity Catalog volume is
only a directory when it is mounted under ``/Volumes`` (clusters, local
mounts); inside the Databricks Apps runtime it isn't, so ``mkdir`` there fails
with ``EACCES``. In that case the working copy lives on local disk
(``GIT_WORK_DIR``, or a directory under the system temp dir) and every file the
app exports is also written to ``{volume}/git-export/`` with the Files API.
"""

import json
import functools
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar

import git
import yaml

from .api_errors import CodedValueError
from .config import get_settings, is_local_volume_path, resolve_volume, Settings
from .logging import get_logger

logger = get_logger(__name__)

_F = TypeVar('_F', bound=Callable[..., Any])


def _one_at_a_time(method: _F) -> _F:
    """Run ``method`` holding the service's working-copy lock.

    The push runs in a worker thread, and so can a delivery's file writes: two
    of them on the one working copy at once would trip over ``index.lock``, or
    a rebase or the undo of a failed push would take back files another request
    just wrote. Reentrant: the push reads the status while it holds it.
    """
    @functools.wraps(method)
    def locked(self: 'GitService', *args: Any, **kwargs: Any) -> Any:
        lock = self.__dict__.get('_lock')
        if lock is None:
            lock = self.__dict__.setdefault('_lock', threading.RLock())
        with lock:
            return method(self, *args, **kwargs)
    return locked  # type: ignore[return-value]

GIT_EXPORT_SUBDIR = "git-export"


class GitVolumeInvalidError(CodedValueError):
    """``DATABRICKS_VOLUME`` names neither a Unity Catalog volume nor a local directory."""

    code = 'git_volume_invalid'


# Code of the warning shown when an exported file couldn't be written to the volume
GIT_VOLUME_SYNC_FAILED = 'git_volume_sync_failed'
# A push stopped because the remote branch has commits that conflict with the local ones
GIT_PUSH_CONFLICT = 'git_push_conflict'
# The remote refused the push (e.g. a protected branch)
GIT_PUSH_REJECTED = 'git_push_rejected'
# Changes made during a leftover rebase don't apply after its abort: kept, not pushed
GIT_LEFTOVER_REBASE_CONFLICT = 'git_leftover_rebase_conflict'
# A clone refused while such a change is kept: it would delete the working copy with it
GIT_CLONE_LEFTOVER_REBASE_KEPT = 'git_clone_leftover_rebase_kept'
# The message of the stash entry those changes are kept in
_KEPT_SNAPSHOT_MESSAGE = 'ontos: changes made during a leftover rebase'
# In the .git directory: the stash commit of the conflict that is kept now
_KEPT_SNAPSHOT_FILE = 'ontos-kept-snapshot'
# A line git writes into a file with a merge conflict
_CONFLICT_MARKER = re.compile(r'^(<{7}|>{7})( |$)', re.MULTILINE)


class GitPushRejectedError(Exception):
    """The remote refused the update of the branch (a hook, a protected branch)."""


class GitLeftoverRebaseConflictError(Exception):
    """The changes made during a leftover rebase conflict with the branch after its
    abort. They are kept (``snapshot``, a stash commit under ``refs/stash``, and the
    conflicted ``files`` in the working copy); nothing is committed or pushed."""

    def __init__(self, files: List[str], snapshot: Optional[str]):
        super().__init__(', '.join(files))
        self.files = files
        self.snapshot = snapshot


class GitPushConflictError(Exception):
    """``git pull --rebase`` before a push stopped on a conflict (and was aborted)."""

    def __init__(self, files: List[str]):
        super().__init__(', '.join(files))
        self.files = files


@dataclass(frozen=True)
class GitPaths:
    """Where the working copy lives, and the volume directory exports are copied to."""

    repo_dir: Path
    # /Volumes/<catalog>/<schema>/<volume>/git-export when exports go through the
    # Files API; None when repo_dir already is that directory or a local one
    volume_export_path: Optional[str] = None


def _volume_mounted(mount: Path) -> bool:
    """Whether a /Volumes/... directory exists here and can be written to."""
    return mount.is_dir() and os.access(mount, os.W_OK)


def resolve_git_paths(settings: Settings) -> GitPaths:
    """The working copy directory and the volume export path for ``settings``.

    ``DATABRICKS_VOLUME`` may be the path Databricks Apps injects
    (``/Volumes/<catalog>/<schema>/<volume>``), a three-part name, or a volume
    name in ``DATABRICKS_CATALOG`` / ``DATABRICKS_SCHEMA``; a path outside
    ``/Volumes`` is a local directory (development).

    Raises:
        GitVolumeInvalidError: If the value has none of these forms
    """
    raw = (settings.DATABRICKS_VOLUME or '').strip().rstrip('/')
    if not raw:
        return GitPaths(repo_dir=Path("data") / GIT_EXPORT_SUBDIR)
    if is_local_volume_path(raw):
        return GitPaths(repo_dir=Path(raw) / GIT_EXPORT_SUBDIR)

    try:
        resolved = resolve_volume(settings)
    except ValueError:
        resolved = None
    if not resolved or not all(resolved):
        raise GitVolumeInvalidError(
            "The volume setting must be /Volumes/<catalog>/<schema>/<volume>, "
            "<catalog>.<schema>.<volume>, or a volume name with the catalog and "
            f"schema set; got {raw!r}",
            value=raw,
        )

    catalog, schema, volume = resolved
    mount = Path('/Volumes') / catalog / schema / volume
    if _volume_mounted(mount):
        return GitPaths(repo_dir=mount / GIT_EXPORT_SUBDIR)

    work_root = (
        Path(settings.GIT_WORK_DIR) if settings.GIT_WORK_DIR
        else Path(tempfile.gettempdir()) / 'ontos' / GIT_EXPORT_SUBDIR
    )
    return GitPaths(
        repo_dir=work_root / f"{catalog}.{schema}.{volume}",
        volume_export_path=f"{mount.as_posix()}/{GIT_EXPORT_SUBDIR}",
    )


class GitCloneStatus(str, Enum):
    """Status of the Git repository clone."""
    NOT_CONFIGURED = "not_configured"
    NOT_CLONED = "not_cloned"
    CLONING = "cloning"
    CLONED = "cloned"
    ERROR = "error"


@dataclass
class GitFileChange:
    """Represents a changed file in the repository."""
    path: str
    change_type: str  # 'added', 'modified', 'deleted'
    diff: Optional[str] = None


@dataclass
class GitStatus:
    """Status of the Git repository."""
    clone_status: GitCloneStatus
    repo_url: Optional[str] = None
    branch: Optional[str] = None
    volume_path: Optional[str] = None
    last_sync: Optional[datetime] = None
    pending_changes_count: int = 0
    changed_files: List[GitFileChange] = field(default_factory=list)
    error_message: Optional[str] = None
    current_commit: Optional[str] = None
    # Code and parameters of error_message, for the UI to translate
    error_code: Optional[str] = None
    error_params: Optional[Dict[str, Any]] = None
    # Local working copy, when it isn't the volume directory itself
    working_copy_path: Optional[str] = None
    # Last failure to copy an exported file to the volume
    volume_sync_error_code: Optional[str] = None
    volume_sync_error_params: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for API response."""
        return {
            "clone_status": self.clone_status.value,
            "repo_url": self.repo_url,
            "branch": self.branch,
            "volume_path": self.volume_path,
            "last_sync": self.last_sync.isoformat() if self.last_sync else None,
            "pending_changes_count": self.pending_changes_count,
            "changed_files": [
                {"path": f.path, "change_type": f.change_type, "diff": f.diff}
                for f in self.changed_files
            ],
            "error_message": self.error_message,
            "current_commit": self.current_commit,
            "error_code": self.error_code,
            "error_params": self.error_params,
            "working_copy_path": self.working_copy_path,
            "volume_sync_error_code": self.volume_sync_error_code,
            "volume_sync_error_params": self.volume_sync_error_params,
        }


class GitService:
    """Service for managing YAML files in a Git repository.

    Path structure: {DATABRICKS_VOLUME}/git-export/{repo-contents}, with the
    working copy on local disk when the volume isn't mounted (see the module
    docstring).
    """

    GIT_EXPORT_SUBDIR = GIT_EXPORT_SUBDIR

    def __init__(self, settings: Optional[Settings] = None) -> None:
        """Initialize the Git service.
        
        Args:
            settings: Application settings. If None, will be loaded from global settings.
        """
        self._settings = settings or get_settings()
        self._lock = threading.RLock()
        self._repo: Optional[git.Repo] = None
        self._clone_status = GitCloneStatus.NOT_CONFIGURED
        self._last_sync: Optional[datetime] = None
        self._error_message: Optional[str] = None
        self._error_code: Optional[str] = None
        self._error_params: Optional[Dict[str, Any]] = None
        # Volume paths whose last write or delete failed, with the error. A path
        # leaves the set only when that same path is written or deleted.
        self._volume_sync_failures: Dict[str, str] = {}

        # Determine repo directory based on volume configuration
        self._repo_dir: Optional[Path] = None
        self._volume_export_path: Optional[str] = None
        self._init_paths()

    def _init_paths(self) -> None:
        """Initialize repository paths based on settings."""
        if not self._settings.GIT_REPO_URL:
            self._clone_status = GitCloneStatus.NOT_CONFIGURED
            logger.info("Git repository URL not configured")
            return

        try:
            paths = resolve_git_paths(self._settings)
        except GitVolumeInvalidError as e:
            self._clone_status = GitCloneStatus.ERROR
            self._set_error(str(e), e.code, e.params)
            logger.error(f"Git export location is not valid: {e}")
            return
        self._repo_dir = paths.repo_dir
        self._volume_export_path = paths.volume_export_path
        if self._volume_export_path:
            logger.info(
                f"Volume not mounted here: Git working copy at {self._repo_dir}, "
                f"exports copied to {self._volume_export_path}"
            )

        # Check if already cloned
        if self._repo_dir.exists() and (self._repo_dir / '.git').exists():
            try:
                self._repo = git.Repo(self._repo_dir)
                self._clone_status = GitCloneStatus.CLONED
                logger.info(f"Found existing Git repository at {self._repo_dir}")
            except Exception as e:
                self._clone_status = GitCloneStatus.ERROR
                self._set_error(str(e))
                logger.error(f"Error opening existing Git repository: {e}")
        else:
            self._clone_status = GitCloneStatus.NOT_CLONED
            logger.info(f"Git repository not yet cloned to {self._repo_dir}")

    def _set_error(
        self,
        message: Optional[str],
        code: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._error_message = message
        self._error_code = code
        self._error_params = params

    def _location_fields(self) -> Dict[str, Optional[str]]:
        """``volume_path`` and ``working_copy_path`` of a status."""
        if self._repo_dir is None:
            return {"volume_path": None, "working_copy_path": None}
        if self._volume_export_path:
            return {
                "volume_path": self._volume_export_path,
                "working_copy_path": str(self._repo_dir),
            }
        return {"volume_path": str(self._repo_dir), "working_copy_path": None}

    def _error_status(self) -> GitStatus:
        """A status carrying the current error (and its code)."""
        return GitStatus(
            clone_status=self._clone_status,
            repo_url=self._settings.GIT_REPO_URL,
            branch=self._settings.GIT_BRANCH,
            error_message=self._error_message,
            error_code=self._error_code,
            error_params=self._error_params,
            **self._location_fields(),
        )

    def reinitialize(self, settings: Optional[Settings] = None) -> None:
        """Reinitialize the Git service with updated settings.
        
        Call this after Git settings have been changed to pick up new configuration.
        
        Args:
            settings: Updated settings. If None, will reload from global settings.
        """
        previous_location = (self._repo_dir, self._volume_export_path)
        self._settings = settings or get_settings()
        self._repo = None
        self._clone_status = GitCloneStatus.NOT_CONFIGURED
        self._set_error(None)
        self._repo_dir = None
        self._volume_export_path = None
        self._init_paths()
        # Pending volume writes still apply while the working copy and the
        # volume stay where they were.
        if (self._repo_dir, self._volume_export_path) != previous_location:
            self._volume_sync_failures = {}
        logger.info(f"Git service reinitialized (status: {self._clone_status.value}, repo_dir: {self._repo_dir})")

    @property
    def is_configured(self) -> bool:
        """Check if Git is configured."""
        return bool(self._settings.GIT_REPO_URL)

    @property
    def is_cloned(self) -> bool:
        """Check if repository is cloned."""
        return self._clone_status == GitCloneStatus.CLONED and self._repo is not None

    @property
    def repo_dir(self) -> Optional[Path]:
        """Get the repository directory path."""
        return self._repo_dir

    def _get_auth_url(self) -> str:
        """Build authenticated URL for Git operations.
        
        For GitHub, if only a token (password) is provided without username,
        we use 'x-access-token' as the username which is the standard for PATs.
        """
        if not self._settings.GIT_REPO_URL:
            raise ValueError("Git repository URL not configured")
        
        url = self._settings.GIT_REPO_URL
        username = self._settings.GIT_USERNAME or ""
        password = self._settings.GIT_PASSWORD or ""
        
        # If we have a password/token but no username, use 'x-access-token' for GitHub
        if password and not username:
            username = "x-access-token"
        
        if username and password:
            # Insert credentials into URL
            if "://" in url:
                protocol, rest = url.split("://", 1)
                url = f"{protocol}://{username}:{password}@{rest}"
        
        return url

    @_one_at_a_time
    def clone(self) -> GitStatus:
        """Clone the Git repository to the export location (see the module docstring).
        
        This is an explicit action triggered by admin.
        
        Returns:
            GitStatus with clone result
        """
        if not self.is_configured:
            return GitStatus(
                clone_status=GitCloneStatus.NOT_CONFIGURED,
                error_message="Git repository URL not configured"
            )
        
        if self._repo_dir is None:
            if self._error_code:
                return self._error_status()
            return GitStatus(
                clone_status=GitCloneStatus.ERROR,
                error_message="Repository directory not configured"
            )
        
        kept = self._kept_leftover_ref()
        if kept is not None:
            # A new clone replaces the working copy, and the kept change with it
            message = (f"A change of an interrupted rebase is kept in the Git working copy under "
                       f"{kept}. Resolve it (then push) or discard it in the repository first; "
                       "a new clone would delete it.")
            logger.warning("Clone refused: a leftover-rebase change is kept under %s", kept)
            return GitStatus(
                clone_status=self._clone_status,
                repo_url=self._settings.GIT_REPO_URL,
                branch=self._settings.GIT_BRANCH,
                error_message=message,
                error_code=GIT_CLONE_LEFTOVER_REBASE_KEPT,
                error_params={"ref": kept},
                **self._location_fields(),
            )

        self._clone_status = GitCloneStatus.CLONING
        self._volume_sync_failures = {}
        
        try:
            # Create parent directory if needed
            self._repo_dir.parent.mkdir(parents=True, exist_ok=True)
            
            # Remove existing directory if it exists but isn't a valid repo
            if self._repo_dir.exists():
                import shutil
                shutil.rmtree(self._repo_dir)
            
            auth_url = self._get_auth_url()
            branch = self._settings.GIT_BRANCH or "main"
            
            logger.info(f"Cloning repository to {self._repo_dir}")
            try:
                self._repo = git.Repo.clone_from(
                    auth_url,
                    self._repo_dir,
                    branch=branch
                )
            except git.GitCommandError as clone_error:
                # Handle empty repository (no branches yet)
                if "Remote branch" in str(clone_error) and "not found" in str(clone_error):
                    logger.info(f"Repository appears empty, initializing fresh repo with branch '{branch}'")
                    self._repo_dir.mkdir(parents=True, exist_ok=True)
                    self._repo = git.Repo.init(self._repo_dir)
                    self._repo.create_remote('origin', auth_url)
                    
                    # Create initial README
                    readme_path = self._repo_dir / "README.md"
                    readme_path.write_text("# Ontos State Repository\n\nThis repository stores YAML state files for the Ontos application.\n")
                    self._repo.index.add(["README.md"])
                    self._repo.index.commit("Initial commit from Ontos")
                    
                    # Create/checkout the branch (may already exist from git init), then push
                    try:
                        self._repo.git.checkout('-b', branch)
                    except git.GitCommandError:
                        # Branch already exists (modern git defaults to 'main')
                        self._repo.git.checkout(branch)
                    self._repo.git.push('-u', 'origin', branch)
                    logger.info(f"Initialized and pushed new repository with branch '{branch}'")
                else:
                    raise
            
            self._clone_status = GitCloneStatus.CLONED
            self._last_sync = datetime.utcnow()
            self._set_error(None)
            
            logger.info(f"Successfully cloned repository to {self._repo_dir}")
            return self.get_status()
            
        except Exception as e:
            self._clone_status = GitCloneStatus.ERROR
            self._set_error(str(e))
            logger.error(f"Error cloning repository: {e}")
            return self._error_status()

    @_one_at_a_time
    def pull(self) -> GitStatus:
        """Pull latest changes from remote.
        
        Returns:
            GitStatus with pull result
        """
        if not self.is_cloned:
            return GitStatus(
                clone_status=self._clone_status,
                error_message="Repository not cloned"
            )
        
        try:
            auth_url = self._get_auth_url()
            
            # Update remote URL with auth
            origin = self._repo.remote('origin')
            with origin.config_writer as cw:
                cw.set("url", auth_url)
            
            origin.pull(self._settings.GIT_BRANCH)
            self._last_sync = datetime.utcnow()
            
            logger.info("Successfully pulled latest changes")
            return self.get_status()
            
        except Exception as e:
            self._set_error(str(e))
            logger.error(f"Error pulling changes: {e}")
            return GitStatus(
                clone_status=self._clone_status,
                error_message=str(e)
            )

    @_one_at_a_time
    def get_status(self, include_diffs: bool = False) -> GitStatus:
        """Get current repository status.
        
        Args:
            include_diffs: Whether to include file diffs in the response
            
        Returns:
            GitStatus with current state
        """
        if not self.is_configured:
            return GitStatus(clone_status=GitCloneStatus.NOT_CONFIGURED)
        
        if not self.is_cloned:
            return self._error_status()
        
        try:
            # Get changed files
            changed_files: List[GitFileChange] = []
            
            # Untracked files
            for item in self._repo.untracked_files:
                diff_text = None
                if include_diffs:
                    try:
                        file_path = self._repo_dir / item
                        if file_path.exists():
                            diff_text = file_path.read_text()
                    except Exception:
                        pass
                changed_files.append(GitFileChange(
                    path=item,
                    change_type="added",
                    diff=diff_text
                ))
            
            # Modified/deleted files
            for item in self._repo.index.diff(None):
                diff_text = None
                if include_diffs:
                    try:
                        diff_text = self._repo.git.diff(item.a_path)
                    except Exception:
                        pass
                
                change_type = "deleted" if item.deleted_file else "modified"
                changed_files.append(GitFileChange(
                    path=item.a_path,
                    change_type=change_type,
                    diff=diff_text
                ))
            
            # Staged but not committed
            for item in self._repo.index.diff("HEAD"):
                if not any(f.path == item.a_path for f in changed_files):
                    diff_text = None
                    if include_diffs:
                        try:
                            diff_text = self._repo.git.diff("HEAD", item.a_path)
                        except Exception:
                            pass
                    
                    change_type = "added" if item.new_file else ("deleted" if item.deleted_file else "modified")
                    changed_files.append(GitFileChange(
                        path=item.a_path,
                        change_type=change_type,
                        diff=diff_text
                    ))
            
            # Get current commit
            current_commit = None
            try:
                current_commit = self._repo.head.commit.hexsha[:8]
            except Exception:
                pass
            
            sync_error = self._volume_sync_error() or {}
            return GitStatus(
                clone_status=GitCloneStatus.CLONED,
                repo_url=self._settings.GIT_REPO_URL,
                branch=self._settings.GIT_BRANCH,
                last_sync=self._last_sync,
                pending_changes_count=len(changed_files),
                changed_files=changed_files,
                current_commit=current_commit,
                volume_sync_error_code=sync_error.get('code'),
                volume_sync_error_params=sync_error.get('params'),
                **self._location_fields(),
            )
            
        except Exception as e:
            logger.error(f"Error getting repository status: {e}")
            return GitStatus(
                clone_status=self._clone_status,
                repo_url=self._settings.GIT_REPO_URL,
                branch=self._settings.GIT_BRANCH,
                error_message=str(e),
                **self._location_fields(),
            )

    @_one_at_a_time
    def commit_and_push(self, commit_message: Optional[str] = None) -> GitStatus:
        """Stage all changes, commit, rebase onto the remote branch, and push.

        The commit is rebased onto the remote's (``git pull --rebase``) first, so
        a remote that moved on since the clone doesn't reject the push. When the
        rebase stops on a conflict, it is aborted and the status has the coded
        error ``git_push_conflict`` with the conflicting ``files``; a push the
        remote refuses is ``git_push_rejected``. On any failure the commit is
        undone (its changes stay in the working copy, staged), so the next push
        commits them again instead of finding "No changes to commit".

        Args:
            commit_message: Optional commit message. Auto-generated if not provided.
            
        Returns:
            GitStatus with push result
        """
        if not self.is_cloned:
            return GitStatus(
                clone_status=self._clone_status,
                error_message="Repository not cloned"
            )
        
        branch = self._settings.GIT_BRANCH
        ours: Optional[git.Commit] = None
        try:
            # Before the commit: aborting a rebase resets HEAD and the working copy
            self._abort_leftover_rebase()
            # Changes kept from such a rebase that conflict: not committed (the
            # markers would be), until someone resolves them in the working copy
            self._refuse_unresolved_leftover()

            # Stage all changes
            self._repo.git.add(A=True)
            
            # Check if there are changes to commit
            if not self._has_staged_changes():
                return GitStatus(
                    clone_status=GitCloneStatus.CLONED,
                    error_message="No changes to commit"
                )
            
            # Generate commit message if not provided
            if not commit_message:
                commit_message = f"Ontos export at {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')}"
            
            # Commit
            ours = self._repo.index.commit(commit_message)
            
            # Push
            auth_url = self._get_auth_url()
            origin = self._repo.remote('origin')
            with origin.config_writer as cw:
                cw.set("url", auth_url)

            self._rebase_onto_remote(branch)
            if not self._push(origin, branch):
                # Someone pushed between the pull and the push: once more
                self._rebase_onto_remote(branch)
                if not self._push(origin, branch):
                    raise GitPushRejectedError("the remote branch moved on again")
            self._last_sync = datetime.utcnow()
            # Pushed: the deletions are in the remote's history now
            self._clear_orphans()
            self._release_kept_snapshot()
            
            logger.info(f"Successfully committed and pushed changes: {commit_message}")
            return self.get_status()

        except GitLeftoverRebaseConflictError as e:
            # Nothing was committed: the changes stay as they are
            message = (
                "Changes written to the working copy during an interrupted rebase conflict "
                f"with branch '{branch}' in {', '.join(e.files) or 'the exported files'}. "
                "Nothing was pushed; the changes are kept in the working copy and in the "
                f"stash commit {e.snapshot or '(none)'}. Resolve the conflict in the working "
                "copy, then push again."
            )
            params = {"branch": branch, "files": ', '.join(e.files), "count": len(e.files),
                      "snapshot": e.snapshot or ''}
            self._set_error(message, GIT_LEFTOVER_REBASE_CONFLICT, params)
            logger.error("Push refused: changes of a leftover rebase conflict in %s (kept in %s)",
                         ', '.join(e.files), e.snapshot)
            return GitStatus(
                clone_status=self._clone_status, error_message=message,
                error_code=GIT_LEFTOVER_REBASE_CONFLICT, error_params=params,
            )
        except GitPushConflictError as e:
            self._undo_commit(ours)
            message = (
                f"The remote branch '{branch}' has changes that conflict with the local "
                f"changes to {', '.join(e.files) or 'the exported files'}. The rebase was "
                "aborted and nothing was pushed; the changes are still pending. Resolve "
                "the conflict in the remote repository, then push again."
            )
            params = {"branch": branch, "files": ', '.join(e.files), "count": len(e.files)}
            self._set_error(message, GIT_PUSH_CONFLICT, params)
            logger.warning("Push stopped on a conflict with %s: %s", branch, ', '.join(e.files))
            return GitStatus(
                clone_status=self._clone_status, error_message=message,
                error_code=GIT_PUSH_CONFLICT, error_params=params,
            )
        except Exception as e:
            self._undo_commit(ours)
            logger.error(f"Error committing/pushing changes: {e}")
            if isinstance(e, GitPushRejectedError):
                message = (f"The remote refused the push to '{branch}'; the changes are still "
                           "pending. Check that the branch accepts pushes from the app.")
                self._set_error(message, GIT_PUSH_REJECTED, {"branch": branch})
                return GitStatus(
                    clone_status=self._clone_status, error_message=message,
                    error_code=GIT_PUSH_REJECTED, error_params={"branch": branch},
                )
            self._set_error(str(e))
            return GitStatus(
                clone_status=self._clone_status,
                error_message=str(e)
            )

    # The files Sync All deleted as orphans, kept with the working copy until a push
    ORPHANS_FILE = 'ontos-orphans.json'

    @_one_at_a_time
    def requeue_unpushed_commits(self) -> int:
        """Turn the commits of the branch that the remote doesn't have back into
        staged changes, so the next ``commit_and_push`` sends them: a commit whose
        push failed is otherwise left behind, with nothing pending to push again.
        The number of commits taken back (0 while the remote has no such branch)."""
        if not self.is_cloned:
            return 0
        repo = self._repo
        git_dir = Path(repo.git_dir)
        if repo.head.is_detached or (git_dir / 'rebase-merge').exists() or (git_dir / 'rebase-apply').exists():
            # A leftover rebase: undone by the push's abort, not taken back here
            return 0
        # The branch checked out, not the setting (it may have changed before a re-clone)
        upstream = f"origin/{repo.active_branch.name}"
        try:
            ahead = int(repo.git.rev_list('--count', f'{upstream}..HEAD').strip() or 0)
            if not ahead:
                return 0
            # Only when the remote branch is behind HEAD: on a remote that moved on, the
            # reset would stage a revert of its commits (the push's pull --rebase sends
            # the commits instead)
            repo.git.merge_base('--is-ancestor', upstream, 'HEAD')
            repo.git.reset('--soft', upstream)
        except (git.GitCommandError, ValueError):
            return 0  # an empty remote, no commit yet, or a remote that moved on
        if ahead:
            logger.info("Taking back %d unpushed commit(s) to push them again", ahead)
        return ahead

    @_one_at_a_time
    def record_orphans(self, paths: List[str]) -> None:
        """Add ``paths`` to the orphans Sync All deleted (kept in ``.git``, so not
        exported, and across restarts) until the next push."""
        if not self.is_cloned or not paths:
            return
        target = Path(self._repo.git_dir) / self.ORPHANS_FILE
        try:
            target.write_text(json.dumps(sorted(set(self.orphans()) | set(paths))))
        except OSError:
            logger.warning("Could not record the orphaned files", exc_info=True)

    def orphans(self) -> List[str]:
        """The repository paths Sync All deleted as orphans since the last push."""
        if not self.is_cloned:
            return []
        try:
            return list(json.loads((Path(self._repo.git_dir) / self.ORPHANS_FILE).read_text()))
        except (OSError, ValueError):
            return []

    def _clear_orphans(self) -> None:
        try:
            (Path(self._repo.git_dir) / self.ORPHANS_FILE).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not clear the orphaned files", exc_info=True)

    # The record files this app wrote: repository path -> the id of the record it
    # wrote there. Kept in ``.git`` (not exported, kept across restarts, gone with a
    # new clone). Sync All deletes an orphan only when it is listed here with the id
    # the file still holds: a file someone else wrote is never deleted (#258).
    OWNED_FILE = 'ontos-owned.json'

    def _owned_path(self) -> Optional[Path]:
        try:
            return Path(self._repo.git_dir) / self.OWNED_FILE
        except Exception:
            return None

    def owned_files(self) -> Dict[str, str]:
        """The record files this app wrote (path -> record id). Read again only when
        the file changed: Sync All asks for each record and file."""
        path = self._owned_path() if self.is_cloned else None
        if path is None:
            return {}
        try:
            stat = path.stat()
        except OSError:
            return {}
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        cached = self.__dict__.get('_owned_cache')
        if cached is not None and cached[0] == key:
            return dict(cached[1])
        try:
            owned = json.loads(path.read_text())
        except (OSError, ValueError):
            return {}
        owned = {str(k): str(v) for k, v in owned.items()} if isinstance(owned, dict) else {}
        self._owned_cache = (key, owned)
        return dict(owned)

    def is_owned(self, path: str, record_id: Optional[str]) -> bool:
        """Did this app write ``path`` with the record ``record_id``?"""
        return bool(record_id) and self.owned_files().get(path) == record_id

    @_one_at_a_time
    def record_owned(self, path: str, record_id: Optional[str]) -> None:
        """Note that this app wrote the record ``record_id`` to ``path``."""
        self._update_owned(path, record_id)

    def _update_owned(self, path: str, record_id: Optional[str]) -> None:
        if not self.is_cloned:
            return
        owned = self.owned_files()
        if record_id:
            if owned.get(path) == record_id:
                return
            owned[path] = record_id
        elif owned.pop(path, None) is None:
            return
        path = self._owned_path()
        if path is None:
            return
        try:
            path.write_text(json.dumps(owned, sort_keys=True))
            stat = path.stat()
            self._owned_cache = ((str(path), stat.st_mtime_ns, stat.st_size), owned)
        except OSError:
            self.__dict__.pop('_owned_cache', None)
            logger.warning("Could not record the files the app wrote", exc_info=True)

    @staticmethod
    def _repo_path(filename: str, subdir: Optional[str]) -> str:
        return f"{subdir}/{filename}" if subdir else filename

    def _has_staged_changes(self) -> bool:
        try:
            return bool(self._repo.index.diff("HEAD"))
        except (git.BadName, ValueError):
            # No commit yet (an empty remote): everything staged is new
            return bool(self._repo.index.entries)

    def _push(self, origin: Any, branch: str) -> bool:
        """Push ``branch``: True when it went through, False when the remote moved on
        (not a fast-forward). A refused update raises GitPushRejectedError; any other
        failure (auth, network) the GitCommandError."""
        pushed = origin.push(branch)
        if any(info.flags & git.PushInfo.REMOTE_REJECTED for info in pushed):
            raise GitPushRejectedError("the remote refused the update")
        if any(info.flags & git.PushInfo.REJECTED for info in pushed):
            return False
        pushed.raise_if_error()
        if any(info.flags & git.PushInfo.ERROR for info in pushed):
            raise GitPushRejectedError("the update failed")
        return True

    def _undo_commit(self, ours: Optional[git.Commit]) -> None:
        """Take back the commit of a failed push, keeping its changes staged.

        Only when HEAD is that commit, rebased or not (a rebase keeps its message
        and author date): a rebase may have dropped it (the remote had the same
        change), and HEAD is then a commit of the remote's.
        """
        if ours is None:
            return
        try:
            head = self._repo.head.commit
            if (head.message, head.authored_date, head.author.email) != (
                    ours.message, ours.authored_date, ours.author.email):
                return
            if head.parents:
                self._repo.git.reset('--soft', 'HEAD~1')
            else:
                # It was the first commit: back to an unborn branch, the files staged
                self._repo.git.update_ref('-d', 'HEAD')
        except Exception:
            logger.error("Could not undo the commit of a failed push", exc_info=True)

    def _rebase_onto_remote(self, branch: str) -> None:
        """``git pull --rebase origin <branch>``; on a conflict, abort the rebase and
        raise GitPushConflictError. Nothing to do while the remote has no such
        branch (an empty repository: the push creates it)."""
        if not self._repo.git.ls_remote('--heads', 'origin', branch).strip():
            return
        # The rebase writes commits: with the committer of the app's commits
        committer = git.Actor.committer(self._repo.config_reader())
        env = {'GIT_COMMITTER_NAME': committer.name or 'Ontos',
               'GIT_COMMITTER_EMAIL': committer.email or 'ontos@localhost'}
        try:
            with self._repo.git.custom_environment(**env):
                self._repo.git.pull('--rebase', 'origin', branch)
        except git.GitCommandError:
            if not self._rebase_in_progress():
                raise
            files = [line for line in self._repo.git.diff('--name-only', '--diff-filter=U').splitlines()
                     if line.strip()]
            self._repo.git.rebase('--abort')
            raise GitPushConflictError(files)

    def _abort_leftover_rebase(self) -> None:
        """Abort a rebase left by a run that stopped half way (it isn't a conflict
        of this push), keeping the files written to the working copy since.

        ``rebase --abort`` puts HEAD and the tracked files back as they were before
        that rebase. The changes to tracked files made since (deliveries after it
        stopped) are taken as a stash commit first and applied again after the
        abort; new files aren't touched by the abort. A rebase stopped on a
        conflict has no such changes to keep: its files hold the conflict.

        The stash commit was taken on the rebase's HEAD, which has the remote's
        commits; after the abort the branch doesn't. When the changes rewrote lines
        the remote also changed, they don't apply: they are kept (the snapshot under
        ``refs/stash``, the conflict in the working copy, never reset) and
        GitLeftoverRebaseConflictError fails the push.
        """
        if not self._rebase_in_progress():
            return
        logger.warning("Aborting a rebase left in the Git working copy")
        snapshot = None
        try:
            snapshot = self._repo.git.stash('create').strip() or None
        except git.GitCommandError:
            # Unmerged files: it stopped on a conflict
            logger.info("The leftover rebase stopped on a conflict; its files are reset")
        self._repo.git.rebase('--abort')
        if snapshot is None:
            return
        try:
            self._repo.git.stash('apply', snapshot)
        except git.GitCommandError:
            # Reachable under refs/stash, not only as a dangling commit
            try:
                self._repo.git.stash('store', '-m', _KEPT_SNAPSHOT_MESSAGE, snapshot)
            except git.GitCommandError:
                logger.error("Could not store the stash commit %s under refs/stash", snapshot,
                             exc_info=True)
            self._kept_snapshot_path().write_text(snapshot + '\n')
            files = self._unmerged_files()
            logger.error("The changes made during a leftover rebase don't apply to the branch "
                         "(%s); they are kept in the stash commit %s", ', '.join(files), snapshot)
            raise GitLeftoverRebaseConflictError(files, snapshot)

    def _unmerged_files(self) -> List[str]:
        return [line for line in self._repo.git.diff('--name-only', '--diff-filter=U').splitlines()
                if line.strip()]

    def _kept_leftover_ref(self) -> Optional[str]:
        """Where the existing working copy keeps a change of a leftover rebase
        (``_abort_leftover_rebase``), or None.

        Kept while its stash entry is still there (``stash@{n}``), or, when that
        entry is gone, while the working copy still has changes (the conflict, or
        its resolution not pushed yet: the stash commit then). Resolved and pushed
        (the record goes) or discarded (the entry dropped and the files reset) is
        not kept. A working copy with the record that can't be read counts as
        kept: nothing is deleted that might hold the change.
        """
        if self._repo_dir is None or not (self._repo_dir / '.git').exists():
            return None
        try:
            repo = git.Repo(self._repo_dir)
        except Exception:
            logger.warning("Could not open the working copy to look for a kept change", exc_info=True)
            fallback = self._repo_dir / '.git' / _KEPT_SNAPSHOT_FILE
            return 'refs/stash' if fallback.is_file() else None
        with repo:
            record = Path(repo.git_dir) / _KEPT_SNAPSHOT_FILE
            try:
                snapshot = record.read_text().strip() if record.is_file() else ''
            except OSError:
                return 'refs/stash'
            if not snapshot:
                return None
            try:
                entries = repo.git.stash('list', '--format=%H').splitlines()
                for index, sha in enumerate(entries):
                    if sha.strip() == snapshot:
                        return f'stash@{{{index}}}'
                changed = repo.is_dirty(index=True, working_tree=True, untracked_files=False)
            except Exception:
                logger.warning("Could not read the working copy's kept change", exc_info=True)
                return snapshot
        return snapshot if changed else None

    def _kept_snapshot_path(self) -> Path:
        return Path(self._repo.git_dir) / _KEPT_SNAPSHOT_FILE

    def _kept_snapshot(self) -> Optional[str]:
        """The stash commit of the leftover-rebase conflict kept now, if any."""
        path = self._kept_snapshot_path()
        return (path.read_text().strip() or None) if path.exists() else None

    def _refuse_unresolved_leftover(self) -> None:
        """Fail the push while a file is still in conflict: ``add -A`` would commit
        its conflict markers.

        An unmerged file without markers was resolved (a later delivery rewrites
        the whole file, or someone edited it): it is staged, which ends the
        conflict in the index, and the push goes on.
        """
        remaining = []
        for name in self._unmerged_files():
            path = Path(self._repo.working_tree_dir) / name
            if path.is_file() and _CONFLICT_MARKER.search(path.read_text(errors='replace')):
                remaining.append(name)
            else:
                self._repo.git.add('-A', '--', name)
        if remaining:
            raise GitLeftoverRebaseConflictError(remaining, self._kept_snapshot())

    def _release_kept_snapshot(self) -> None:
        """After a push that went through: the kept conflict is resolved and pushed,
        so its stash entry and record go."""
        snapshot = self._kept_snapshot()
        if snapshot is None:
            return
        try:
            for index, sha in enumerate(self._repo.git.stash('list', '--format=%H').splitlines()):
                if sha.strip() == snapshot:
                    self._repo.git.stash('drop', f'stash@{{{index}}}')
                    break
        except git.GitCommandError:
            logger.warning("Could not drop the kept stash commit %s", snapshot, exc_info=True)
        self._kept_snapshot_path().unlink(missing_ok=True)

    def _rebase_in_progress(self) -> bool:
        git_dir = Path(self._repo.git_dir)
        return (git_dir / 'rebase-merge').exists() or (git_dir / 'rebase-apply').exists()

    @_one_at_a_time
    def save_yaml(
        self,
        filename: str,
        data: Dict[str, Any],
        subdir: Optional[str] = None,
        record_id: Optional[str] = None,
    ) -> bool:
        """Save data to a YAML file in the repository (without committing).

        Args:
            filename: Name of the YAML file
            data: Dictionary to save as YAML
            subdir: Optional subdirectory within the repo
            record_id: The record the file holds, for a record file: noted as one
                this app wrote (``owned_files``)

        Returns:
            True if successful, False otherwise
        """
        if not self.is_cloned:
            logger.warning("Git repository not cloned")
            return False

        try:
            # Determine file path
            if subdir:
                file_dir = self._repo_dir / subdir
                file_dir.mkdir(parents=True, exist_ok=True)
                file_path = file_dir / filename
            else:
                file_path = self._repo_dir / filename
            
            # Save YAML file
            with open(file_path, 'w') as f:
                yaml.dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)

            if record_id:
                self._update_owned(self._repo_path(filename, subdir), record_id)
            logger.info(f"Saved YAML file: {file_path}")
            self._copy_to_volume(file_path)
            return True

        except Exception as e:
            logger.error(f"Error saving YAML file: {e}")
            return False

    @_one_at_a_time
    def save_text(self, filename: str, text: str, subdir: Optional[str] = None) -> bool:
        """Save a text file in the repository as is (without committing).

        Like ``save_yaml`` for content that must be kept verbatim (a metric
        view's YAML, a SQL statement). Returns True if successful.
        """
        if not self.is_cloned:
            logger.warning("Git repository not cloned")
            return False
        try:
            file_dir = self._repo_dir / subdir if subdir else self._repo_dir
            file_dir.mkdir(parents=True, exist_ok=True)
            file_path = file_dir / filename
            if file_path.resolve().parent != file_dir.resolve():
                logger.error("Refusing to write outside the repository: %s", filename)
                return False
            file_path.write_text(text, encoding='utf-8')
            logger.info(f"Saved file: {file_path}")
            self._copy_to_volume(file_path)
            return True
        except Exception as e:
            logger.error(f"Error saving file: {e}")
            return False

    def load_text(self, filename: str, subdir: Optional[str] = None) -> Optional[str]:
        """The text of a file in the repository, or None when it does not exist.

        Unlike ``load_yaml``, a file that exists but can't be read raises, so a
        caller putting files back as they were never takes it for a missing one.
        """
        if not self.is_cloned:
            raise RuntimeError("Git repository not cloned")
        file_dir = self._repo_dir / subdir if subdir else self._repo_dir
        file_path = file_dir / filename
        if file_path.resolve().parent != file_dir.resolve():
            raise ValueError(f"Refusing to read outside the repository: {filename}")
        if not file_path.exists():
            return None
        return file_path.read_text(encoding='utf-8')

    def load_yaml(self, filename: str, subdir: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Load a YAML file from the Git repository.
        
        Args:
            filename: Name of the YAML file
            subdir: Optional subdirectory within the repo
            
        Returns:
            Dictionary containing the YAML data, or None if not found
        """
        if not self.is_cloned:
            logger.warning("Git repository not cloned")
            return None

        try:
            if subdir:
                file_path = self._repo_dir / subdir / filename
            else:
                file_path = self._repo_dir / filename
            
            if not file_path.exists():
                return None

            with open(file_path) as f:
                return yaml.safe_load(f)

        except Exception as e:
            logger.error(f"Error loading YAML file from Git: {e}")
            return None

    def has_file(self, filename: str, subdir: Optional[str] = None) -> bool:
        """Is there a file ``filename`` (in ``subdir``) in the working copy?"""
        if not self.is_cloned:
            return False
        file_dir = self._repo_dir / subdir if subdir else self._repo_dir
        return (file_dir / filename).is_file()

    @_one_at_a_time
    def delete_file(self, filename: str, subdir: Optional[str] = None) -> bool:
        """Delete a file from the repository (without committing).
        
        Args:
            filename: Name of the file to delete
            subdir: Optional subdirectory within the repo
            
        Returns:
            True if successful, False otherwise
        """
        if not self.is_cloned:
            logger.warning("Git repository not cloned")
            return False

        try:
            if subdir:
                file_path = self._repo_dir / subdir / filename
            else:
                file_path = self._repo_dir / filename
            
            if file_path.exists():
                file_path.unlink()
                self._update_owned(self._repo_path(filename, subdir), None)
                logger.info(f"Deleted file: {file_path}")
                self._delete_from_volume(file_path)
                return True
            else:
                logger.warning(f"File not found: {file_path}")
                return False

        except Exception as e:
            logger.error(f"Error deleting file: {e}")
            return False

    def _volume_file_path(self, file_path: Path) -> str:
        """The volume path of a file in the working copy."""
        relative = file_path.relative_to(self._repo_dir).as_posix()
        return f"{self._volume_export_path}/{relative}"

    def _record_volume_sync_failure(self, volume_path: str, error: Exception) -> None:
        # The export is in the working copy (and reaches the remote on push);
        # only the volume copy is missing, so this is a warning, not a failure.
        logger.warning(f"Could not write {volume_path} to the volume: {error}")
        self._volume_sync_failures[volume_path] = type(error).__name__

    # Paths listed in the warning; the rest are counted.
    MAX_LISTED_SYNC_FAILURES = 5

    def _volume_sync_error(self) -> Optional[Dict[str, Any]]:
        """The warning for volume writes still pending, or None when all landed."""
        if not self._volume_sync_failures:
            return None
        paths = list(self._volume_sync_failures)
        listed = ', '.join(paths[:self.MAX_LISTED_SYNC_FAILURES])
        hidden = len(paths) - self.MAX_LISTED_SYNC_FAILURES
        if hidden > 0:
            listed = f"{listed} (+{hidden})"
        return {
            'code': GIT_VOLUME_SYNC_FAILED,
            'params': {'path': listed, 'paths': paths, 'count': len(paths)},
        }

    def _copy_to_volume(self, file_path: Path) -> None:
        """Write an exported file to the volume when the working copy is elsewhere."""
        if not self._volume_export_path:
            return
        volume_path = self._volume_file_path(file_path)
        try:
            # Imported here: only needed when the volume isn't mounted
            from .workspace_client import get_workspace_client

            get_workspace_client().files.upload(
                volume_path, BytesIO(file_path.read_bytes()), overwrite=True
            )
            self._volume_sync_failures.pop(volume_path, None)
        except Exception as e:
            self._record_volume_sync_failure(volume_path, e)

    def _delete_from_volume(self, file_path: Path) -> None:
        """Remove a deleted export from the volume when the working copy is elsewhere."""
        if not self._volume_export_path:
            return
        volume_path = self._volume_file_path(file_path)
        try:
            from databricks.sdk.errors import NotFound

            from .workspace_client import get_workspace_client

            try:
                get_workspace_client().files.delete(volume_path)
            except NotFound:
                pass
            self._volume_sync_failures.pop(volume_path, None)
        except Exception as e:
            self._record_volume_sync_failure(volume_path, e)

    def list_files(self, pattern: str = "*.yaml", subdir: Optional[str] = None) -> List[str]:
        """List files in the repository matching a pattern.
        
        Args:
            pattern: Glob pattern to match files
            subdir: Optional subdirectory to search in
            
        Returns:
            List of matching file names (relative to subdir if provided)
        """
        if not self.is_cloned:
            logger.warning("Git repository not cloned")
            return []

        try:
            search_dir = self._repo_dir / subdir if subdir else self._repo_dir
            if not search_dir.exists():
                return []
            
            return [
                str(f.relative_to(search_dir))
                for f in search_dir.glob(pattern)
            ]

        except Exception as e:
            logger.error(f"Error listing files in Git repository: {e}")
            return []


# Global Git service instance
_git_service: Optional[GitService] = None


def init_git_service(settings: Optional[Settings] = None) -> GitService:
    """Initialize the global Git service instance.
    
    Args:
        settings: Optional settings to use. If None, uses global settings.
        
    Returns:
        The initialized GitService instance
    """
    global _git_service
    _git_service = GitService(settings)
    return _git_service


def get_git_service() -> GitService:
    """Get the global Git service instance.
    
    Returns:
        Git service
        
    Raises:
        RuntimeError: If Git service is not initialized
    """
    if not _git_service:
        raise RuntimeError("Git service not initialized. Call init_git_service() first.")
    return _git_service


def reinitialize_git_service(settings: Optional[Settings] = None) -> GitService:
    """Reinitialize the global Git service with updated settings.
    
    Call this after Git settings have been changed to pick up new configuration.
    
    Args:
        settings: Updated settings. If None, reloads from global settings.
        
    Returns:
        The reinitialized GitService instance
        
    Raises:
        RuntimeError: If Git service was never initialized
    """
    if not _git_service:
        raise RuntimeError("Git service not initialized. Call init_git_service() first.")
    _git_service.reinitialize(settings)
    return _git_service
