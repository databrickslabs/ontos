"""LLM calls to Unity Gateway model services, and the legacy endpoint path (#1714).

``LLM_ENDPOINT`` holding a three-part name (``system.ai.<model>``) sends the
calls to ``<host>/ai-gateway/mlflow/v1``; a legacy endpoint name still goes to
``<host>/serving-endpoints`` and is reported as deprecated, with the
``system.ai`` replacement for a ``databricks-*`` pay-per-token endpoint.
"""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import src.common.compliance_llm_check as llm
import src.common.llm_client as llm_client
from src.common.llm_client import (
    SERVING_ENDPOINTS_PATH,
    TARGET_MODEL_SERVICE,
    TARGET_NONE,
    TARGET_SERVING_ENDPOINT,
    UNITY_GATEWAY_PATH,
    create_openai_client,
    is_model_service_name,
    resolve_llm_target,
    suggested_model_service,
)

HOST = "https://adb-1.azuredatabricks.net"


def _settings(endpoint=None, base_url=None, host=HOST, token="dapi-test"):
    return SimpleNamespace(
        LLM_ENDPOINT=endpoint,
        LLM_BASE_URL=base_url,
        DATABRICKS_HOST=host,
        DATABRICKS_TOKEN=token,
        DATABRICKS_CONFIG_PROFILE=None,
    )


@pytest.fixture(autouse=True)
def _fresh_legacy_warnings():
    llm_client._warned_legacy.clear()
    yield
    llm_client._warned_legacy.clear()


# --- Model-service naming ------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("system.ai.claude-sonnet-4-5", True),
        ("main.genai.ask-ontos", True),
        ("  system.ai.gpt-oss-20b  ", True),
        ("databricks-claude-sonnet-4-5", False),
        ("my-endpoint", False),
        ("system.ai", False),
        ("a.b.c.d", False),
        ("a..c", False),
        ("system.ai.my model", False),
        ("`system`.`ai`.`x`", False),
        ("", False),
        (None, False),
        (42, False),
    ],
)
def test_model_service_names_have_three_parts(name, expected):
    assert is_model_service_name(name) is expected


@pytest.mark.parametrize(
    "endpoint, expected",
    [
        ("databricks-claude-sonnet-4-5", "system.ai.claude-sonnet-4-5"),
        ("databricks-gpt-oss-20b", "system.ai.gpt-oss-20b"),
        (" databricks-gpt-oss-20b ", "system.ai.gpt-oss-20b"),
        ("databricks-", None),
        ("my-custom-endpoint", None),
        ("system.ai.claude-sonnet-4-5", None),
        (None, None),
    ],
)
def test_only_databricks_hosted_endpoints_get_a_suggested_model_service(endpoint, expected):
    assert suggested_model_service(endpoint) == expected


# --- Base URL selection --------------------------------------------------------


def test_a_model_service_goes_to_the_unity_gateway_route():
    target = resolve_llm_target(_settings("system.ai.claude-sonnet-4-5"))

    assert target.kind == TARGET_MODEL_SERVICE
    assert target.model == "system.ai.claude-sonnet-4-5"
    assert target.base_url == f"{HOST}{UNITY_GATEWAY_PATH}"
    assert target.deprecated is False
    assert target.suggested_model_service is None


def test_a_legacy_endpoint_stays_on_serving_endpoints_and_is_deprecated():
    target = resolve_llm_target(_settings("databricks-claude-sonnet-4-5"))

    assert target.kind == TARGET_SERVING_ENDPOINT
    assert target.base_url == f"{HOST}{SERVING_ENDPOINTS_PATH}"
    assert target.deprecated is True
    assert target.suggested_model_service == "system.ai.claude-sonnet-4-5"


def test_a_bare_host_gets_https_and_no_trailing_slash():
    target = resolve_llm_target(_settings("system.ai.x", host="adb-1.azuredatabricks.net/"))

    assert target.base_url == f"{HOST}{UNITY_GATEWAY_PATH}"


def test_no_endpoint_is_reported_as_none():
    target = resolve_llm_target(_settings(None))

    assert target.kind == TARGET_NONE
    assert target.model is None
    assert target.deprecated is False


def test_an_explicit_base_url_wins_for_both_kinds():
    for endpoint in ("system.ai.x", "databricks-x"):
        target = resolve_llm_target(_settings(endpoint, base_url=" https://proxy.example/v1 "))
        assert target.base_url == "https://proxy.example/v1"
        assert target.base_url_overridden is True


def test_without_a_host_there_is_no_base_url():
    assert resolve_llm_target(_settings("system.ai.x", host=None)).base_url is None


def test_the_public_view_has_the_route_not_the_host():
    view = resolve_llm_target(_settings("system.ai.x")).as_public_dict()

    assert view == {
        "kind": TARGET_MODEL_SERVICE,
        "model": "system.ai.x",
        "route": UNITY_GATEWAY_PATH,
        "base_url_overridden": False,
        "deprecated": False,
        "suggested_model_service": None,
    }


# --- Client factory ------------------------------------------------------------


@patch("src.common.llm_client.OpenAI")
def test_the_client_targets_the_gateway_for_a_model_service(mock_openai):
    create_openai_client(_settings("system.ai.claude-sonnet-4-5"), user_token="obo")

    kwargs = mock_openai.call_args.kwargs
    assert kwargs["base_url"] == f"{HOST}{UNITY_GATEWAY_PATH}"
    assert kwargs["api_key"] == "obo"


@patch("src.common.llm_client.OpenAI")
def test_the_client_warns_once_for_a_legacy_endpoint(mock_openai, caplog):
    settings = _settings("databricks-claude-sonnet-4-5")
    with caplog.at_level(logging.WARNING):
        create_openai_client(settings)
        create_openai_client(settings)

    legacy = [r for r in caplog.records if "legacy Model Serving endpoint" in r.getMessage()]
    assert len(legacy) == 1
    assert "system.ai.claude-sonnet-4-5" in legacy[0].getMessage()
    assert mock_openai.call_args.kwargs["base_url"] == f"{HOST}{SERVING_ENDPOINTS_PATH}"


@patch("src.common.llm_client.OpenAI")
def test_a_model_service_with_a_serving_endpoints_base_url_is_flagged(mock_openai, caplog):
    settings = _settings("system.ai.x", base_url=f"{HOST}/serving-endpoints")
    with caplog.at_level(logging.WARNING):
        create_openai_client(settings)

    assert any(UNITY_GATEWAY_PATH in r.getMessage() for r in caplog.records)


@patch("src.common.llm_client.OpenAI")
def test_an_endpoint_name_with_a_gateway_base_url_is_flagged(mock_openai, caplog):
    settings = _settings("databricks-x", base_url=f"{HOST}{UNITY_GATEWAY_PATH}")
    with caplog.at_level(logging.WARNING):
        create_openai_client(settings)

    assert any("three-part name" in r.getMessage() for r in caplog.records)


# --- LLM_CHECK -----------------------------------------------------------------


def test_the_gateway_route_stays_in_the_workspace():
    settings = SimpleNamespace(LLM_BASE_URL=f"{HOST}{UNITY_GATEWAY_PATH}", DATABRICKS_HOST=HOST)
    assert llm.workspace_serving_only(settings) is True


def _ws_with_service(routing=None, update_time=None, calls=None):
    def get_model_service(name):
        if calls is not None:
            calls.append(name)
        config = SimpleNamespace(routing=routing) if routing is not None else None
        return SimpleNamespace(config=config, update_time=update_time)

    serving = MagicMock()
    serving.get.side_effect = AssertionError("a model service is not a serving endpoint")
    return SimpleNamespace(
        ai_gateway=SimpleNamespace(get_model_service=get_model_service),
        serving_endpoints=serving,
    )


def _routing(model):
    return SimpleNamespace(as_dict=lambda: {"destinations": [{"name": model}]})


def test_served_model_of_reads_the_model_service_routing():
    calls = []
    a = llm.served_model_of("main.genai.ask", _ws_with_service(_routing("m-1"), calls=calls))
    b = llm.served_model_of("main.genai.ask", _ws_with_service(_routing("m-2")))

    assert calls == ["model-services/main.genai.ask"]
    assert a.startswith("main.genai.ask@") and b.startswith("main.genai.ask@")
    # Repointing the service at another model gives another cache key
    assert a != b
    assert a == llm.served_model_of("main.genai.ask", _ws_with_service(_routing("m-1")))


def test_served_model_of_falls_back_to_the_update_time():
    key = llm.served_model_of("system.ai.x", _ws_with_service(update_time="2026-12-01T00:00:00Z"))

    assert key.startswith("system.ai.x@")


def test_an_unreadable_model_service_disables_the_cache():
    assert llm.served_model_of("system.ai.x", _ws_with_service()) == ""

    def failing(name):
        raise RuntimeError("PERMISSION_DENIED")

    broken = SimpleNamespace(ai_gateway=SimpleNamespace(get_model_service=failing))
    assert llm.served_model_of("system.ai.x", broken) == ""


# --- Settings: saved override and clearing it ----------------------------------


def _settings_manager(db_session, test_settings, endpoint):
    from src.controller.settings_manager import SettingsManager

    settings = test_settings.model_copy(update={"LLM_ENABLED": True, "LLM_ENDPOINT": endpoint})
    manager = SettingsManager(db=db_session, settings=settings, workspace_client=MagicMock())
    manager._refresh_llm_job_parameters = MagicMock(return_value=None)
    return manager, settings


def test_the_settings_show_the_resolved_target(db_session, test_settings):
    manager, settings = _settings_manager(db_session, test_settings, "system.ai.x")

    target = manager.get_settings()["llm_target"]

    assert target["kind"] == TARGET_MODEL_SERVICE
    assert target["route"] == UNITY_GATEWAY_PATH


def test_clearing_the_saved_endpoint_returns_to_the_app_model_service(db_session, test_settings):
    manager, settings = _settings_manager(db_session, test_settings, "system.ai.claude-sonnet-4-5")

    manager.update_settings({"llm_endpoint": "databricks-claude-sonnet-4-5"})
    assert settings.LLM_ENDPOINT == "databricks-claude-sonnet-4-5"
    assert manager.get_settings()["llm_target"]["deprecated"] is True

    manager.update_settings({"llm_endpoint": "  "})
    assert settings.LLM_ENDPOINT == "system.ai.claude-sonnet-4-5"


def test_a_saved_legacy_endpoint_over_a_model_service_is_logged_at_load(
    db_session,
    test_settings,
    caplog,
):
    from src.repositories.app_settings_repository import app_settings_repo

    app_settings_repo.set(db_session, "LLM_ENDPOINT", "databricks-claude-sonnet-4-5")
    db_session.commit()
    manager, settings = _settings_manager(db_session, test_settings, "system.ai.claude-sonnet-4-5")

    with caplog.at_level(logging.WARNING):
        manager._load_persisted_settings()

    assert settings.LLM_ENDPOINT == "databricks-claude-sonnet-4-5"
    assert any("overrides the app's model service" in r.getMessage() for r in caplog.records)


def test_a_saved_model_service_is_not_reported_at_load(db_session, test_settings, caplog):
    from src.repositories.app_settings_repository import app_settings_repo

    app_settings_repo.set(db_session, "LLM_ENDPOINT", "main.genai.ask-ontos")
    db_session.commit()
    manager, settings = _settings_manager(db_session, test_settings, "system.ai.x")

    with caplog.at_level(logging.WARNING):
        manager._load_persisted_settings()

    assert settings.LLM_ENDPOINT == "main.genai.ask-ontos"
    assert not any("legacy" in r.getMessage() for r in caplog.records)
