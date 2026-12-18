"""Fresh workspace/account mapping and authenticated publisher identity.

The administrator pins the host and expected identities. Configuration values
are expectations, never proof: each call obtains fresh TLS host metadata and
an authenticated Me response with its workspace header. No token inspection,
directory lookup, account-admin API, redirects or credential forwarding enters
the unauthenticated discovery request.
"""

import json
import re
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter


class PublisherAuthorityError(ValueError):
    code = "publisher_service_identity_unavailable"


def canonical_workspace_host(value):
    if not isinstance(value, str):
        raise PublisherAuthorityError("A pinned workspace HTTPS host is required")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
        or parsed.port not in (None, 443)
        or not re.fullmatch(
            r"[a-z0-9][a-z0-9.-]*\.(?:cloud\.databricks\.com|azuredatabricks\.net|gcp\.databricks\.com)",
            parsed.hostname or "",
        )
    ):
        raise PublisherAuthorityError("The pinned workspace host is invalid")
    return "https://" + parsed.hostname


def _host_metadata(host):
    with requests.Session() as session:
        session.trust_env = False  # No ambient netrc credentials on public discovery.
        session.mount("https://", HTTPAdapter(max_retries=0))
        with session.get(
            host + "/.well-known/databricks-config",
            headers={"Accept": "application/json"},
            timeout=(5, 15),
            allow_redirects=False,
            verify=True,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise PublisherAuthorityError("Workspace account mapping is unavailable")
            content = bytearray()
            for chunk in response.iter_content(chunk_size=4096):
                content.extend(chunk)
                if len(content) > 16384:
                    raise PublisherAuthorityError("Workspace account mapping is invalid")
            return json.loads(content)


def attest_service_writer(client, policy):
    """Return fresh evidence, never a cached permission or identity assertion."""
    try:
        host = canonical_workspace_host(policy.workspace_host)
        if canonical_workspace_host(client.config.host) != host:
            raise PublisherAuthorityError("The publisher client uses another workspace")
        metadata = _host_metadata(host)
        if (
            not isinstance(metadata, dict)
            or metadata.get("account_id") != policy.account_id
            or isinstance(metadata.get("workspace_id"), bool)
            or str(metadata.get("workspace_id")) != str(policy.workspace_id)
        ):
            raise PublisherAuthorityError("Workspace/account identity does not match policy")
        me = client.api_client.do(
            "GET",
            "/api/2.0/preview/scim/v2/Me",
            response_headers=["X-Databricks-Org-Id"],
        )
        if (
            not isinstance(me, dict)
            or me.get("id") != policy.writer_principal_id
            or me.get("active") is False
            or str(me.get("X-Databricks-Org-Id")) != str(policy.workspace_id)
            or (
                me.get("applicationId") is not None
                and me["applicationId"] != policy.writer_client_id
            )
        ):
            raise PublisherAuthorityError("Authenticated publisher identity does not match policy")
        return {
            "principal_id": me["id"],
            "configured_client_id": policy.writer_client_id,
            "workspace_id": str(metadata["workspace_id"]),
            "account_id": metadata["account_id"],
            "workspace_host": host,
        }
    except PublisherAuthorityError:
        raise
    except Exception as exc:
        raise PublisherAuthorityError("Publisher identity verification is unavailable") from exc
