"""Shared factory for creating OpenAI clients pointed at the workspace's models.

Every LLM consumer in the codebase (LLMService, LLMSearchManager,
OntologyGeneratorManager, the compliance LLM_CHECK) should use
``create_openai_client`` instead of duplicating the authentication + base-URL
logic.

``LLM_ENDPOINT`` names the model the calls go to, in one of two forms:

* a Unity Gateway model service, by its three-part Unity Catalog name
  (``system.ai.claude-sonnet-4-5``, ``<catalog>.<schema>.<service>``): the
  calls go to ``<DATABRICKS_HOST>/ai-gateway/mlflow/v1``;
* a legacy Model Serving endpoint name (``databricks-claude-sonnet-4-5``):
  the calls go to ``<DATABRICKS_HOST>/serving-endpoints``. Legacy pay-per-token
  endpoints reach end of life, so this form is deprecated and logged as such.

``LLM_BASE_URL``, when set, overrides the derived route.
See https://docs.databricks.com/aws/en/ai-gateway/migrate-to-unity-gateway
"""

import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from openai import OpenAI

from src.common.config import Settings
from src.common.logging import get_logger

logger = get_logger(__name__)

# Workspace routes of the two kinds of target
UNITY_GATEWAY_PATH = "/ai-gateway/mlflow/v1"
SERVING_ENDPOINTS_PATH = "/serving-endpoints"

# What LLM_ENDPOINT (with LLM_BASE_URL) points at
TARGET_MODEL_SERVICE = "model_service"
TARGET_SERVING_ENDPOINT = "serving_endpoint"
TARGET_NONE = "none"

# <catalog>.<schema>.<service>; each part without dots or whitespace
_MODEL_SERVICE_NAME = re.compile(r"^[^.\s`]+\.[^.\s`]+\.[^.\s`]+$")
# Databricks-hosted pay-per-token endpoints are named databricks-<model>; the
# matching system model service is system.ai.<model>
_LEGACY_PPT_PREFIX = "databricks-"
SYSTEM_MODEL_SERVICE_SCHEMA = "system.ai"

_warned_legacy: set = set()


def llm_model_name(settings: Any) -> str | None:
    """``LLM_ENDPOINT``, trimmed (None when unset or not a string)."""
    value = getattr(settings, "LLM_ENDPOINT", None)
    if not isinstance(value, str):
        return None
    return value.strip() or None


def is_model_service_name(name: str | None) -> bool:
    """Whether ``name`` is a three-part Unity Gateway model-service name."""
    return isinstance(name, str) and bool(_MODEL_SERVICE_NAME.match(name.strip()))


def suggested_model_service(endpoint: str | None) -> str | None:
    """The ``system.ai`` model service that replaces a legacy ``databricks-*`` endpoint.

    Only Databricks-hosted pay-per-token endpoints have a known replacement
    (``databricks-gpt-oss-20b`` -> ``system.ai.gpt-oss-20b``); a custom endpoint
    name gives None. The suggestion is not applied by itself: the operator
    confirms that the model service exists and is granted, then saves it.
    """
    if not isinstance(endpoint, str):
        return None
    endpoint = endpoint.strip()
    if is_model_service_name(endpoint) or not endpoint.startswith(_LEGACY_PPT_PREFIX):
        return None
    model = endpoint[len(_LEGACY_PPT_PREFIX) :]
    return f"{SYSTEM_MODEL_SERVICE_SCHEMA}.{model}" if model else None


def _workspace_url(settings: Any) -> str | None:
    host = getattr(settings, "DATABRICKS_HOST", None)
    if not isinstance(host, str) or not host.strip():
        return None
    host = host.strip().rstrip("/")
    if not host.startswith("http://") and not host.startswith("https://"):
        host = f"https://{host}"
    return host


@dataclass(frozen=True)
class LlmTarget:
    """Where the LLM calls go: the ``model`` argument and the client base URL."""

    model: str | None
    kind: str
    base_url: str | None
    base_url_overridden: bool = False
    suggested_model_service: str | None = None

    @property
    def deprecated(self) -> bool:
        """A legacy serving endpoint (end of life for pay-per-token endpoints)."""
        return self.kind == TARGET_SERVING_ENDPOINT

    def as_public_dict(self) -> dict:
        """What the settings API shows (the route path, not the host or a token)."""
        path = urlparse(self.base_url).path if self.base_url else None
        return {
            "kind": self.kind,
            "model": self.model,
            "route": path or None,
            "base_url_overridden": self.base_url_overridden,
            "deprecated": self.deprecated,
            "suggested_model_service": self.suggested_model_service,
        }


def resolve_llm_target(settings: Any) -> LlmTarget:
    """The model and base URL the configured ``LLM_ENDPOINT`` resolves to."""
    model = llm_model_name(settings)
    if model is None:
        kind = TARGET_NONE
    elif is_model_service_name(model):
        kind = TARGET_MODEL_SERVICE
    else:
        kind = TARGET_SERVING_ENDPOINT

    explicit = getattr(settings, "LLM_BASE_URL", None)
    explicit = explicit.strip() if isinstance(explicit, str) else ""
    if explicit:
        base_url, overridden = explicit, True
    else:
        workspace = _workspace_url(settings)
        path = UNITY_GATEWAY_PATH if kind == TARGET_MODEL_SERVICE else SERVING_ENDPOINTS_PATH
        base_url, overridden = (f"{workspace}{path}" if workspace else None), False

    return LlmTarget(
        model=model,
        kind=kind,
        base_url=base_url,
        base_url_overridden=overridden,
        suggested_model_service=(
            suggested_model_service(model) if kind == TARGET_SERVING_ENDPOINT else None
        ),
    )


def log_legacy_target(target: LlmTarget) -> None:
    """Warn (once per endpoint name) that LLM calls still go to a legacy endpoint."""
    if not target.deprecated or target.model in _warned_legacy:
        return
    _warned_legacy.add(target.model)
    hint = (
        f" Set LLM_ENDPOINT to the model service {target.suggested_model_service!r}"
        if target.suggested_model_service
        else " Set LLM_ENDPOINT to a Unity Gateway model service (<catalog>.<schema>.<service>)"
    )
    logger.warning(
        "LLM_ENDPOINT %r is a legacy Model Serving endpoint; legacy pay-per-token "
        "endpoints reach end of life.%s, granted EXECUTE to the app's identity. "
        "See https://docs.databricks.com/aws/en/ai-gateway/migrate-to-unity-gateway",
        target.model,
        hint,
    )


def _check_route_matches(target: LlmTarget) -> None:
    """Warn when an explicit LLM_BASE_URL can't serve the configured model's kind."""
    if not target.base_url_overridden or not target.base_url:
        return
    path = urlparse(target.base_url).path.rstrip("/")
    if target.kind == TARGET_MODEL_SERVICE and path.endswith(SERVING_ENDPOINTS_PATH):
        logger.warning(
            "LLM_ENDPOINT %r is a model service but LLM_BASE_URL points at %s; "
            "model services are called through %s. Unset LLM_BASE_URL to derive it.",
            target.model,
            SERVING_ENDPOINTS_PATH,
            UNITY_GATEWAY_PATH,
        )
    elif target.kind == TARGET_SERVING_ENDPOINT and "/ai-gateway/" in f"{path}/":
        logger.warning(
            "LLM_ENDPOINT %r is a serving endpoint name but LLM_BASE_URL points at the "
            "Unity Gateway; set LLM_ENDPOINT to the model service's three-part name.",
            target.model,
        )


def create_openai_client(
    settings: Settings,
    *,
    user_token: str | None = None,
    base_url: str | None = None,
):
    """Create an OpenAI client authenticated against the configured LLM target.

    The base URL comes from ``resolve_llm_target``: the Unity Gateway route for
    a model service, the legacy serving-endpoints route for an endpoint name,
    or ``LLM_BASE_URL`` when it is set. Callers pass ``LLM_ENDPOINT`` as
    ``model`` in both cases.

    Token resolution order:
      1. ``user_token`` (OBO / per-request token in Databricks Apps)
      2. ``settings.DATABRICKS_TOKEN`` or ``DATABRICKS_TOKEN`` env var (local dev PAT)
      3. Databricks SDK default config (``~/.databrickscfg`` / service-principal)

    Args:
        settings: Application settings carrying host/token/LLM config.
        user_token: Per-user OBO token from the ``x-forwarded-access-token``
            request header.  When supplied this takes priority over all
            other token sources.
        base_url: Route chosen by the caller (embeddings use the workspace
            serving endpoints). When given, ``LLM_ENDPOINT``/``LLM_BASE_URL``
            are not consulted.

    Returns:
        A configured ``openai.OpenAI`` client instance.

    Raises:
        RuntimeError: If no token can be resolved or no base URL is available.
    """

    token = user_token

    if not token:
        token = settings.DATABRICKS_TOKEN or os.environ.get("DATABRICKS_TOKEN")
        if token:
            logger.info("Using token from settings/environment (PAT)")

    if not token:
        try:
            from databricks.sdk.core import Config

            config_kwargs = {}
            if settings.DATABRICKS_CONFIG_PROFILE:
                # pydantic doesn't push .env values to os.environ; pass profile explicitly
                config_kwargs["profile"] = settings.DATABRICKS_CONFIG_PROFILE
            config = Config(**config_kwargs)
            headers = config.authenticate()
            if headers and "Authorization" in headers:
                auth_header = headers["Authorization"]
                if auth_header.startswith("Bearer "):
                    token = auth_header[7:]
                    logger.info(
                        "Using token from Databricks SDK (%s)",
                        f"profile={settings.DATABRICKS_CONFIG_PROFILE}"
                        if settings.DATABRICKS_CONFIG_PROFILE
                        else "default config",
                    )
        except Exception as sdk_err:
            logger.debug("Could not get token from SDK config: %s", sdk_err)

    if not token:
        raise RuntimeError(
            "No authentication token available. "
            "Pass a user_token, set DATABRICKS_TOKEN, or configure the Databricks SDK."
        )

    if base_url is None:
        target = resolve_llm_target(settings)
        base_url = target.base_url
        if not base_url:
            raise RuntimeError(
                "LLM_BASE_URL not configured and cannot be derived from DATABRICKS_HOST."
            )
        log_legacy_target(target)
        _check_route_matches(target)
        target_kind = target.kind
    else:
        # The caller chose the route (e.g. embeddings always use the workspace
        # serving endpoints), so the LLM_ENDPOINT/LLM_BASE_URL checks don't apply.
        if not base_url:
            raise RuntimeError("An explicit base_url must not be empty.")
        target_kind = "explicit"

    token_source = "user_token" if user_token else "settings/env"
    logger.info(
        "Creating OpenAI client — base_url=%s, target=%s, auth=%s",
        base_url,
        target_kind,
        token_source,
    )

    return OpenAI(api_key=token, base_url=base_url)
