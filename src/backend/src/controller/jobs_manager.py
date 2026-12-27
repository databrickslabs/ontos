from datetime import timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Any
import json
import configparser
import time
import threading
import re
import os

import yaml
from sqlalchemy.exc import IntegrityError
from databricks.sdk import WorkspaceClient
from databricks.sdk.service import jobs, compute
from databricks.sdk.service.jobs import RunLifeCycleState, RunResultState
from sqlalchemy.orm import Session

from src.common.timestamps import utc_now
from src.common.logging import get_logger
from src.common.thread_session import ThreadBoundDb
from src import __version__
from src.repositories.workflow_installations_repository import workflow_installation_repo
from src.repositories.workflow_job_runs_repository import workflow_job_run_repo
from src.repositories.workflow_configurations_repository import workflow_configuration_repo
from src.models.workflow_installations import WorkflowInstallation
from src.models.workflow_configurations import WorkflowParameterDefinition, WorkflowConfiguration, WorkflowConfigurationSaved, WorkflowConfigurationUpdate

# Saved workflow configuration keys that set the Databricks job's schedule rather
# than a job parameter. An admin-set ``schedule_cron`` (Quartz) overrides the
# workflow YAML's ``schedule``; empty/absent falls back to the YAML.
SCHEDULE_CRON_KEY = "schedule_cron"
SCHEDULE_TIMEZONE_KEY = "schedule_timezone"
_SCHEDULE_CONFIG_KEYS = (SCHEDULE_CRON_KEY, SCHEDULE_TIMEZONE_KEY)


def _config_value(value: Any) -> Any:
    """Normalise a configuration value for change detection (unset == empty)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return value


def _saved_config_job_values(saved_config: Dict[str, Any]) -> Dict[str, str]:
    """A saved configuration as job parameter strings (the schedule keys excluded:
    they set the job schedule, not parameters)."""
    values: Dict[str, str] = {}
    for key, value in saved_config.items():
        if key in _SCHEDULE_CONFIG_KEYS:
            continue
        if isinstance(value, (list, dict)):
            values[key] = json.dumps(value)  # complex types as JSON
        elif value is None:
            values[key] = ""
        else:
            values[key] = str(value)
    return values


class ScheduleCronError(ValueError):
    """An invalid ``schedule_cron``. ``code`` is the API error code; the message
    never echoes the submitted value."""
    code = "jobs_schedule_cron_invalid"

    def __init__(self, message: str, code: Optional[str] = None):
        super().__init__(message)
        if code:
            self.code = code


# Local validator (kept in this module; not shared with any other stack).
# Quartz syntax per field: "*", "N", "N-M", "N/S", "*/S", and comma lists of those,
# with month and day-of-week names. L, W and # are not accepted (stricter than Quartz).
# A schedule must fire at most once an hour: seconds and minutes are single values.
_QUARTZ_RANGES = {
    "second": (0, 59), "minute": (0, 59), "hour": (0, 23),
    "day_of_month": (1, 31), "month": (1, 12), "day_of_week": (1, 7), "year": (1970, 2099),
}
_QUARTZ_NAMES = {
    "month": {m: i for i, m in enumerate(
        ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)},
    "day_of_week": {d: i for i, d in enumerate(
        ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"], 1)},
}
_QUARTZ_SHAPE_MESSAGE = (
    "schedule_cron must be a Quartz cron expression with 6 or 7 fields "
    "(e.g. '0 30 2 * * ?')"
)
_CRON_TOO_FREQUENT = "jobs_schedule_cron_too_frequent"
_NUMBER = re.compile(r"[0-9]+")


class WorkflowConfigStaleError(Exception):
    """The saved configuration changed after the client read it (optimistic check).
    Nothing was written. The message carries no data."""
    code = "jobs_config_stale"

    def __init__(self):
        super().__init__(
            "The workflow configuration changed since you loaded it. Reload it and save again."
        )


class WorkflowConfigPushError(Exception):
    """The installed job couldn't be updated with a saved configuration. The saved
    configuration was rolled back to the version the save replaced."""
    code = "jobs_config_push_failed"

    def __init__(self):
        super().__init__(
            "The installed job could not be updated with this configuration. "
            "The saved configuration was rolled back; try again."
        )


class WorkspaceDeploymentPathRequiredError(RuntimeError):
    """A deployed Databricks App has no WORKSPACE_DEPLOYMENT_PATH (#238).

    Its jobs would run the code in the app container, which a job cluster can't
    read ("Cannot read the python file"). ``code``/``params`` are the API error.
    """
    code = "workspace_deployment_path_required"

    def __init__(self, workflow_id: str):
        super().__init__(
            "Set the Workspace Deployment Path under Settings > Jobs before enabling or "
            "starting workflows: without it the job would run code from the app's "
            "container, which a job cluster can't read."
        )
        self.params = {"workflowId": workflow_id}


class JobRunAsError(RuntimeError):
    """The app's service principal isn't known, so a job can't be created or updated
    with run_as. Raised before any job call (fail closed)."""
    code = "jobs_run_as_unavailable"


def _quartz_value(token: str, lo: int, hi: int, names: Dict[str, int]) -> Optional[int]:
    if token.upper() in names:
        return names[token.upper()]
    if _NUMBER.fullmatch(token) and lo <= int(token) <= hi:
        return int(token)
    return None


def _quartz_field_ok(field: str, lo: int, hi: int, names: Dict[str, int]) -> bool:
    for item in field.split(","):
        base, _, step = item.partition("/")
        if step and (not _NUMBER.fullmatch(step) or int(step) < 1):
            return False
        if base == "*":
            continue
        start, dash, end = base.partition("-")
        bounds = [start, end] if dash else [start]
        values = [_quartz_value(b, lo, hi, names) for b in bounds]
        if any(v is None for v in values):
            return False
        if dash and values[0] > values[1]:
            return False
    return True


def validate_quartz_cron(expr: str) -> str:
    """Validate a Quartz cron expression (6 or 7 fields, seconds first, optional year)
    and check that it fires at most once an hour. Returns the normalised expression.

    Rejects: wrong field count, unknown or out-of-range values, both or neither of
    day-of-month and day-of-week set to '?', and any seconds or minutes field that
    is not a single value (for example '* * * * * ?' or '0 */30 * * * ?'). Messages
    name the field, never the submitted value.
    """
    if not isinstance(expr, str):
        raise ScheduleCronError("schedule_cron must be a string")
    fields = expr.split()
    if len(fields) not in (6, 7):
        raise ScheduleCronError(_QUARTZ_SHAPE_MESSAGE)
    second, minute, hour, dom, month, dow, *rest = fields
    values = {
        "second": second, "minute": minute, "hour": hour, "day_of_month": dom,
        "month": month, "day_of_week": dow, "year": rest[0] if rest else "*",
    }
    for name, field in values.items():
        if field == "?" and name in ("day_of_month", "day_of_week"):
            continue
        lo, hi = _QUARTZ_RANGES[name]
        if field == "?" or not _quartz_field_ok(field, lo, hi, _QUARTZ_NAMES.get(name, {})):
            raise ScheduleCronError(f"schedule_cron has an invalid {name.replace('_', '-')} field")
    if (dom == "?") == (dow == "?"):
        raise ScheduleCronError(
            "schedule_cron must set exactly one of day-of-month and day-of-week to '?'"
        )
    if not (_NUMBER.fullmatch(second) and _NUMBER.fullmatch(minute)):
        raise ScheduleCronError(
            "schedule_cron fires more often than hourly; the minimum interval is 1 hour",
            code=_CRON_TOO_FREQUENT,
        )
    return " ".join(fields)

logger = get_logger(__name__)


def add_missing_mapped_entries(
    configuration: Dict[str, Any], definitions: List[WorkflowParameterDefinition]
) -> Dict[str, Any]:
    """Add the YAML default entries with a ``mapping`` id that a saved list lacks.

    A ``tag_sync_configs`` default entry with a ``mapping`` id (for example the
    ``lifecycle_status`` entries of ``uc_tag_sync``) is a named mapping: a saved list
    that has no entry with the same ``entity_type`` and ``mapping`` gets a copy of the
    default appended. So a configuration saved before the mapping existed gets it
    without a manual edit; an entry kept but disabled stays disabled. Entries without
    a ``mapping`` id are never added. Returns a new dict; the input isn't changed.
    """
    result = dict(configuration)
    for definition in definitions:
        if definition.type != 'tag_sync_configs' or not isinstance(definition.default, list):
            continue
        saved = result.get(definition.name)
        if not isinstance(saved, list):
            continue
        present = {
            (entry.get('entity_type'), entry.get('mapping'))
            for entry in saved
            if isinstance(entry, dict) and entry.get('mapping')
        }
        missing = [
            dict(entry) for entry in definition.default
            if isinstance(entry, dict) and entry.get('mapping')
            and (entry.get('entity_type'), entry.get('mapping')) not in present
        ]
        if missing:
            result[definition.name] = [*saved, *missing]
    return result



# Task arguments of the LLM job parameters (a job installed before them lacks them)
LLM_TASK_ARGUMENTS = ['--llm_enabled', '--llm_endpoint', '--llm_check_max_calls_per_run']
# sync_installed_workflow: the installed job's tasks don't match its definition
JOB_SHAPE_UNEXPECTED = 'job_shape_unexpected'
# Warning of a configuration save: the installed job didn't get the new task arguments
JOB_ARGUMENTS_NOT_UPDATED = 'job_arguments_not_updated'
# Task arguments a workflow's definition added after jobs were installed with it.
# Saving its configuration gives an installed job these (see sync_installed_workflow).
CONFIGURATION_TASK_ARGUMENTS: Dict[str, List[str]] = {
    'uc_bulk_import': ['--owner_team_id'],
}


class WorkflowConfigurationError(ValueError):
    """A saved workflow configuration value is invalid (coded, answered with 400)."""

    def __init__(self, code: str, message: str, params: Dict[str, Any]):
        super().__init__(message)
        self.code = code
        self.params = params


def _task_arguments(wf_def: Dict[str, Any], flags: List[str]) -> Dict[str, List[tuple]]:
    """Per task key, the (flag, value) pairs of ``flags`` in the definition's Python tasks."""
    found: Dict[str, List[tuple]] = {}
    for task in wf_def.get('tasks') or []:
        args = ((task or {}).get('spark_python_task') or {}).get('parameters') or []
        pairs = [
            (args[i], args[i + 1]) for i in range(len(args) - 1) if args[i] in flags
        ]
        if pairs:
            found[task.get('task_key')] = pairs
    return found


def _llm_job_parameters(settings: Any) -> Dict[str, str]:
    """The LLM settings a job needs, as job parameters (the job sets them as env vars).

    An empty value keeps the job's own env: the call budget is sent only when the
    app's settings have one (``COMPLIANCE_LLM_CHECK_MAX_CALLS_PER_RUN``, #1486).
    """
    budget = getattr(settings, 'COMPLIANCE_LLM_CHECK_MAX_CALLS_PER_RUN', None)
    return {
        'llm_enabled': 'true' if getattr(settings, 'LLM_ENABLED', False) else 'false',
        'llm_endpoint': str(getattr(settings, 'LLM_ENDPOINT', None) or ''),
        'llm_check_max_calls_per_run': '' if budget is None else str(budget),
    }

# Life-cycle states after which a job run will not change any more
_FINAL_LIFE_CYCLE_STATES = {
    RunLifeCycleState.TERMINATED,
    RunLifeCycleState.SKIPPED,
    RunLifeCycleState.INTERNAL_ERROR,
}


class JobsManager(ThreadBoundDb):
    def __init__(self, db: Session, ws_client: WorkspaceClient, *, workflows_root: Optional[Path] = None, notifications_manager=None, settings=None, workspace_deployer=None):
        self._db = db
        self._client = ws_client
        self._workflows_root = workflows_root or Path(__file__).parent.parent / "workflows"
        self._notifications_manager = notifications_manager
        self._settings = settings
        self._workspace_deployer = workspace_deployer
        self._running_jobs: Dict[int, str] = {}  # run_id -> notification_id
        self._polling_thread: Optional[threading.Thread] = None
        self._stop_polling = threading.Event()
        # Tracks whether any workflows are installed, so the polling thread can
        # skip its per-cycle DB query when there are none. None = unknown (do a
        # DB check on the next cycle); False = confirmed zero (skip the DB so a
        # workflow-free deployment lets Lakebase idle down); True = at least one.
        # Authoritative because JobsManager is a single app-state singleton.
        self._has_installations: Optional[bool] = None
        # Per-workflow callbacks invoked by the poller when a run terminates:
        # handler(db, run_id, result_state). Lets features that track their
        # own run records (e.g. Metadata Generation) finish runs nobody watches.
        self._run_terminated_handlers: Dict[str, Callable[[Session, int, Optional[str]], None]] = {}
        # Callbacks run once per polling cycle that saw installed workflows:
        # handler(db). For features that retry their own unfinished work.
        self._poll_cycle_handlers: List[Callable[[Session], None]] = []

    def register_run_terminated_handler(
        self, workflow_id: str, handler: Callable[[Session, int, Optional[str]], None]
    ) -> None:
        """Register a callback for terminated runs of ``workflow_id``."""
        self._run_terminated_handlers[workflow_id] = handler

    def register_poll_cycle_handler(self, handler: Callable[[Session], None]) -> None:
        """Register a callback invoked on every polling cycle."""
        self._poll_cycle_handlers.append(handler)

    def _run_poll_cycle_handlers(self, db: Session) -> None:
        for handler in self._poll_cycle_handlers:
            try:
                handler(db)
            except Exception as e:
                logger.error("Poll-cycle handler %r failed: %s", handler, e, exc_info=True)
                db.rollback()

    def _notify_run_terminated(self, workflow_id: str, run_id: int, result_state: Optional[str], db: Session) -> None:
        handler = self._run_terminated_handlers.get(workflow_id)
        if handler is None:
            return
        try:
            handler(db, run_id, result_state)
        except Exception as e:
            logger.error(
                "Run-terminated handler for workflow '%s' failed on run %s: %s", workflow_id, run_id, e, exc_info=True,
            )
            db.rollback()

    def list_available_workflows(self) -> List[Dict[str, str]]:
        root = self._workflows_root
        if not root.exists():
            return []
        items: List[Dict[str, str]] = []
        for d in root.iterdir():
            if not d.is_dir():
                continue
            yaml_file = d / f"{d.name}.yaml"
            if not yaml_file.exists():
                continue
            name = d.name
            description = ""
            try:
                with open(yaml_file) as f:
                    data = yaml.safe_load(f) or {}
                    if isinstance(data, dict):
                        name = str(data.get("name", name))
                        if data.get("description"):
                            description = str(data.get("description"))
            except Exception:
                name = d.name
            items.append({"id": d.name, "name": name, "description": description})
        # Sort by name alphabetically
        return sorted(items, key=lambda x: x["name"].lower())

    def _deploy_workflow_code(self, workflow_id: str, wf_def: Dict[str, Any]) -> None:
        """Deploy the workflow's code to the workspace if a deployer is configured."""
        if self._workspace_deployer:
            workflow_dir = self._workflows_root / workflow_id
            if workflow_dir.exists():
                python_package_dir = (
                    self._workflows_root.parent
                    if wf_def.get('deploy_backend_source')
                    else None
                )
                self._workspace_deployer.deploy_workflow(
                    workflow_id,
                    workflow_dir,
                    python_package_dir=python_package_dir,
                )
                logger.info(f"Deployed workflow '{workflow_id}' to workspace")
        elif self._settings and self._settings.WORKSPACE_DEPLOYMENT_PATH:
            logger.error(
                f"WORKSPACE_DEPLOYMENT_PATH is set to '{self._settings.WORKSPACE_DEPLOYMENT_PATH}' "
                f"but WorkspaceDeployer is not initialized. Workflow files will NOT be uploaded. "
                f"The job will be created but will fail at runtime."
            )

    def _run_as(self) -> jobs.JobRunAs:
        """Jobs run as the app's service principal. Fails closed when its application
        ID (DATABRICKS_CLIENT_ID, injected by Databricks Apps) isn't configured."""
        client_id = (
            getattr(self._settings, 'DATABRICKS_CLIENT_ID', None) if self._settings else None
        )
        if not client_id or not str(client_id).strip():
            raise JobRunAsError(
                "The app service principal is not configured (DATABRICKS_CLIENT_ID); "
                "the job was not created or updated."
            )
        return jobs.JobRunAs(service_principal_name=str(client_id).strip())

    _CURRENT = object()

    def deployment_path_required(self, deployment_path: Any = _CURRENT) -> bool:
        """Whether a job created now couldn't reach its code: a deployed Databricks App
        without WORKSPACE_DEPLOYMENT_PATH (or WORKSPACE_APP_PATH). ``deployment_path``:
        the path a save is about to store, instead of the current one. A local run
        derives the path from this file, as before."""
        if self._settings is None:
            return False
        if deployment_path is self._CURRENT:
            deployment_path = getattr(self._settings, 'WORKSPACE_DEPLOYMENT_PATH', None)
        if deployment_path or getattr(self._settings, 'WORKSPACE_APP_PATH', None):
            return False
        from src.common.config import running_on_databricks_app
        return running_on_databricks_app() is not None

    _CODE_FIELDS = (('spark_python_task', 'python_file'), ('notebook_task', 'notebook_path'))

    @classmethod
    def _task_code_path(cls, task: Any) -> Optional[str]:
        """The script or notebook path of a job task, if it has one."""
        for attr, field in cls._CODE_FIELDS:
            path = getattr(getattr(task, attr, None), field, None)
            if isinstance(path, str) and path:
                return path
        return None

    def _job_code_paths(self, job_id: int) -> List[str]:
        job = self._client.jobs.get(job_id=job_id)
        tasks = getattr(getattr(job, 'settings', None), 'tasks', None) or []
        return [p for p in (self._task_code_path(t) for t in tasks) if p]

    def job_code_outside(self, job_id: int, base_path: str) -> bool:
        """Whether an installed job runs code from outside ``base_path`` (e.g. the app
        container, or an earlier deployment path). False when the job can't be read."""
        base = base_path.rstrip('/') + '/'
        try:
            return any(not p.startswith(base) for p in self._job_code_paths(job_id))
        except Exception as e:
            logger.warning("Could not read the tasks of job %s: %s", job_id, e)
            return False

    def _require_reachable_job_code(self, job_id: int, workflow_id: str) -> None:
        """Refuse to start a job of a deployed app whose code is in the app container:
        a job cluster can't read it, so the run could only fail (#238)."""
        from src.common.config import running_on_databricks_app
        if running_on_databricks_app() is None:
            return
        if self.job_code_outside(job_id, str(Path(__file__).parent.parent)):
            return  # not (only) container code
        try:
            in_container = bool(self._job_code_paths(job_id))
        except Exception:
            return
        if in_container:
            raise WorkspaceDeploymentPathRequiredError(workflow_id)

    def _require_deployment_path(self, workflow_id: str) -> None:
        if self.deployment_path_required():
            raise WorkspaceDeploymentPathRequiredError(workflow_id)

    def install_workflow(self, workflow_id: str, *, job_cluster_id: Optional[str] = None) -> int:
        self._require_deployment_path(workflow_id)
        run_as = self._run_as()  # before any code deploy or job call
        wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=job_cluster_id)
        self._deploy_workflow_code(workflow_id, wf_def)

        # Build job settings kwargs from workflow definition
        tasks = self._build_tasks_from_definition(wf_def)
        job_settings_kwargs = {
            'name': wf_def.get('name', workflow_id),
            'tasks': tasks,  # Keep as Task objects
            'run_as': run_as,
        }

        # If YAML defines environments, convert and include them
        if isinstance(wf_def.get('environments'), list):
            env_objs: List[jobs.JobEnvironment] = []
            for env in wf_def['environments']:
                if not isinstance(env, dict):
                    continue
                env_key = env.get('environment_key')
                spec_dict = env.get('spec') or {}
                
                # Convert dependencies list to proper format
                if 'dependencies' in spec_dict and isinstance(spec_dict['dependencies'], list):
                    # Dependencies should be a list of strings like ["pkg==1.0.0", ...]
                    # Create Environment with proper client version
                    # Note: compute.Environment doesn't support env_vars directly
                    # Environment variables need to be passed via spark_conf or job run parameters
                    spec_obj = compute.Environment(
                        client='1',  # Use default Databricks runtime
                        dependencies=spec_dict['dependencies']
                    )
                else:
                    # Try to create Environment from spec_dict as-is
                    try:
                        spec_obj = compute.Environment(**spec_dict)
                    except Exception:
                        # If it fails, pass as dict and let SDK handle it
                        spec_obj = spec_dict
                        
                env_objs.append(jobs.JobEnvironment(environment_key=env_key, spec=spec_obj))
            if env_objs:
                job_settings_kwargs['environments'] = env_objs

        # Check if any tasks need serverless (no cluster_id specified)
        # If so, add default environment for serverless compute
        has_serverless_tasks = any(
            not hasattr(task, 'existing_cluster_id') or task.existing_cluster_id is None
            for task in tasks
        )
        if has_serverless_tasks and 'environments' not in wf_def:
            # Add default serverless environment
            job_settings_kwargs['environments'] = [
                jobs.JobEnvironment(
                    environment_key='default',
                    spec=compute.Environment(
                        client='1'  # Use default Databricks runtime
                    )
                )
            ]
            # Set environment_key on tasks that don't have a cluster
            for task in tasks:
                if not hasattr(task, 'existing_cluster_id') or task.existing_cluster_id is None:
                    task.environment_key = 'default'

        # Schedule: admin-set schedule_cron, else the YAML default
        schedule = self._resolve_schedule(workflow_id, wf_def)
        if schedule is not None:
            job_settings_kwargs['schedule'] = schedule

        if 'continuous' in wf_def and wf_def['continuous']:
            job_settings_kwargs['continuous'] = jobs.Continuous(pause_status=jobs.PauseStatus.UNPAUSED)

        if 'parameters' in wf_def:
            job_settings_kwargs['parameters'] = self._job_parameters(workflow_id, wf_def)

        if 'tags' in wf_def:
            job_settings_kwargs['tags'] = wf_def['tags']

        if 'timeout_seconds' in wf_def:
            job_settings_kwargs['timeout_seconds'] = int(wf_def['timeout_seconds'])

        if 'max_concurrent_runs' in wf_def:
            job_settings_kwargs['max_concurrent_runs'] = int(wf_def['max_concurrent_runs'])

        queue = self._queue_settings(wf_def)
        if queue is not None:
            job_settings_kwargs['queue'] = queue

        if 'email_notifications' in wf_def:
            email_config = wf_def['email_notifications']
            if isinstance(email_config, dict):
                job_settings_kwargs['email_notifications'] = jobs.JobEmailNotifications(
                    on_start=email_config.get('on_start', []),
                    on_success=email_config.get('on_success', []),
                    on_failure=email_config.get('on_failure', []),
                    no_alert_for_skipped_runs=email_config.get('no_alert_for_skipped_runs', False)
                )

        # Create the job directly with kwargs (no JobSettings intermediate object needed)
        created = self._client.jobs.create(**job_settings_kwargs)
        job_id = int(created.job_id)

        # Persist installation to database
        try:
            # Get workspace_id from settings if available
            workspace_id = None
            if self._settings and hasattr(self._settings, 'DATABRICKS_HOST'):
                # Use host as workspace identifier since DATABRICKS_WORKSPACE_ID doesn't exist
                workspace_id = self._settings.DATABRICKS_HOST

            now = utc_now()
            installation = WorkflowInstallation(
                workflow_id=workflow_id,
                name=wf_def.get('name', workflow_id),
                job_id=job_id,
                workspace_id=workspace_id,
                status='installed',
                installed_at=now,
                updated_at=now
            )
            workflow_installation_repo.create(self._db, obj_in=installation)
            self._db.commit()
            logger.info(f"Persisted installation record for workflow '{workflow_id}' with job_id {job_id}")
            # Wake the polling thread: it may have parked itself after confirming
            # zero installations. None forces a DB re-check on the next cycle.
            self._has_installations = None
            self._mark_enable_requests_handled(workflow_id)
        except Exception as e:
            logger.error(f"Failed to persist installation record for workflow '{workflow_id}': {e}")
            self._db.rollback()
            # Don't fail the installation if DB persist fails, but log it

        return job_id

    def _mark_enable_requests_handled(self, workflow_id: str) -> None:
        """Installing the job decides the users' requests to enable it: the ``handled``
        marker takes them out of My actions and lets a later ask through the dedup once the
        job is removed again (#1527 review). The handle path commits, and rolls back and
        logs on an error, so it never fails the installation."""
        if not self._notifications_manager:
            return
        self._notifications_manager.handle_actionable_notification(
            self._db, 'handle_job_enable_request', {'workflow_id': workflow_id},
        )

    @staticmethod
    def _queue_settings(wf_def: Dict[str, Any]) -> Optional[jobs.QueueSettings]:
        """The YAML's ``queue: {enabled: ...}``: queued runs past ``max_concurrent_runs``
        wait instead of being SKIPPED."""
        queue = wf_def.get('queue')
        if not isinstance(queue, dict) or 'enabled' not in queue:
            return None
        return jobs.QueueSettings(enabled=bool(queue['enabled']))

    def redeploy_workflow(self, workflow_id: str, job_id: int) -> None:
        """Upload an installed workflow's code to the deployment path and point its
        job's tasks at it, e.g. after WORKSPACE_DEPLOYMENT_PATH was set or changed (#238).

        Only the tasks' script/notebook paths and the job parameters (which name the
        uploaded backend source) change; the tasks are copied from the job as it is,
        so its compute, environments, schedule, pause state and other edits stay.
        Raises when the code can't be uploaded or the job's tasks don't match the
        definition (nothing is changed then).
        """
        self._require_deployment_path(workflow_id)
        if self._workspace_deployer is None:
            raise RuntimeError("No workspace deployer for the deployment path; the code was not uploaded")
        wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=None)
        wanted = {}  # task key -> its code path under the deployment path
        for t in wf_def.get('tasks') or []:
            for attr, field in self._CODE_FIELDS:
                part = t.get(attr) if isinstance(t, dict) else None
                if isinstance(part, dict) and part.get(field):
                    wanted[t.get('task_key')] = part[field]
                    break
        job = self._client.jobs.get(job_id=job_id)
        tasks = list(getattr(job.settings, 'tasks', None) or [])
        by_key = {getattr(t, 'task_key', None): t for t in tasks}
        # has_more: over 100 tasks, the list is cut; an update must never write part of it
        if getattr(job, 'has_more', False) or any(
            self._task_code_path(by_key.get(key)) is None for key in wanted
        ):
            raise RuntimeError(f"Job {job_id} doesn't have the tasks of workflow '{workflow_id}'")
        self._deploy_workflow_code(workflow_id, wf_def)
        for key, path in wanted.items():
            task = by_key[key]
            if getattr(getattr(task, 'spark_python_task', None), 'python_file', None):
                task.spark_python_task.python_file = path
            else:
                task.notebook_task.notebook_path = path
        self._client.jobs.update(
            job_id=job_id,
            new_settings=jobs.JobSettings(
                tasks=tasks,
                parameters=self._build_persisted_job_parameters(workflow_id, wf_def),
            ),
        )

    def update_workflow(self, workflow_id: str, job_id: int, *, job_cluster_id: Optional[str] = None) -> None:
        self._require_deployment_path(workflow_id)
        run_as = self._run_as()  # before any job call
        wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=job_cluster_id)

        # Build job settings with additional configuration options
        job_settings = jobs.JobSettings(
            name=wf_def.get('name'),
            tasks=self._build_tasks_from_definition(wf_def),
            run_as=run_as,
        )
        
        # Include environments if defined in YAML
        if isinstance(wf_def.get('environments'), list):
            env_objs: List[jobs.JobEnvironment] = []
            for env in wf_def['environments']:
                if not isinstance(env, dict):
                    continue
                env_key = env.get('environment_key')
                spec_dict = env.get('spec') or {}
                
                # Convert dependencies list to proper format
                if 'dependencies' in spec_dict and isinstance(spec_dict['dependencies'], list):
                    # Dependencies should be a list of strings like ["pkg==1.0.0", ...]
                    # Create Environment with proper client version
                    # Note: compute.Environment doesn't support env_vars directly
                    # Environment variables need to be passed via spark_conf or job run parameters
                    spec_obj = compute.Environment(
                        client='1',  # Use default Databricks runtime
                        dependencies=spec_dict['dependencies']
                    )
                else:
                    # Try to create Environment from spec_dict as-is
                    try:
                        spec_obj = compute.Environment(**spec_dict)
                    except Exception:
                        # If it fails, pass as dict and let SDK handle it
                        spec_obj = spec_dict
                        
                env_objs.append(jobs.JobEnvironment(environment_key=env_key, spec=spec_obj))
            if env_objs:
                job_settings.environments = env_objs

        # Schedule: admin-set schedule_cron, else the YAML default
        schedule = self._resolve_schedule(workflow_id, wf_def)
        if schedule is not None:
            job_settings.schedule = schedule
        
        if 'continuous' in wf_def and wf_def['continuous']:
            job_settings.continuous = jobs.Continuous(pause_status=jobs.PauseStatus.UNPAUSED)
        
        if 'parameters' in wf_def:
            job_settings.parameters = self._job_parameters(workflow_id, wf_def)
        
        if 'tags' in wf_def:
            job_settings.tags = wf_def['tags']
        
        if 'timeout_seconds' in wf_def:
            job_settings.timeout_seconds = int(wf_def['timeout_seconds'])
        
        if 'max_concurrent_runs' in wf_def:
            job_settings.max_concurrent_runs = int(wf_def['max_concurrent_runs'])

        queue = self._queue_settings(wf_def)
        if queue is not None:
            job_settings.queue = queue
        
        if 'email_notifications' in wf_def:
            email_config = wf_def['email_notifications']
            if isinstance(email_config, dict):
                job_settings.email_notifications = jobs.JobEmailNotifications(
                    on_start=email_config.get('on_start', []),
                    on_success=email_config.get('on_success', []),
                    on_failure=email_config.get('on_failure', []),
                    no_alert_for_skipped_runs=email_config.get('no_alert_for_skipped_runs', False)
                )
        
        self._client.jobs.update(job_id=job_id, new_settings=job_settings)

    def _job_parameters(
        self, workflow_id: str, wf_def: Dict[str, Any], saved: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Job parameters with their defaults set to what a manual run would pass
        (saved configuration + the app's database connection), so scheduled runs,
        which get only the defaults, connect to the right database and schema."""
        params = wf_def.get('parameters')
        if not isinstance(params, dict):
            return params
        # Same normalization as get_workflow_configuration: named default entries
        # (e.g. tag_sync_configs) must be present for scheduled runs too.
        if saved is not None:
            saved = add_missing_mapped_entries(
                saved, self.get_workflow_parameter_definitions(workflow_id)
            )
        # A failure surfaces (install, update, push), as before: a scheduled run with
        # YAML-only defaults would connect to an empty database host.
        resolved = self.get_merged_job_parameters(workflow_id, saved_config=saved)
        return [
            jobs.JobParameter(name=key, default=resolved.get(key, str(value)))
            for key, value in params.items()
        ]

    def _resolve_schedule(
        self, workflow_id: str, wf_def: Dict[str, Any], saved: Optional[Dict[str, Any]] = None,
    ) -> Optional[jobs.CronSchedule]:
        """The job schedule: the saved ``schedule_cron`` (unpaused) if an admin set
        one, otherwise the workflow YAML's ``schedule`` block, otherwise none.
        ``saved`` overrides the stored configuration (a save in progress)."""
        if saved is None:
            saved = self.get_workflow_configuration(workflow_id) or {}
        cron = saved.get(SCHEDULE_CRON_KEY)
        yaml_schedule = wf_def.get('schedule') if isinstance(wf_def.get('schedule'), dict) else None
        if isinstance(cron, str) and cron.strip():
            timezone = (
                saved.get(SCHEDULE_TIMEZONE_KEY)
                or (yaml_schedule or {}).get('timezone_id')
                or 'UTC'
            )
            return jobs.CronSchedule(
                quartz_cron_expression=validate_quartz_cron(cron),
                timezone_id=str(timezone),
                pause_status=jobs.PauseStatus.UNPAUSED,
            )
        if yaml_schedule:
            return jobs.CronSchedule(
                quartz_cron_expression=yaml_schedule.get('quartz_cron_expression'),
                timezone_id=yaml_schedule.get('timezone_id', 'UTC'),
                pause_status=jobs.PauseStatus(yaml_schedule.get('pause_status', 'UNPAUSED')),
            )
        return None

    def _push_job_settings(
        self, workflow_id: str, saved: Dict[str, Any], *, schedule: bool, parameters: bool,
    ) -> Optional[int]:
        """Push the schedule and/or parameter defaults that follow from ``saved``
        to the installed Databricks job (no-op if the workflow isn't installed).
        Returns the job id that was updated."""
        inst = workflow_installation_repo.get_by_workflow_id(self._db, workflow_id=workflow_id)
        if not inst or not getattr(inst, 'job_id', None) or not (schedule or parameters):
            return None
        job_id = int(inst.job_id)
        run_as = self._run_as()  # before any job call
        wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=None)
        new_settings = jobs.JobSettings(run_as=run_as)
        fields_to_remove: List[str] = []
        if schedule:
            cron = self._resolve_schedule(workflow_id, wf_def, saved)
            if cron is not None:
                new_settings.schedule = cron
            else:
                fields_to_remove.append('schedule')
            logger.info(
                f"Applying schedule to job {job_id} ({workflow_id}): "
                f"{cron.quartz_cron_expression if cron else 'none'}"
            )
        if parameters and 'parameters' in wf_def:
            new_settings.parameters = self._job_parameters(workflow_id, wf_def, saved)
        kwargs: Dict[str, Any] = {"job_id": job_id, "new_settings": new_settings}
        if fields_to_remove:
            kwargs["fields_to_remove"] = fields_to_remove
        self._client.jobs.update(**kwargs)
        return job_id

    def remove_workflow(self, job_id: int) -> None:
        self._client.jobs.delete(job_id=job_id)

        # Remove from database
        try:
            db_obj = workflow_installation_repo.get_by_job_id(self._db, job_id=job_id)
            if db_obj:
                workflow_installation_repo.remove(self._db, id=db_obj.id)
                self._db.commit()
                logger.info(f"Removed installation record for job_id {job_id}")
        except Exception as e:
            logger.error(f"Failed to remove installation record for job_id {job_id}: {e}")
            self._db.rollback()

    def run_job(self, job_id: int, job_name: Optional[str] = None, job_parameters: Optional[Dict[str, str]] = None, workflow_id: Optional[str] = None) -> int:
        """Run a job and create a progress notification.
        
        Args:
            job_id: Databricks job ID to run
            job_name: Optional job name for notifications
            job_parameters: Optional dict of parameter name->value for the job (ad-hoc overrides)
            workflow_id: Optional workflow ID to enable auto-injection of database params
        
        Returns:
            run_id: Databricks run ID
        """
        # A deployed app's job whose code is in the app container can only fail (#238)
        self._require_reachable_job_code(job_id, workflow_id or job_name or str(job_id))
        # Prepare run_now arguments
        run_now_kwargs = {"job_id": job_id}
        
        # Merge saved configuration with database params and ad-hoc params
        merged_params = {}
        if workflow_id:
            # Auto-inject database params and merge with any saved configuration
            merged_params = self.get_merged_job_parameters(workflow_id, ad_hoc_params=job_parameters)
        elif job_parameters:
            # No workflow_id provided, use ad-hoc params as-is
            merged_params = job_parameters
        
        # Add parameters if any exist
        if merged_params:
            run_now_kwargs["job_parameters"] = merged_params
        
        run = self._client.jobs.run_now(**run_now_kwargs)
        run_id = int(run.run_id)

        if self._notifications_manager:
            # The job runs now: a failing progress notification must not hide its run id
            # from the caller, which would leave the run untracked
            try:
                # Get job name if not provided
                if not job_name:
                    job = self._client.jobs.get(job_id=job_id)
                    job_name = job.settings.name if job.settings else f"Job {job_id}"

                # Create progress notification for admin users
                notification_id = self._create_job_progress_notification(job_name, run_id)
                self._running_jobs[run_id] = notification_id

                # Start monitoring thread
                monitor_thread = threading.Thread(
                    target=self._monitor_job_progress,
                    args=(run_id, job_name, notification_id),
                    daemon=True
                )
                monitor_thread.start()
            except Exception as e:
                logger.warning("Job %s run %s started, but its progress notification failed: %s", job_id, run_id, e)

        return run_id

    def find_job_by_name(self, job_name: str) -> Optional[jobs.Job]:
        all_jobs = self._client.jobs.list()
        return next((job for job in all_jobs if job.settings.name == job_name), None)

    # --- Configuration Management ---
    
    def get_workflow_parameter_definitions(self, workflow_id: str) -> List[WorkflowParameterDefinition]:
        """Get parameter definitions from workflow YAML configurable_parameters section.
        
        Args:
            workflow_id: Workflow identifier
            
        Returns:
            List of parameter definitions from YAML
        """
        try:
            yaml_path = self._workflows_root / workflow_id / f"{workflow_id}.yaml"
            if not yaml_path.exists():
                logger.warning(f"Workflow YAML not found: {yaml_path}")
                return []
            
            with open(yaml_path) as f:
                data = yaml.safe_load(f) or {}
            
            config_params = data.get('configurable_parameters', [])
            if not isinstance(config_params, list):
                return []
            
            # Parse each parameter definition
            definitions = []
            for param_def in config_params:
                if not isinstance(param_def, dict):
                    continue
                try:
                    definitions.append(WorkflowParameterDefinition(**param_def))
                except Exception as e:
                    logger.warning(f"Invalid parameter definition in {workflow_id}: {e}")
                    continue
            
            return definitions
        except Exception as e:
            logger.error(f"Error reading parameter definitions for {workflow_id}: {e}")
            return []
    
    def get_workflow_configuration(self, workflow_id: str) -> Optional[Dict[str, Any]]:
        """Get saved configuration for a workflow from database.
        
        Args:
            workflow_id: Workflow identifier
            
        Returns:
            Configuration dict or None if not found. Named mappings of the YAML defaults
            that the saved configuration lacks are added (see add_missing_mapped_entries).
        """
        saved = workflow_configuration_repo.get_configuration_dict(
            self._db, workflow_id=workflow_id
        )
        if saved is None:
            return None
        return add_missing_mapped_entries(
            saved, self.get_workflow_parameter_definitions(workflow_id)
        )
    
    def get_workflow_configuration_version(self, workflow_id: str) -> int:
        """Stored version of the workflow's configuration; 0 if nothing is saved yet."""
        return workflow_configuration_repo.get_version(self._db, workflow_id=workflow_id)

    def update_workflow_configuration(
        self, workflow_id: str, configuration: Dict[str, Any], *, expected_version: Optional[int] = None,
    ) -> WorkflowConfigurationSaved:
        """Update workflow configuration in database.

        Args:
            workflow_id: Workflow identifier
            configuration: Parameter name -> value mapping
            expected_version: The version the client read; a different stored version
                raises WorkflowConfigStaleError. None (no version sent) skips the check.

        Returns:
            Updated configuration

        Raises:
            ValueError: ``schedule_cron`` isn't a Quartz cron expression.
            WorkflowConfigurationError: a ``team`` parameter names no existing team
            (``team_not_found``). Nothing is saved then.
            WorkflowConfigStaleError: the configuration changed since ``expected_version``.
        """
        configuration = dict(configuration or {})
        configuration = self._checked_configuration(workflow_id, configuration)
        cron = configuration.get(SCHEDULE_CRON_KEY)
        if cron not in (None, "") and not isinstance(cron, str):
            # A non-string would be saved but ignored by _resolve_schedule.
            raise ScheduleCronError("schedule_cron must be a string")
        if isinstance(cron, str) and cron.strip():
            configuration[SCHEDULE_CRON_KEY] = validate_quartz_cron(cron)

        # Changes take effect on the installed job right away (scheduled runs
        # only see the job's own schedule and parameter defaults). Each is pushed only
        # when it changed: the schedule when a schedule key changed (so an unrelated
        # save never resets it), the parameter defaults when the job parameters this
        # save produces differ from the stored configuration's. A save that changes
        # neither makes no job call, so it doesn't need the app's service principal
        # (DATABRICKS_CLIENT_ID; absent in local development).
        current = self.get_workflow_configuration(workflow_id) or {}

        def changed(keys) -> bool:
            return any(
                _config_value(current.get(k)) != _config_value(configuration.get(k)) for k in keys
            )

        push_parameters = self._job_parameters_changed(workflow_id, current, configuration)

        # Order: the saved configuration is committed first, then the job is updated.
        # If the job update fails, the saved row goes back to what it was (below).
        # Optimistic save: the write succeeds only if the version is still the one the
        # client read. A stale save writes nothing and changes nothing on the job.
        # Without a version (last write wins) a lost race is retried once: a concurrent
        # first save (unique workflow_id) or a row deleted under the UPDATE.
        for attempt in range(1 if expected_version is not None else 2):
            previous = workflow_configuration_repo.get_by_workflow_id(
                self._db, workflow_id=workflow_id,
            )
            previous_raw = previous.configuration if previous is not None else None
            prior_version = workflow_configuration_repo.get_version(
                self._db, workflow_id=workflow_id,
            )
            try:
                new_version = workflow_configuration_repo.compare_and_set(
                    self._db,
                    workflow_id=workflow_id,
                    expected_version=expected_version,
                    configuration=configuration,
                )
            except IntegrityError:
                # Two first saves raced: the unique workflow_id rejected the second.
                self._db.rollback()
                new_version = None
            if new_version is not None:
                break
        if new_version is None:
            raise WorkflowConfigStaleError()
        self._db.commit()

        try:
            self._push_job_settings(
                workflow_id, configuration,
                schedule=changed(_SCHEDULE_CONFIG_KEYS), parameters=push_parameters,
            )
        except Exception as e:
            # Log the exception type only: its text can carry the submitted values.
            logger.error(
                f"Could not update the job for workflow '{workflow_id}' "
                f"({type(e).__name__}); restoring the saved configuration"
            )
            try:
                restored = workflow_configuration_repo.restore(
                    self._db,
                    workflow_id=workflow_id,
                    from_version=new_version,
                    previous_configuration=previous_raw,
                    previous_version=prior_version,
                )
                self._db.commit()
            except Exception as restore_error:
                # Keep the push failure as the answer; the restore failure is logged.
                self._db.rollback()
                restored = None
                logger.error(
                    f"Could not restore the saved configuration of workflow '{workflow_id}' "
                    f"({type(restore_error).__name__}); it stays at version {new_version} "
                    "while the job was not updated"
                )
            if restored is False:
                logger.error(
                    f"Saved configuration of workflow '{workflow_id}' changed again during "
                    "the failed save; it was left in place"
                )
            if isinstance(e, JobRunAsError):
                raise  # its message says what is missing; nothing was pushed
            raise WorkflowConfigPushError() from e

        # A job installed before the definition added task arguments gets them now, when
        # the save changed the job's parameters (so a save that changes nothing still
        # makes no job call). The configuration is saved either way: a job that can't be
        # updated is a warning.
        warnings = []
        required_arguments = CONFIGURATION_TASK_ARGUMENTS.get(workflow_id)
        if required_arguments and push_parameters:
            warning = self._give_installed_job_arguments(workflow_id, required_arguments)
            if warning:
                warnings.append(warning)

        # Return as Pydantic model
        config_dict = workflow_configuration_repo.get_configuration_dict(self._db, workflow_id=workflow_id)
        return WorkflowConfigurationSaved(
            workflow_id=workflow_id, configuration=config_dict or {}, warnings=warnings,
        )

    def _give_installed_job_arguments(
        self, workflow_id: str, required_arguments: List[str]
    ) -> Optional[Dict[str, Any]]:
        """Give a job installed before ``required_arguments`` those arguments.

        The configuration is saved already: a job that can't be updated (the app
        lacks permission, or the job was changed in Databricks) is a coded
        warning, not an error. The job then doesn't pass the new values until
        it is reinstalled.
        """
        params = {'workflow_id': workflow_id, 'arguments': required_arguments}
        try:
            outcome = self.sync_installed_workflow(
                workflow_id, required_arguments=required_arguments,
            )
        except Exception as e:
            logger.warning(
                "Could not give the installed job of workflow '%s' the arguments %s: %s",
                workflow_id, required_arguments, e,
            )
            outcome = JOB_SHAPE_UNEXPECTED
        if outcome != JOB_SHAPE_UNEXPECTED:
            return None
        return {
            'code': JOB_ARGUMENTS_NOT_UPDATED, 'params': params,
            'message': f"The installed job of '{workflow_id}' could not be updated, so it "
                       f"doesn't pass {', '.join(required_arguments)} yet. Reinstall the job.",
        }

    def _checked_configuration(
        self, workflow_id: str, configuration: Dict[str, Any]
    ) -> Dict[str, Any]:
        """``configuration`` with each ``team`` parameter checked and trimmed.

        A blank team is stored as None (no team); any other value must be the id
        of an existing team.
        """
        team_params = {
            d.name for d in self.get_workflow_parameter_definitions(workflow_id)
            if d.type == 'team'
        }
        if not team_params:
            return configuration
        from src.db_models.teams import TeamDb

        checked = dict(configuration)
        for name in team_params & checked.keys():
            value = checked[name]
            team_id = str(value).strip() if value is not None else ''
            if not team_id:
                checked[name] = None
                continue
            if self._db.query(TeamDb.id).filter(TeamDb.id == team_id).first() is None:
                raise WorkflowConfigurationError(
                    'team_not_found',
                    f"Team '{team_id}' of parameter '{name}' does not exist",
                    {'parameter': name, 'team_id': team_id},
                )
            checked[name] = team_id
        return checked

    def _job_parameters_changed(
        self, workflow_id: str, before: Dict[str, Any], after: Dict[str, Any],
    ) -> bool:
        """Whether saving ``after`` over ``before`` changes the installed job's
        parameter defaults. False when the workflow isn't installed or has no job
        parameters. Compares only what the configuration contributes (the app-derived
        values are the same on both sides), so it makes no workspace or Lakebase
        lookup. If it can't be worked out, True: the push then reports the error and
        the save is rolled back, as before.

        The job's current defaults aren't read, so app-derived values baked into the
        job earlier (database host, schema, app version) are not refreshed by a save
        that leaves the configuration's parameters as they are; installing the
        workflow again refreshes them."""
        inst = workflow_installation_repo.get_by_workflow_id(self._db, workflow_id=workflow_id)
        if not inst or not getattr(inst, 'job_id', None):
            return False
        try:
            wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=None)
            params = wf_def.get('parameters')
            if not isinstance(params, dict) or not params:
                return False
            definitions = self.get_workflow_parameter_definitions(workflow_id)

            def values(saved: Dict[str, Any]) -> Dict[str, Optional[str]]:
                # Same normalization as _job_parameters (named default entries).
                normalized = add_missing_mapped_entries(dict(saved), definitions)
                job_values = _saved_config_job_values(normalized)
                return {key: job_values.get(key) for key in params}

            return values(before) != values(after)
        except Exception as e:
            logger.warning(
                f"Could not compare the job parameters of workflow '{workflow_id}' "
                f"({type(e).__name__}); pushing them"
            )
            return True

    def refresh_installed_job_parameters(self, workflow_id: str) -> bool:
        """Write the effective parameters into the installed job's defaults.

        A Databricks schedule starts the job directly and therefore does not pass
        through run_job(), where Ontos normally injects saved configuration and
        app parameters. Keeping the installed job defaults in sync gives scheduled
        runs the same effective parameters as manual runs. Returns whether an
        installed job was updated.
        """
        installation = workflow_installation_repo.get_by_workflow_id(
            self._db, workflow_id=workflow_id
        )
        if installation is None:
            return False
        wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=None)
        if 'parameters' not in wf_def:
            return False
        self._client.jobs.update(
            job_id=int(installation.job_id),
            new_settings=jobs.JobSettings(
                parameters=self._build_persisted_job_parameters(workflow_id, wf_def)
            ),
        )
        return True

    def sync_installed_workflow(
        self, workflow_id: str, *, required_arguments: List[str],
    ) -> Optional[str]:
        """Give the installed job the current parameters, and old tasks the new arguments.

        A job installed by an older version lacks the task arguments the
        definition added since (``required_arguments``, each followed by its
        value in the definition). Then the workflow's code is redeployed and
        those arguments are appended to the tasks copied from the job as it
        is, so the user's changes (cluster, retries, timeouts, other tasks)
        stay. A job whose tasks don't match the definition (a task missing, not
        a Python script task, or a task list ``jobs.get`` cut off) is not
        rewritten: only its parameters are, and
        ``JOB_SHAPE_UNEXPECTED`` is returned. Returns None otherwise (also when
        the workflow isn't installed). Databricks errors are raised.
        """
        installation = workflow_installation_repo.get_by_workflow_id(
            self._db, workflow_id=workflow_id
        )
        if installation is None:
            return None
        job_id = int(installation.job_id)
        wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=None)
        wanted = _task_arguments(wf_def, required_arguments)
        job = self._client.jobs.get(job_id=job_id)
        tasks = list(getattr(job.settings, 'tasks', None) or [])
        by_key = {getattr(t, 'task_key', None): t for t in tasks}
        # has_more: over 100 tasks, the list is cut; an update must never write part of it
        if getattr(job, 'has_more', False) or not wanted or any(
            getattr(by_key.get(key), 'spark_python_task', None) is None for key in wanted
        ):
            logger.warning(
                "Installed job %s of workflow '%s' doesn't have the tasks of its definition; "
                "only its parameters are updated", job_id, workflow_id,
            )
            self.refresh_installed_job_parameters(workflow_id)
            return JOB_SHAPE_UNEXPECTED

        changed = False
        for key, pairs in wanted.items():
            python_task = by_key[key].spark_python_task
            current = list(python_task.parameters or [])
            missing = [p for p in pairs if p[0] not in current]
            if missing:
                python_task.parameters = current + [x for pair in missing for x in pair]
                changed = True
        if not changed:
            self.refresh_installed_job_parameters(workflow_id)
            return None

        # The installed script predates the arguments: deploy the current one
        self._deploy_workflow_code(workflow_id, wf_def)
        self._client.jobs.update(
            job_id=job_id,
            new_settings=jobs.JobSettings(
                tasks=tasks,
                parameters=self._build_persisted_job_parameters(workflow_id, wf_def),
            ),
        )
        return None

    def _build_persisted_job_parameters(
        self, workflow_id: str, wf_def: Dict[str, Any]
    ) -> Any:
        """Build job defaults that also work when Databricks starts a schedule.

        YAML defaults define the parameter set. Saved user configuration and
        auto-detected app database values replace those defaults, matching the
        parameters supplied by :meth:`run_job` for an Ontos-initiated run.
        """
        params = wf_def.get('parameters')
        if not isinstance(params, dict):
            return params

        effective = self.get_merged_job_parameters(workflow_id)
        return [
            jobs.JobParameter(
                name=name,
                default=effective.get(name, str(yaml_default)),
            )
            for name, yaml_default in params.items()
        ]
    
    def get_merged_job_parameters(
        self,
        workflow_id: str,
        ad_hoc_params: Optional[Dict[str, str]] = None,
        *,
        saved_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, str]:
        """Merge saved configuration with ad-hoc parameters for job execution.
        
        Saved configuration values are converted to strings and merged with ad-hoc parameters.
        Ad-hoc parameters take precedence over saved configuration.
        
        Also automatically injects system-level database connection parameters from settings.
        
        Args:
            workflow_id: Workflow identifier
            ad_hoc_params: Optional runtime parameters to override saved config
            saved_config: Use this configuration instead of the stored one
            
        Returns:
            Merged parameters dict (all values as strings for job submission)
        """
        merged: Dict[str, str] = {}
        
        # Load saved configuration (unless the caller passes the one being saved)
        if saved_config is None:
            saved_config = self.get_workflow_configuration(workflow_id)
        if saved_config:
            merged.update(_saved_config_job_values(saved_config))
        
        # Inject system-level database connection parameters from settings
        # These are required for workflows that connect to the app's database
        if self._settings:
            # Get Lakebase identifier from app resources (same as database.py)
            lakebase_instance = ''
            try:
                from src.common.database import get_lakebase_info
                app_name = getattr(self._settings, 'DATABRICKS_APP_NAME', None)
                if app_name and self._client:
                    info = get_lakebase_info(app_name, self._client)
                    if info:
                        lakebase_instance = info.identifier
                        logger.info(f"Auto-detected Lakebase ({info.lakebase_type}): {lakebase_instance}")
                if not lakebase_instance:
                    logger.warning(f"Could not auto-detect Lakebase info for app '{app_name}'")
            except Exception as e:
                logger.warning(f"Failed to get Lakebase info: {e}")
            
            db_params = {
                'lakebase_instance_name': lakebase_instance,
                'postgres_host': str(getattr(self._settings, 'PGHOST', '') or ''),
                'postgres_db': str(getattr(self._settings, 'PGDATABASE', '') or ''),
                'postgres_port': str(getattr(self._settings, 'PGPORT', '5432') or '5432'),
                'postgres_schema': str(getattr(self._settings, 'PGSCHEMA', 'public') or 'public'),
                # The app's SQL warehouse (workflows that read through SQL, e.g. the ARF ADM schema)
                'databricks_warehouse_id': str(getattr(self._settings, 'DATABRICKS_WAREHOUSE_ID', '') or ''),
                # Telemetry parameters for WorkspaceClient identification
                'product_name': 'ontos',
                'product_version': __version__,
                # The app's effective LLM settings (Settings > LLM over the env), for
                # the LLM_CHECK rules of compliance runs
                **_llm_job_parameters(self._settings),
            }
            # Only inject if workflow YAML defines these parameters
            try:
                wf_def = self._get_workflow_definition(workflow_id, job_cluster_id=None)
                wf_params = wf_def.get('parameters', {})
                if isinstance(wf_params, dict):
                    for param_name, param_value in db_params.items():
                        if param_name in wf_params:
                            # Only inject if not already set by user config (an empty saved value is unset)
                            if not merged.get(param_name):
                                merged[param_name] = str(param_value)
            except Exception as e:
                logger.warning(f"Could not check workflow parameters for {workflow_id}: {e}")
        
        # Merge ad-hoc parameters (these override everything)
        if ad_hoc_params:
            merged.update(ad_hoc_params)
        
        return merged

    # --- internals ---
    def _get_workflow_definition(self, workflow_id: str, *, job_cluster_id: Optional[str]) -> Dict[str, Any]:
        base = self._workflows_root / workflow_id
        if not base.exists():
            raise ValueError(f"Workflow not found: {workflow_id}")
        yaml_path = base / f"{workflow_id}.yaml"
        ini_path = base / "job.ini"
        wf: Dict[str, Any]
        if yaml_path.exists():
            with open(yaml_path) as f:
                wf = yaml.safe_load(f) or {}
        elif ini_path.exists():
            config = configparser.ConfigParser()
            config.read(ini_path)
            wf = {
                "name": config.get("job", "name", fallback=workflow_id),
                "format": config.get("job", "format", fallback="MULTI_TASK"),
                "tasks": []
            }
            for section in config.sections():
                if not section.startswith("task:"):
                    continue
                tkey = section.split(":", 1)[1]
                task: Dict[str, Any] = {"task_key": tkey}
                nb = config.get(section, "notebook_path", fallback=None)
                if nb:
                    task["notebook_task"] = {"notebook_path": nb}
                wheel = config.get(section, "python_wheel_task", fallback=None)
                if wheel:
                    try:
                        task["python_wheel_task"] = json.loads(wheel)
                    except Exception:
                        logger.warning(f"Invalid python_wheel_task JSON in {ini_path} for {tkey}")
                wf["tasks"].append(task)
        else:
            raise ValueError(f"Workflow definition not found: {yaml_path} or {ini_path}")

        # Handle cluster configuration
        # If job_cluster_id is None, tasks will use Databricks serverless compute
        # by omitting cluster parameters (existing_cluster_id, new_cluster)
        if isinstance(wf.get("tasks"), list):
            for t in wf["tasks"]:
                if job_cluster_id:
                    # Set the configured cluster ID, overriding any placeholder
                    if "new_cluster" not in t:
                        t["existing_cluster_id"] = job_cluster_id
                else:
                    # Remove placeholder cluster IDs to enable serverless
                    if t.get("existing_cluster_id") in ["cluster-id", ""]:
                        del t["existing_cluster_id"]

        # Resolve relative paths to absolute workspace paths
        # Priority 1: Use WORKSPACE_DEPLOYMENT_PATH for containerized Apps
        # Priority 2: Use WORKSPACE_APP_PATH for local dev with remote jobs
        # Priority 3: Derive from __file__ (legacy, works when app runs in workspace)
        if self._settings and self._settings.WORKSPACE_DEPLOYMENT_PATH:
            # Use deployment path (for containerized Databricks Apps)
            base_path = self._settings.WORKSPACE_DEPLOYMENT_PATH
        elif self._settings and self._settings.WORKSPACE_APP_PATH:
            # Use configured workspace path (for local dev with remote jobs)
            base_path = self._settings.WORKSPACE_APP_PATH
        else:
            # Derive from __file__ (works when app runs in workspace)
            base_path = str(Path(__file__).parent.parent)

        if wf.get('deploy_backend_source'):
            parameters = wf.setdefault('parameters', {})
            if isinstance(parameters, dict):
                if self._settings and self._settings.WORKSPACE_DEPLOYMENT_PATH:
                    backend_source_path = f"{base_path}/{workflow_id}/backend_src.zip"
                else:
                    # Both non-deployment base paths name the ``src`` package directory:
                    # WORKSPACE_APP_PATH is configured as ``.../src/backend/src``; the
                    # fallback derives ``.../backend/src`` from this file at
                    # ``.../backend/src/controller/jobs_manager.py``. ``from src.*``
                    # therefore needs exactly their parent, ``.../src/backend`` or
                    # ``.../backend``, on sys.path.
                    backend_source_path = str(Path(base_path).parent)
                parameters['backend_source_path'] = backend_source_path

        # Helper: detect URI scheme like file:, dbfs:, s3:, etc.
        def _has_scheme(path: str) -> bool:
            return bool(re.match(r'^[a-zA-Z][a-zA-Z0-9+\-.]*:', path))

        if isinstance(wf.get("tasks"), list):
            for t in wf["tasks"]:
                # Handle notebook_task
                if 'notebook_task' in t and isinstance(t['notebook_task'], dict):
                    notebook_path = t['notebook_task'].get('notebook_path', '')
                    if notebook_path and not notebook_path.startswith('/') and not _has_scheme(notebook_path):
                        # Convert to workspace path
                        # If using WORKSPACE_DEPLOYMENT_PATH, workflow is deployed directly there
                        # Otherwise, workflow is nested under src/workflows
                        if self._settings and self._settings.WORKSPACE_DEPLOYMENT_PATH:
                            workspace_path = f"{base_path}/{workflow_id}/{notebook_path}"
                        else:
                            workspace_path = f"{base_path}/workflows/{workflow_id}/{notebook_path}"
                        t['notebook_task']['notebook_path'] = workspace_path

                # Handle spark_python_task
                if 'spark_python_task' in t and isinstance(t['spark_python_task'], dict):
                    python_file = t['spark_python_task'].get('python_file', '')
                    if python_file and not python_file.startswith('/') and not _has_scheme(python_file):
                        # Convert to workspace path
                        # If using WORKSPACE_DEPLOYMENT_PATH, workflow is deployed directly there
                        # Otherwise, workflow is nested under src/workflows
                        if self._settings and self._settings.WORKSPACE_DEPLOYMENT_PATH:
                            workspace_path = f"{base_path}/{workflow_id}/{python_file}"
                        else:
                            workspace_path = f"{base_path}/workflows/{workflow_id}/{python_file}"
                        t['spark_python_task']['python_file'] = workspace_path

        return wf

    def _build_tasks_from_definition(self, wf: Dict[str, Any]) -> List[jobs.Task]:
        tasks: List[jobs.Task] = []
        # Determine default environment_key if environments are defined
        default_env_key: Optional[str] = None
        if isinstance(wf.get('environments'), list) and wf['environments']:
            first_env = wf['environments'][0]
            if isinstance(first_env, dict):
                default_env_key = first_env.get('environment_key')
        for t in wf.get('tasks', []) or []:
            if not isinstance(t, dict):
                continue
            kwargs: Dict[str, Any] = {}
            if 'task_key' in t:
                kwargs['task_key'] = t['task_key']
            # Only set cluster params if they exist in task definition
            # Omitting them enables Databricks serverless compute
            if 'existing_cluster_id' in t:
                kwargs['existing_cluster_id'] = t['existing_cluster_id']
            # Optional: map environment_key for serverless environments
            if 'environment_key' in t:
                kwargs['environment_key'] = t['environment_key']
            if 'notebook_task' in t and isinstance(t['notebook_task'], dict):
                kwargs['notebook_task'] = jobs.NotebookTask(**t['notebook_task'])
            if 'spark_python_task' in t and isinstance(t['spark_python_task'], dict):
                # Resolve ${ENV} placeholders in parameters
                spt = dict(t['spark_python_task'])
                params = spt.get('parameters')
                if isinstance(params, list):
                    resolved: List[Any] = []
                    for p in params:
                        if isinstance(p, str):
                            m = re.match(r'^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$', p)
                            if m:
                                var = m.group(1)
                                val = None
                                if self._settings and hasattr(self._settings, var):
                                    val = getattr(self._settings, var)
                                if val is None:
                                    val = os.environ.get(var)
                                p = str(val) if val is not None else p
                        resolved.append(p)
                    spt['parameters'] = resolved
                
                kwargs['spark_python_task'] = jobs.SparkPythonTask(**spt)
            if 'python_wheel_task' in t and isinstance(t['python_wheel_task'], dict):
                kwargs['python_wheel_task'] = jobs.PythonWheelTask(**t['python_wheel_task'])
            
            # Handle libraries if specified  
            if 'libraries' in t and isinstance(t['libraries'], list):
                lib_objs: List[Any] = []
                for lib in t['libraries']:
                    if not isinstance(lib, dict):
                        continue
                    # Support pypi, maven, jar, egg, whl formats
                    # Use compute.Library which is the proper SDK dataclass
                    if 'pypi' in lib and isinstance(lib['pypi'], dict):
                        pypi_spec = compute.PythonPyPiLibrary(**lib['pypi'])
                        lib_objs.append(compute.Library(pypi=pypi_spec))
                    elif 'maven' in lib and isinstance(lib['maven'], dict):
                        maven_spec = compute.MavenLibrary(**lib['maven'])
                        lib_objs.append(compute.Library(maven=maven_spec))
                    elif 'jar' in lib:
                        lib_objs.append(compute.Library(jar=lib['jar']))
                    elif 'egg' in lib:
                        lib_objs.append(compute.Library(egg=lib['egg']))
                    elif 'whl' in lib:
                        lib_objs.append(compute.Library(whl=lib['whl']))
                if lib_objs:
                    kwargs['libraries'] = lib_objs

            # If task is serverless (no cluster) and no explicit environment_key, default to first env
            if 'existing_cluster_id' not in kwargs and 'environment_key' not in kwargs and default_env_key:
                kwargs['environment_key'] = default_env_key

            task_obj = jobs.Task(**kwargs)
            tasks.append(task_obj)

        return tasks

    def _create_job_progress_notification(self, job_name: str, run_id: int) -> str:
        """Create a progress notification for job execution."""
        from src.models.notifications import Notification, NotificationType
        
        notification = Notification(
            id=f"job-progress-{run_id}-{int(time.time())}",
            type=NotificationType.JOB_PROGRESS,
            title=f"Job Running: {job_name}",
            message=f"Job '{job_name}' (Run ID: {run_id}) is currently running...",
            data={
                "job_name": job_name,
                "run_id": run_id,
                "progress": 0,
                "status": "RUNNING"
            },
            target_roles=["Admin"],  # Only notify admins
            created_at=utc_now()
        )
        
        # Create notification via notifications manager
        self._notifications_manager.create_notification(notification, db=self._db)
        return notification.id

    def _monitor_job_progress(self, run_id: int, job_name: str, notification_id: str):
        """Monitor job progress and update notification (a thread of its own: the
        manager session it uses is scoped to the monitoring run, #1152)."""
        from src.common.database import manager_session_scope

        with manager_session_scope():
            self._monitor_job_progress_run(run_id, job_name, notification_id)

    def _monitor_job_progress_run(self, run_id: int, job_name: str, notification_id: str):
        """The body of ``_monitor_job_progress``."""
        try:
            while True:
                try:
                    run = self._client.jobs.get_run(run_id=run_id)
                    state = run.state
                    
                    if not state:
                        time.sleep(5)
                        continue
                    
                    # Update notification based on job state
                    if state.life_cycle_state in [RunLifeCycleState.RUNNING, RunLifeCycleState.PENDING]:
                        # Job is still running, update progress
                        progress_data = {
                            "job_name": job_name,
                            "run_id": run_id,
                            "progress": 50 if state.life_cycle_state == RunLifeCycleState.RUNNING else 25,
                            "status": state.life_cycle_state.value
                        }
                        
                        self._update_job_notification(
                            notification_id,
                            f"Job Running: {job_name}",
                            f"Job '{job_name}' (Run ID: {run_id}) is {state.life_cycle_state.value.lower()}...",
                            progress_data
                        )
                        
                        time.sleep(10)  # Check every 10 seconds
                        
                    elif state.life_cycle_state in [RunLifeCycleState.TERMINATED, RunLifeCycleState.SKIPPED, RunLifeCycleState.INTERNAL_ERROR]:
                        # Job completed, update final notification
                        is_success = (
                            state.life_cycle_state == RunLifeCycleState.TERMINATED and 
                            state.result_state == RunResultState.SUCCESS
                        )
                        
                        final_data = {
                            "job_name": job_name,
                            "run_id": run_id,
                            "progress": 100,
                            "status": "SUCCESS" if is_success else "FAILED",
                            "result_state": state.result_state.value if state.result_state else None
                        }
                        
                        title = f"Job {'Completed' if is_success else 'Failed'}: {job_name}"
                        message = f"Job '{job_name}' (Run ID: {run_id}) has {'completed successfully' if is_success else 'failed'}."
                        
                        self._update_job_notification(notification_id, title, message, final_data)
                        
                        # Remove from running jobs tracking
                        self._running_jobs.pop(run_id, None)
                        break
                        
                except Exception as e:
                    logger.error(f"Error monitoring job {run_id}: {e}")
                    time.sleep(30)  # Wait longer on error
                    
        except Exception as e:
            logger.error(f"Failed to monitor job {run_id}: {e}")
            # Clean up on error
            self._running_jobs.pop(run_id, None)

    def _update_job_notification(self, notification_id: str, title: str, message: str, data: Dict[str, Any]):
        """Update an existing job progress notification."""
        try:
            from src.models.notifications import NotificationUpdate
            
            update = NotificationUpdate(
                title=title,
                message=message,
                data=data,
                updated_at=utc_now()
            )
            
            self._notifications_manager.update_notification(notification_id, update, db=self._db)
            
        except Exception as e:
            logger.error(f"Failed to update notification {notification_id}: {e}")

    def get_job_status(self, run_id: int) -> Optional[Dict[str, Any]]:
        """Get the current status of a running job."""
        try:
            run = self._client.jobs.get_run(run_id=run_id)
            if not run.state:
                return None

            return {
                "run_id": run_id,
                "job_id": run.job_id,
                "life_cycle_state": run.state.life_cycle_state.value,
                "result_state": run.state.result_state.value if run.state.result_state else None,
                "start_time": run.start_time,
                "end_time": run.end_time
            }
        except Exception as e:
            logger.error(f"Failed to get job status for run {run_id}: {e}")
            return None

    def cancel_run(self, run_id: int) -> None:
        """Cancel a running job.

        Args:
            run_id: ID of the job run to cancel

        Raises:
            Exception: If cancellation fails
        """
        try:
            self._client.jobs.cancel_run(run_id=run_id)
            logger.info(f"Cancelled run {run_id}")
        except Exception as e:
            logger.error(f"Error cancelling run {run_id}: {e}")
            raise

    # --- Workflow/job helpers for status and scheduling controls ---
    def get_active_run_id(self, job_id: int) -> Optional[int]:
        """Return the latest active (RUNNING or PENDING) run id for a job if any."""
        try:
            runs = self._client.jobs.list_runs(job_id=job_id, active_only=True)
            for run in runs:
                try:
                    if run.state and run.state.life_cycle_state in [
                        RunLifeCycleState.RUNNING,
                        RunLifeCycleState.PENDING,
                    ]:
                        return int(run.run_id)
                except Exception:
                    continue
            return None
        except Exception as e:
            logger.error(f"Failed to list active runs for job {job_id}: {e}")
            return None

    # Run states before the tasks start: such a run reads the app database after anything
    # committed now. A RUNNING run may have read it already, so it isn't in this list.
    _NOT_STARTED_RUN_STATES = (
        RunLifeCycleState.QUEUED,
        RunLifeCycleState.PENDING,
        RunLifeCycleState.BLOCKED,
        RunLifeCycleState.WAITING_FOR_RETRY,
    )

    def get_not_started_run_id(self, job_id: int) -> Optional[int]:
        """Return the id of a run of the job that hasn't started its tasks yet, if any.

        Asks the Jobs API: ``workflow_job_runs`` is only refreshed by the background
        poll, so it can miss a run just requested or show a started run as PENDING.
        """
        for run in self._client.jobs.list_runs(job_id=job_id, active_only=True):
            if run.state and run.state.life_cycle_state in self._NOT_STARTED_RUN_STATES:
                return int(run.run_id)
        return None

    def run_workflow_unless_pending(self, workflow_id: str) -> Optional[int]:
        """Run an installed workflow's job, unless one of its runs hasn't started yet.

        Returns the new run id, or None when the workflow isn't installed or a run
        that will see the current data is already waiting. Saved configuration and
        database parameters are injected as for a manual run.
        """
        installation = workflow_installation_repo.get_by_workflow_id(
            self._db, workflow_id=workflow_id
        )
        if installation is None or installation.status != 'installed':
            return None
        job_id = int(installation.job_id)
        if self.get_not_started_run_id(job_id) is not None:
            return None
        return self.run_job(job_id=job_id, job_name=workflow_id, workflow_id=workflow_id)

    def pause_job(self, job_id: int) -> None:
        """Pause a scheduled/continuous job by setting pause_status to PAUSED."""
        try:
            job = self._client.jobs.get(job_id=job_id)
            settings = job.settings
            if not settings:
                raise RuntimeError("Job has no settings; cannot pause")

            # Determine if schedule or continuous is configured
            if settings.schedule is not None:
                new_settings = jobs.JobSettings(schedule=jobs.CronSchedule(
                    quartz_cron_expression=settings.schedule.quartz_cron_expression,
                    timezone_id=settings.schedule.timezone_id or 'UTC',
                    pause_status=jobs.PauseStatus.PAUSED,
                ))
                self._client.jobs.update(job_id=job_id, new_settings=new_settings)
                return
            if getattr(settings, 'continuous', None) is not None:
                new_settings = jobs.JobSettings(continuous=jobs.Continuous(
                    pause_status=jobs.PauseStatus.PAUSED
                ))
                self._client.jobs.update(job_id=job_id, new_settings=new_settings)
                return
            raise RuntimeError("Job is not scheduled or continuous; pause unsupported")
        except Exception as e:
            logger.error(f"Failed to pause job {job_id}: {e}")
            raise

    def resume_job(self, job_id: int) -> None:
        """Resume a scheduled/continuous job by setting pause_status to UNPAUSED."""
        try:
            job = self._client.jobs.get(job_id=job_id)
            settings = job.settings
            if not settings:
                raise RuntimeError("Job has no settings; cannot resume")

            if settings.schedule is not None:
                new_settings = jobs.JobSettings(schedule=jobs.CronSchedule(
                    quartz_cron_expression=settings.schedule.quartz_cron_expression,
                    timezone_id=settings.schedule.timezone_id or 'UTC',
                    pause_status=jobs.PauseStatus.UNPAUSED,
                ))
                self._client.jobs.update(job_id=job_id, new_settings=new_settings)
                return
            if getattr(settings, 'continuous', None) is not None:
                new_settings = jobs.JobSettings(continuous=jobs.Continuous(
                    pause_status=jobs.PauseStatus.UNPAUSED
                ))
                self._client.jobs.update(job_id=job_id, new_settings=new_settings)
                return
            raise RuntimeError("Job is not scheduled or continuous; resume unsupported")
        except Exception as e:
            logger.error(f"Failed to resume job {job_id}: {e}")
            raise

    def get_workflow_statuses(self, workflow_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """Aggregate statuses for installed workflows.

        Returns dict keyed by workflow_id with fields:
          installed, job_id, is_running, current_run_id, last_result, last_ended_at,
          pause_status (PAUSED|UNPAUSED|NONE), supports_pause
        """
        result: Dict[str, Any] = {}
        try:
            installations = workflow_installation_repo.get_all_installed(self._db)
            for inst in installations:
                if workflow_ids and inst.workflow_id not in workflow_ids:
                    continue
                status: Dict[str, Any] = {
                    'workflow_id': inst.workflow_id,
                    'installed': True,
                    'job_id': int(inst.job_id),
                    'is_running': False,
                    'current_run_id': None,
                    'last_result': None,
                    'last_ended_at': None,
                    'pause_status': 'NONE',
                    'supports_pause': False,
                }

                # Active run
                active_run_id = self.get_active_run_id(inst.job_id)
                if active_run_id:
                    status['is_running'] = True
                    status['current_run_id'] = active_run_id

                # Last run from DB cache if available
                try:
                    last_runs = workflow_job_run_repo.get_recent_runs(self._db, workflow_id=inst.workflow_id, limit=1)
                    if last_runs:
                        last = last_runs[0]
                        status['last_result'] = (last.result_state or '').upper() or None
                        status['last_ended_at'] = last.end_time
                except Exception:
                    pass

                # Pause state / supports_pause
                try:
                    job = self._client.jobs.get(job_id=inst.job_id)
                    settings = job.settings
                    if settings:
                        if settings.schedule is not None:
                            status['supports_pause'] = True
                            status['pause_status'] = (settings.schedule.pause_status.value if settings.schedule.pause_status else 'UNPAUSED')
                        elif getattr(settings, 'continuous', None) is not None:
                            status['supports_pause'] = True
                            cont = settings.continuous
                            status['pause_status'] = (cont.pause_status.value if cont and cont.pause_status else 'UNPAUSED')
                except Exception as e:
                    logger.debug(f"Failed to fetch pause status for job {inst.job_id}: {e}")

                result[inst.workflow_id] = status

            return result
        except Exception as e:
            logger.error(f"Failed to build workflow statuses: {e}")
            return result

    def start_background_polling(self, interval_seconds: int = 300):
        """Start background polling of installed job states.

        Args:
            interval_seconds: Polling interval (default: 5 minutes)
        """
        if self._polling_thread and self._polling_thread.is_alive():
            logger.warning("Background polling already running")
            return

        self._stop_polling.clear()
        self._polling_thread = threading.Thread(
            target=self._poll_job_states,
            args=(interval_seconds,),
            daemon=True,
            name="JobsManagerPoller"
        )
        self._polling_thread.start()
        logger.info(f"Started background job polling (interval: {interval_seconds}s)")

    def stop_background_polling(self):
        """Stop background polling."""
        if not self._polling_thread or not self._polling_thread.is_alive():
            logger.warning("Background polling not running")
            return

        self._stop_polling.set()
        self._polling_thread.join(timeout=10)
        logger.info("Stopped background job polling")

    def _poll_job_states(self, interval_seconds: int):
        """Background task to poll all installed jobs."""
        from src.common.database import get_db

        logger.info("Job state polling thread started")

        # Adaptive backoff: when a cycle sees no active (non-terminal) runs, the
        # only thing changing is nothing, so progressively stretch the wait up to
        # a cap. A cycle that observes an active run (or a state change) snaps the
        # interval back to the configured base so live jobs are tracked promptly.
        # This lets an app with only idle/quiet workflows drift toward the cap,
        # reducing how often Lakebase is touched, without losing timely tracking
        # once something actually runs.
        base_interval = interval_seconds
        max_interval = max(base_interval * 4, base_interval)
        current_interval = base_interval

        while not self._stop_polling.is_set():
            # Skip the whole cycle — including opening a DB session — when we
            # have confirmed there are zero installed workflows. Touching the DB
            # every interval otherwise keeps Lakebase compute permanently warm on
            # deployments that don't use the jobs feature (the reported
            # "compute always active" symptom). install_workflow() resets this
            # flag to None so a freshly installed workflow is picked up next cycle.
            if self._has_installations is False:
                # No workflows installed at all: back off to the cap and skip the
                # DB entirely (see flag docs in __init__).
                current_interval = max_interval
                if not self._stop_polling.is_set():
                    self._stop_polling.wait(timeout=current_interval)
                continue

            # Tracks whether this cycle observed anything worth polling promptly
            # for: an active (non-terminal) run, or a persisted state change.
            saw_activity = False
            # (workflow_id, run_id, state) of runs that ended this cycle; handed
            # to run-terminated handlers once the cycle's updates are committed
            terminated_runs: List[tuple] = []

            # Create a new database session for this polling iteration
            db = next(get_db())
            try:
                # Get all installed workflows from database
                installations = workflow_installation_repo.get_all_installed(db)
                # Cache the presence signal so future cycles can skip the DB
                # entirely when there is nothing to poll.
                self._has_installations = len(installations) > 0
                logger.info(f"Polling {len(installations)} installed workflows...")

                for installation in installations:
                    if self._stop_polling.is_set():
                        break

                    try:
                        # If the Databricks job was deleted, remove the stale installation record
                        try:
                            self._client.jobs.get(job_id=installation.job_id)
                        except Exception as e:
                            try:
                                logger.warning(f"Job {installation.job_id} for workflow {installation.workflow_id} no longer exists. Cleaning up installation record.")
                                workflow_installation_repo.remove(db, id=installation.id)
                                db.commit()
                            except Exception as db_e:
                                logger.error(f"Failed to remove stale installation for workflow {installation.workflow_id}: {db_e}")
                                db.rollback()
                            # Skip further processing for this installation in this cycle
                            continue

                        # Time window for the runs query. The backfill_days cap
                        # bounds a cold start (or post-downtime catch-up) to the
                        # last N days. On steady-state cycles, though, only look
                        # back to just before the last successful poll — with a
                        # small overlap to avoid missing a run that started right
                        # at the boundary. This keeps each cycle fetching a
                        # handful of recent runs instead of re-scanning the whole
                        # N-day history (a 10-min job otherwise returns ~1000 runs
                        # every cycle), and combined with the change-gated upserts
                        # a quiet cycle results in zero Lakebase writes.
                        backfill_days = self._settings.JOB_POLLING_BACKFILL_DAYS if self._settings else 7
                        backfill_floor_ms = int((utc_now() - timedelta(days=backfill_days)).timestamp() * 1000)
                        start_time_from = backfill_floor_ms
                        if installation.last_polled_at:
                            # 2x the poll interval of overlap comfortably covers
                            # clock skew and runs straddling the boundary.
                            overlap = timedelta(seconds=max(interval_seconds * 2, 60))
                            incremental_ms = int((installation.last_polled_at - overlap).timestamp() * 1000)
                            # Never look back further than the backfill cap.
                            start_time_from = max(backfill_floor_ms, incremental_ms)

                        # This enables backfilling missed runs after app restart/downtime
                        runs = self._client.jobs.list_runs(
                            job_id=installation.job_id,
                            start_time_from=start_time_from
                        )
                        if not runs:
                            continue

                        # Process each run
                        for run in runs:
                            if not run or not run.state:
                                continue

                            # Build run data dict
                            run_data = {
                                'run_name': run.run_name,
                                'life_cycle_state': run.state.life_cycle_state.value if run.state.life_cycle_state else None,
                                'result_state': run.state.result_state.value if run.state.result_state else None,
                                'state_message': run.state.state_message if run.state else None,
                                'start_time': run.start_time,
                                'end_time': run.end_time
                            }

                            # A run that has not reached TERMINATED is still in
                            # flight — keep polling at the base cadence so we
                            # track it to completion.
                            if run.state.life_cycle_state != RunLifeCycleState.TERMINATED:
                                saw_activity = True

                            # Upsert job run record (creates or updates)
                            job_run = workflow_job_run_repo.upsert_run(
                                db,
                                run_id=run.run_id,
                                workflow_installation_id=installation.id,
                                run_data=run_data
                            )

                            if (run.state.life_cycle_state in _FINAL_LIFE_CYCLE_STATES and
                                    not job_run.notified_at):
                                terminated_runs.append((
                                    installation.workflow_id,
                                    run.run_id,
                                    # SKIPPED / INTERNAL_ERROR runs have no result state
                                    (run.state.result_state or run.state.life_cycle_state).value,
                                ))

                            # Create notification if job terminated unsuccessfully (failed, canceled, timed out, etc.)
                            if (run.state.life_cycle_state == RunLifeCycleState.TERMINATED and
                                run.state.result_state != RunResultState.SUCCESS):

                                # Check if we've already notified about this failure
                                if not job_run.notified_at:
                                    logger.info(f"Job {installation.workflow_id} (run {run.run_id}) failed, creating notification")
                                    try:
                                        self._create_job_failure_notification(
                                            installation.name,
                                            installation.workflow_id,
                                            run.run_id,
                                            db
                                        )
                                        # Mark this run as notified only after notification succeeds
                                        workflow_job_run_repo.mark_as_notified(db, run_id=run.run_id)
                                    except Exception as e:
                                        logger.error(f"Failed to create notification for run {run.run_id}: {e}")
                                        # Don't mark as notified so we can retry on next poll
                                else:
                                    logger.debug(f"Already notified about failure of run {run.run_id}, skipping")

                            # Fire success trigger for successfully completed jobs
                            elif (run.state.life_cycle_state == RunLifeCycleState.TERMINATED and
                                  run.state.result_state == RunResultState.SUCCESS):

                                # Check if we've already notified about this success
                                if not job_run.notified_at:
                                    logger.info(f"Job {installation.workflow_id} (run {run.run_id}) succeeded, firing trigger")
                                    try:
                                        self._create_job_success_notification(
                                            installation.name,
                                            installation.workflow_id,
                                            run.run_id,
                                            db
                                        )
                                        # Mark this run as notified only after trigger fires
                                        workflow_job_run_repo.mark_as_notified(db, run_id=run.run_id)
                                    except Exception as e:
                                        logger.error(f"Failed to fire success trigger for run {run.run_id}: {e}")
                                else:
                                    logger.debug(f"Already notified about success of run {run.run_id}, skipping")

                            # SKIPPED / INTERNAL_ERROR: no notification of their own. Mark them
                            # once, as the TERMINATED branches do, so the run-terminated
                            # handlers get each such run once instead of on every poll.
                            elif (run.state.life_cycle_state in _FINAL_LIFE_CYCLE_STATES and
                                  not job_run.notified_at):
                                workflow_job_run_repo.mark_as_notified(db, run_id=run.run_id)

                        # Update last polled timestamp on installation (use latest run if available)
                        latest_run = next(iter(runs), None)
                        if latest_run and latest_run.state:
                            latest_run_data = {
                                'run_id': latest_run.run_id,
                                'life_cycle_state': latest_run.state.life_cycle_state.value if latest_run.state.life_cycle_state else None,
                                'result_state': latest_run.state.result_state.value if latest_run.state.result_state else None,
                                'start_time': latest_run.start_time,
                                'end_time': latest_run.end_time
                            }
                            workflow_installation_repo.update_last_polled(
                                db,
                                workflow_id=installation.workflow_id,
                                job_state=latest_run_data,
                                only_if_changed=True,
                            )

                    except Exception as e:
                        logger.error(f"Error polling job {installation.job_id} ({installation.workflow_id}): {e}")

                # Commit all updates
                try:
                    db.commit()
                except Exception as e:
                    logger.error(f"Error committing polling updates: {e}")
                    db.rollback()

            except Exception as e:
                logger.error(f"Error in polling loop: {e}")
            finally:
                # Always close the session
                db.close()

            # Feature handlers run after the cycle's own updates are committed,
            # on a separate session, so their commits or rollbacks can't touch them
            has_run_handlers = terminated_runs and self._run_terminated_handlers
            if has_run_handlers or (self._poll_cycle_handlers and self._has_installations):
                try:
                    handler_db = next(get_db())
                    try:
                        for workflow_id, run_id, state in terminated_runs:
                            self._notify_run_terminated(workflow_id, run_id, state, handler_db)
                        if self._has_installations:
                            self._run_poll_cycle_handlers(handler_db)
                    finally:
                        handler_db.close()
                except Exception as e:
                    # Never let a handler (or opening its session) end the polling thread
                    logger.error("Error running job handlers: %s", e, exc_info=True)

            # Adaptive interval: reset to base when there's live activity to
            # track, otherwise ease off toward the cap so a quiet system stops
            # waking every base_interval.
            if saw_activity:
                current_interval = base_interval
            else:
                current_interval = min(max_interval, current_interval * 2)

            # Wait for next interval or stop signal (unless stopping)
            if not self._stop_polling.is_set():
                self._stop_polling.wait(timeout=current_interval)

        logger.info("Job state polling thread stopped")

    def _create_job_failure_notification(self, job_name: str, workflow_id: str, run_id: int, db: Session):
        """Create a notification for job failure using workflow triggers."""
        try:
            from src.common.workflow_triggers import get_trigger_registry
            
            trigger_registry = get_trigger_registry(db)
            entity_data = {
                "workflow_id": workflow_id,
                "job_name": job_name,
                "run_id": run_id,
                "error_type": "job_failure",
            }
            
            executions = trigger_registry.on_job_failure(
                entity_id=str(run_id),
                entity_name=job_name,
                entity_data=entity_data,
                blocking=False,  # Don't block on notifications
            )
            
            if executions:
                logger.info(f"Triggered {len(executions)} workflow(s) for job failure (run {run_id})")
                return
        except Exception as workflow_err:
            logger.error(f"Failed to trigger workflow for job failure: {workflow_err}", exc_info=True)

        # Fallback to direct notification if no workflow configured
        if not self._notifications_manager:
            return

        try:
            from src.models.notifications import Notification, NotificationType

            notification = Notification(
                id=f"job-failure-{workflow_id}-{run_id}-{int(time.time())}",
                type=NotificationType.ERROR,
                title=f"Background Job Failed: {job_name}",
                message=f"Workflow '{job_name}' (ID: {workflow_id}) failed during scheduled execution. Run ID: {run_id}",
                data={
                    "workflow_id": workflow_id,
                    "job_name": job_name,
                    "run_id": run_id,
                    "error_type": "job_failure"
                },
                target_roles=["Admin"],
                created_at=utc_now()
            )

            self._notifications_manager.create_notification(notification, db=db)
            logger.info(f"No workflow configured; sent direct failure notification for run {run_id}")

        except Exception as e:
            logger.error(f"Failed to create failure notification for workflow '{workflow_id}': {e}")

    def _create_job_success_notification(self, job_name: str, workflow_id: str, run_id: int, db: Session):
        """Create a notification for job success using workflow triggers."""
        try:
            from src.common.workflow_triggers import get_trigger_registry
            
            trigger_registry = get_trigger_registry(db)
            entity_data = {
                "workflow_id": workflow_id,
                "job_name": job_name,
                "run_id": run_id,
            }
            
            executions = trigger_registry.on_job_success(
                entity_id=str(run_id),
                entity_name=job_name,
                entity_data=entity_data,
                blocking=False,  # Don't block on notifications
            )
            
            if executions:
                logger.info(f"Triggered {len(executions)} workflow(s) for job success (run {run_id})")
        except Exception as e:
            logger.error(f"Failed to trigger workflow for job success: {e}", exc_info=True)
