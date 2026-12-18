"""Regression tests for the test-identity guard (allow-list: DEV and LOCAL*)."""
import os
import re
os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
from pydantic import ValidationError

from src.common.config import Settings


def _settings(**overrides):
    return Settings(_env_file=None, APP_AUDIT_LOG_DIR="/tmp", **overrides)


IDENTITY = [
    {"TEST_USER_TOKEN": "secret"},
    {"MOCK_USER_DETAILS": True},
]


@pytest.mark.parametrize("overrides", IDENTITY)
@pytest.mark.parametrize("env, shown", [
    ("PROD", "PROD"),
    ("PRODUCTION", "PRODUCTION"),
    ("production", "PRODUCTION"),
    (" prod ", "PROD"),
    ("STAGING", "STAGING"),
    ("QA", "QA"),
    ("DEVELOPMENT", "DEVELOPMENT"),
    ("TEST", "TEST"),
    ("NOT-LOCAL", "NOT-LOCAL"),
    ("", "(empty)"),
])
def test_test_identity_rejected_outside_dev_and_local(env, shown, overrides):
    with pytest.raises(ValidationError, match=f"must not be set when ENV={re.escape(shown)} "):
        _settings(ENV=env, **overrides)


def test_the_rejection_names_both_variables_and_the_allowed_values():
    with pytest.raises(ValidationError) as exc:
        _settings(ENV="STAGING", TEST_USER_TOKEN="secret")

    message = str(exc.value)
    assert "TEST_USER_TOKEN and MOCK_USER_DETAILS are allowed only when ENV=DEV" in message
    assert "starts with LOCAL" in message


def test_the_rejection_names_every_setting_that_is_on():
    with pytest.raises(ValidationError, match="TEST_USER_TOKEN, MOCK_USER_DETAILS must not"):
        _settings(ENV="PRODUCTION", TEST_USER_TOKEN="secret", MOCK_USER_DETAILS=True)


@pytest.mark.parametrize(
    "env", ["DEV", "dev", " Dev ", "LOCAL", "local", "LOCAL-TEST", "LOCALHOST"],
)
def test_test_identity_allowed_in_dev_and_local(env):
    settings = _settings(ENV=env, TEST_USER_TOKEN="secret", MOCK_USER_DETAILS=True)

    assert settings.TEST_USER_TOKEN == "secret"
    assert settings.MOCK_USER_DETAILS is True


@pytest.mark.parametrize("env", ["PROD", "PRODUCTION", "STAGING", "DEV", "LOCAL"])
def test_no_test_identity_is_allowed_in_every_environment(env):
    assert _settings(ENV=env).ENV == env


def test_unset_env_defaults_to_prod_and_refuses_test_identity(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)

    assert _settings().ENV == "PROD"
    with pytest.raises(ValidationError, match="must not be set when ENV=PROD "):
        _settings(TEST_USER_TOKEN="secret")


def test_the_guard_runs_for_settings_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("ENV", "STAGING")
    monkeypatch.setenv("TEST_USER_TOKEN", "x")
    monkeypatch.setenv("APP_AUDIT_LOG_DIR", "/tmp")

    with pytest.raises(
        ValidationError, match="TEST_USER_TOKEN must not be set when ENV=STAGING",
    ):
        Settings(_env_file=None)


# --- ENV=LOCAL on a deployed Databricks App (#1717) ---


@pytest.mark.parametrize("env", ["LOCAL", "local", " Local ", "LOCAL-TEST", "LOCALHOST"])
def test_local_env_refused_on_a_deployed_app(monkeypatch, env):
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")

    with pytest.raises(
        ValidationError,
        match=r"must not be used on a deployed Databricks App \(DATABRICKS_APP_PORT is set\)",
    ):
        _settings(ENV=env)


def test_local_env_refusal_names_the_env_and_the_mock_admin(monkeypatch):
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")

    with pytest.raises(ValidationError) as exc:
        _settings(ENV="local-dev")

    message = str(exc.value)
    assert "ENV=LOCAL-DEV must not be used" in message
    assert "local mock admin" in message


def test_local_env_refusal_logs_a_critical_line(monkeypatch, caplog):
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")

    with caplog.at_level("CRITICAL"), pytest.raises(ValidationError):
        _settings(ENV="LOCAL")

    assert any(
        r.levelname == "CRITICAL" and "refusing to start" in r.getMessage()
        and "DATABRICKS_APP_PORT" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize("value", [None, "", "  "])
def test_local_env_allowed_off_the_apps_runtime(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("DATABRICKS_APP_PORT", raising=False)
    else:
        monkeypatch.setenv("DATABRICKS_APP_PORT", value)

    assert _settings(ENV="LOCAL").ENV == "LOCAL"


def test_app_name_alone_does_not_mark_a_deployed_app(monkeypatch):
    """A local .env may set DATABRICKS_APP_NAME (e.g. for Lakebase); that is still local."""
    monkeypatch.delenv("DATABRICKS_APP_PORT", raising=False)
    monkeypatch.setenv("DATABRICKS_APP_NAME", "ontos")

    assert _settings(ENV="LOCAL").ENV == "LOCAL"


def test_app_port_in_the_dotenv_file_does_not_mark_a_deployed_app(monkeypatch, tmp_path):
    """Only the process environment counts: the runtime sets it there, a .env is local config."""
    monkeypatch.delenv("DATABRICKS_APP_PORT", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("DATABRICKS_APP_PORT=8000\n")

    settings = Settings(_env_file=str(dotenv), APP_AUDIT_LOG_DIR="/tmp", ENV="LOCAL")

    assert settings.ENV == "LOCAL"


@pytest.mark.parametrize("env", ["PROD", "DEV", "STAGING"])
def test_non_local_env_starts_on_a_deployed_app(monkeypatch, env):
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")

    assert _settings(ENV=env).ENV == env


def test_dev_test_identity_still_allowed_on_a_deployed_app(monkeypatch):
    """ENV=DEV with TEST_USER_TOKEN stays allowed on a deployment (#1697 rule, unchanged)."""
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")

    assert _settings(ENV="DEV", TEST_USER_TOKEN="secret").TEST_USER_TOKEN == "secret"


def test_local_env_refused_for_settings_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("ENV", "LOCAL")
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")
    monkeypatch.setenv("APP_AUDIT_LOG_DIR", "/tmp")

    with pytest.raises(ValidationError, match="ENV=LOCAL must not be used"):
        Settings(_env_file=None)
