"""Admin-set ``schedule_cron`` for workflows (#1059).

The saved workflow configuration key ``schedule_cron`` (Settings -> Jobs)
overrides the workflow YAML's schedule on install and update, is applied to an
already-installed job when saved, and is never passed as a job parameter.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.service import jobs

from src.controller import jobs_manager as jm
from src.controller.jobs_manager import JobsManager, validate_quartz_cron

WORKFLOWS = Path(__file__).resolve().parents[2] / "workflows"
WF = "search_index_reindex"


class _SavedConfigs:
    """The workflow_configurations table, through the repository, on the test session."""

    def __init__(self, db):
        self.db = db

    def __setitem__(self, workflow_id, configuration):
        jm.workflow_configuration_repo.upsert(
            self.db, workflow_id=workflow_id, configuration=configuration)
        self.db.commit()

    def __getitem__(self, workflow_id):
        return jm.workflow_configuration_repo.get_configuration_dict(
            self.db, workflow_id=workflow_id)

    def __contains__(self, workflow_id):
        return jm.workflow_configuration_repo.get_by_workflow_id(
            self.db, workflow_id=workflow_id) is not None


@pytest.fixture()
def saved(db_session):
    return _SavedConfigs(db_session)


@pytest.fixture()
def installed(monkeypatch):
    inst = {}
    monkeypatch.setattr(jm.workflow_installation_repo, "get_by_workflow_id",
                        lambda db, workflow_id: inst.get(workflow_id))
    return inst


@pytest.fixture()
def mgr(db_session):
    client = MagicMock()
    client.jobs.create.return_value = SimpleNamespace(job_id=42)
    return JobsManager(
        db=db_session, ws_client=client, workflows_root=WORKFLOWS,
        settings=SimpleNamespace(DATABRICKS_CLIENT_ID="sp-app-id", WORKSPACE_DEPLOYMENT_PATH=None,
                                 WORKSPACE_APP_PATH=None),
    )


def _save(mgr, configuration):
    """Save as a client that has just read the configuration (its current version)."""
    return mgr.update_workflow_configuration(
        WF, configuration, expected_version=mgr.get_workflow_configuration_version(WF))


def _wf_def(mgr):
    return mgr._get_workflow_definition(WF, job_cluster_id=None)


@pytest.mark.parametrize("expr", [
    "0 30 2 * * ?", "0 0 */6 * * ? *", "  0 15 3 ? * MON  ",
    "0 0 * * * ?",         # hourly: the minimum interval
    "0 30 * * * ?",        # hourly at :30
    "0 0 9-17 ? * MON-FRI",
    "0 0 0/2 * * ?",       # every 2 hours
])
def test_valid_quartz_expressions(expr):
    assert validate_quartz_cron(expr) == " ".join(expr.split())


@pytest.mark.parametrize("expr", ["", "30 2 * * *", "daily", "0 30 2 * * ? * extra"])
def test_invalid_expressions_are_rejected(expr):
    with pytest.raises(ValueError, match="Quartz"):
        validate_quartz_cron(expr)


@pytest.mark.parametrize("expr", [
    "0 0 25 * * ?",        # hour out of range
    "0 0 12 * * *",        # neither day-of-month nor day-of-week is '?'
    "0 0 12 ? * ?",        # both are '?'
    "0 0 12 ? 13 ?",       # month out of range (6-field with a bad token)
    "abc 0 12 * * ?",      # not a number
    "0 0 12 L * ?",        # L/W/# not accepted
])
def test_unschedulable_fields_are_rejected_without_echoing_them(expr):
    with pytest.raises(jm.ScheduleCronError) as exc:
        validate_quartz_cron(expr)
    assert exc.value.code == "jobs_schedule_cron_invalid"
    assert "invalid" in str(exc.value) or "must set" in str(exc.value)
    assert expr not in str(exc.value)


@pytest.mark.parametrize("expr", [
    "* * * * * ?",         # every second (six fields, the every-second example)
    "0 * * * * ?",         # every minute
    "0 */30 * * * ?",      # every 30 minutes
    "0 0,30 * * * ?",      # twice an hour
    "0 5-10 * * * ?",      # several minutes per hour
    "0/30 0 * * * ?",      # seconds not fixed: fires every 30 seconds
])
def test_more_often_than_hourly_is_rejected_with_its_own_code(expr):
    with pytest.raises(jm.ScheduleCronError) as exc:
        validate_quartz_cron(expr)
    assert exc.value.code == "jobs_schedule_cron_too_frequent"
    assert "hourly" in str(exc.value)
    assert expr not in str(exc.value)


def test_invalid_schedule_error_has_a_code_and_does_not_echo_the_input():
    with pytest.raises(jm.ScheduleCronError) as exc:
        validate_quartz_cron("secret-token junk")
    assert exc.value.code == "jobs_schedule_cron_invalid"
    assert "secret-token" not in str(exc.value)


def test_non_string_schedule_is_rejected_before_anything_is_saved(mgr, saved):
    with pytest.raises(jm.ScheduleCronError):
        _save(mgr, {"schedule_cron": 5})
    assert WF not in saved


def test_route_maps_an_invalid_schedule_to_a_coded_400():
    import asyncio

    from fastapi import HTTPException

    from src.models.workflow_configurations import WorkflowConfigurationSave
    from src.routes import jobs_routes

    manager = MagicMock()
    manager.update_workflow_configuration.side_effect = jm.ScheduleCronError(
        "schedule_cron must be a Quartz cron expression with 6 or 7 fields")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(jobs_routes.update_workflow_configuration(
            workflow_id=WF,
            config_update=WorkflowConfigurationSave(
                version=0, configuration={"schedule_cron": "secret-token"}),
            request=MagicMock(), db=MagicMock(), audit_manager=MagicMock(),
            current_user=MagicMock(),
            jobs_manager=manager, _=True,
        ))
    assert exc.value.status_code == 400
    assert exc.value.detail["code"] == "jobs_schedule_cron_invalid"
    assert "secret-token" not in str(exc.value.detail)


def test_route_maps_a_too_frequent_schedule_to_a_400_with_its_code():
    import asyncio

    from fastapi import HTTPException

    from src.models.workflow_configurations import WorkflowConfigurationSave
    from src.routes import jobs_routes

    manager = MagicMock()
    manager.update_workflow_configuration.side_effect = jm.ScheduleCronError(
        "schedule_cron fires more often than hourly; the minimum interval is 1 hour",
        code="jobs_schedule_cron_too_frequent")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(jobs_routes.update_workflow_configuration(
            workflow_id=WF,
            config_update=WorkflowConfigurationSave(
                version=0, configuration={"schedule_cron": "0 * * * * ?"}),
            request=MagicMock(), db=MagicMock(), audit_manager=MagicMock(),
            current_user=MagicMock(), jobs_manager=manager, _=True,
        ))
    assert exc.value.status_code == 400
    assert exc.value.detail == {
        "code": "jobs_schedule_cron_too_frequent",
        "message": "schedule_cron fires more often than hourly; the minimum interval is 1 hour",
        "params": {},
    }


def test_yaml_schedule_is_the_default(mgr, saved):
    sched = mgr._resolve_schedule(WF, _wf_def(mgr))
    assert sched.quartz_cron_expression == "0 30 2 * * ?"
    assert sched.pause_status == jobs.PauseStatus.UNPAUSED  # keeps BM25 statistics current


def test_saved_schedule_cron_overrides_yaml_and_unpauses(mgr, saved):
    saved[WF] = {"schedule_cron": "0 0 */6 * * ?", "schedule_timezone": "Europe/Berlin"}
    sched = mgr._resolve_schedule(WF, _wf_def(mgr))
    assert sched.quartz_cron_expression == "0 0 */6 * * ?"
    assert sched.timezone_id == "Europe/Berlin"
    assert sched.pause_status == jobs.PauseStatus.UNPAUSED


def test_empty_schedule_cron_falls_back_to_yaml(mgr, saved):
    saved[WF] = {"schedule_cron": "  "}
    assert mgr._resolve_schedule(WF, _wf_def(mgr)).quartz_cron_expression == "0 30 2 * * ?"


def test_install_uses_the_saved_schedule(mgr, saved):
    saved[WF] = {"schedule_cron": "0 0 4 * * ?"}
    assert mgr.install_workflow(WF) == 42
    kwargs = mgr._client.jobs.create.call_args.kwargs
    assert kwargs["schedule"].quartz_cron_expression == "0 0 4 * * ?"


def test_update_workflow_uses_the_saved_schedule(mgr, saved):
    saved[WF] = {"schedule_cron": "0 0 5 * * ?"}
    mgr.update_workflow(WF, 7)
    new_settings = mgr._client.jobs.update.call_args.kwargs["new_settings"]
    assert new_settings.schedule.quartz_cron_expression == "0 0 5 * * ?"


def test_saving_schedule_cron_applies_it_to_the_installed_job(mgr, saved, installed):
    installed[WF] = SimpleNamespace(job_id="99")
    _save(mgr, {"schedule_cron": "0  0 1 * * ?", "reindex_all": True})
    call = mgr._client.jobs.update.call_args.kwargs
    assert call["job_id"] == 99
    assert call["new_settings"].schedule.quartz_cron_expression == "0 0 1 * * ?"  # normalised
    assert saved[WF]["schedule_cron"] == "0 0 1 * * ?"


def test_clearing_schedule_cron_restores_the_yaml_schedule(mgr, saved, installed):
    installed[WF] = SimpleNamespace(job_id="99")
    saved[WF] = {"schedule_cron": "0 0 1 * * ?"}
    _save(mgr, {"schedule_cron": ""})
    assert (
        mgr._client.jobs.update.call_args.kwargs["new_settings"].schedule.quartz_cron_expression
        == "0 30 2 * * ?"
    )


def test_no_schedule_at_all_removes_it_from_the_job(mgr, saved, installed, monkeypatch):
    installed[WF] = SimpleNamespace(job_id="99")
    real = mgr._get_workflow_definition
    monkeypatch.setattr(mgr, "_get_workflow_definition",
                        lambda wid, job_cluster_id=None: {
                            k: v for k, v in real(wid, job_cluster_id=None).items()
                            if k != "schedule"})
    saved[WF] = {"schedule_cron": "0 0 1 * * ?"}
    _save(mgr, {"schedule_cron": ""})
    assert mgr._client.jobs.update.call_args.kwargs["fields_to_remove"] == ["schedule"]


def test_not_installed_saves_without_touching_jobs(mgr, saved, installed):
    _save(mgr, {"schedule_cron": "0 0 1 * * ?"})
    mgr._client.jobs.update.assert_not_called()


def test_invalid_schedule_cron_is_rejected_before_saving(mgr, saved, installed):
    with pytest.raises(ValueError):
        _save(mgr, {"schedule_cron": "every night"})
    assert WF not in saved


def test_other_config_changes_update_parameters_but_not_the_schedule(mgr, saved, installed):
    installed[WF] = SimpleNamespace(job_id="99")
    saved[WF] = {"schedule_cron": "0 0 1 * * ?"}
    _save(mgr, {"schedule_cron": "0 0 1 * * ?", "reindex_all": True})
    new_settings = mgr._client.jobs.update.call_args.kwargs["new_settings"]
    assert new_settings.schedule is None                     # unchanged: not re-pushed
    assert {p.name: p.default for p in new_settings.parameters}["reindex_all"] == "True"


def test_an_unchanged_save_keeps_the_schedule(mgr, saved, installed):
    """A save that only reformats the schedule pushes nothing: the schedule and the
    job parameters are unchanged (#1095 review)."""
    installed[WF] = SimpleNamespace(job_id="99")
    saved[WF] = {"schedule_cron": "0 0 1 * * ?", "reindex_all": True}
    _save(mgr, {"schedule_cron": "0  0 1 * * ?", "reindex_all": True})
    mgr._client.jobs.update.assert_not_called()


def test_a_parameter_change_leaves_the_unchanged_schedule_alone(mgr, saved, installed):
    installed[WF] = SimpleNamespace(job_id="99")
    saved[WF] = {"schedule_cron": "0 0 1 * * ?", "reindex_all": True}
    _save(mgr, {"schedule_cron": "0  0 1 * * ?", "reindex_all": False})
    assert mgr._client.jobs.update.call_count == 1
    call = mgr._client.jobs.update.call_args
    assert call.kwargs["new_settings"].schedule is None
    assert "schedule" not in call.kwargs.get("fields_to_remove", [])
    assert {p.name: p.default for p in call.kwargs["new_settings"].parameters}["reindex_all"] == "False"


def test_a_failed_push_rolls_the_saved_configuration_back(mgr, saved, installed):
    installed[WF] = SimpleNamespace(job_id="99")
    saved[WF] = {"schedule_cron": "0 0 1 * * ?"}
    version = mgr.get_workflow_configuration_version(WF)
    mgr._client.jobs.update.side_effect = RuntimeError("jobs API down")
    with pytest.raises(jm.WorkflowConfigPushError) as exc:
        _save(mgr, {"schedule_cron": "0 0 2 * * ?"})
    assert exc.value.code == "jobs_config_push_failed"
    assert saved[WF] == {"schedule_cron": "0 0 1 * * ?"}
    assert mgr.get_workflow_configuration_version(WF) == version


def test_scheduled_runs_get_the_app_database_as_parameter_defaults(mgr, saved, monkeypatch):
    """Scheduled runs only see the job's parameter defaults, not the merged
    parameters a manual run passes, so install bakes those in."""
    monkeypatch.setattr(
        mgr, "get_merged_job_parameters",
        lambda wid, ad_hoc_params=None, saved_config=None: {
        "postgres_host": "ep-x.database.cloud", "postgres_schema": "app_schema",
        "reindex_all": "false",
    })
    mgr.install_workflow(WF)
    params = {p.name: p.default for p in mgr._client.jobs.create.call_args.kwargs["parameters"]}
    assert (params["postgres_host"] == "ep-x.database.cloud"
            and params["postgres_schema"] == "app_schema")
    assert params["postgres_port"] == "5432"                # YAML default where nothing is resolved


def test_schedule_keys_are_not_job_parameters(mgr, saved):
    saved[WF] = {"schedule_cron": "0 0 1 * * ?", "schedule_timezone": "UTC", "reindex_all": True}
    params = mgr.get_merged_job_parameters(WF)
    assert "schedule_cron" not in params and "schedule_timezone" not in params
    assert params["reindex_all"] == "True"


def test_reindex_workflow_is_listed_with_its_parameters(mgr):
    assert WF in {w["id"] for w in mgr.list_available_workflows()}
    names = {d.name for d in mgr.get_workflow_parameter_definitions(WF)}
    assert names == {"schedule_cron", "reindex_all"}
