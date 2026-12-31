"""Unit tests for the Unity Catalog domains SDK adapter."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.errors import (
    AlreadyExists,
    InvalidParameterValue,
    NotFound,
    PermissionDenied,
    ResourceExhausted,
)

from src.common.uc_domains_client import (
    DomainPermissionError,
    UcDomainError,
    UcDomainsClient,
    child_tag_key,
    encode_tag_key_for_path,
    tag_key_leaf,
)


def _client():
    workspace = MagicMock()
    return workspace, UcDomainsClient(workspace)


def test_list_uses_tag_key_as_the_human_readable_name():
    workspace, client = _client()
    workspace.domains.list_domains.return_value = [
        SimpleNamespace(
            domain_id="domain-1",
            name="domains/domain-1",
            tag_key="Customer Operations",
            description="Customer-facing operational data",
            parent_domain_id=None,
        )
    ]

    result = client.list_domains()

    assert result[0].name == "Customer Operations"
    assert result[0].name != "domains/domain-1"
    assert result[0].tag_key == "Customer Operations"


def test_create_sends_the_label_as_tag_key_not_resource_name():
    workspace, client = _client()
    workspace.domains.create_domain.return_value = SimpleNamespace(
        domain_id="domain-1",
        name="domains/domain-1",
        tag_key="Customer Operations",
        description="Customer-facing operational data",
        parent_domain_id=None,
    )

    created = client.create_domain(
        "Customer Operations",
        description="Customer-facing operational data",
    )

    request = workspace.domains.create_domain.call_args.kwargs["domain"]
    assert request.tag_key == "Customer Operations"
    assert request.name is None
    assert created.name == "Customer Operations"


def _sdk_domain(tag_key="Customer Operations", description=None, parent=None):
    return SimpleNamespace(
        domain_id="domain-1",
        name="domains/domain-1",
        tag_key=tag_key,
        description=description,
        parent_domain_id=parent,
    )


def test_list_names_a_subdomain_by_the_last_segment_of_its_tag_key():
    workspace, client = _client()
    workspace.domains.list_domains.return_value = [_sdk_domain("Finance/Tax/Vat", parent="d0")]

    (domain,) = client.list_domains()

    assert domain.name == "Vat"
    assert domain.tag_key == "Finance/Tax/Vat"


def test_the_general_domain_is_recognised_by_its_tag_key():
    workspace, client = _client()
    workspace.domains.list_domains.return_value = [
        _sdk_domain("system.general_domain"),
        _sdk_domain("Sales"),
    ]

    general, other = client.list_domains()

    assert general.is_general and not other.is_general


def test_tag_key_helpers():
    assert tag_key_leaf("Finance/Tax") == "Tax"
    assert tag_key_leaf("Finance") == "Finance"
    assert tag_key_leaf(None) == ""
    assert child_tag_key(None, "Finance") == "Finance"
    assert child_tag_key("Finance", "Tax") == "Finance/Tax"
    assert encode_tag_key_for_path("Finance/Tax") == "Finance%2FTax"


# --- update: the mask never names an immutable field -------------------------


def test_update_sends_only_the_description_in_the_mask():
    workspace, client = _client()
    workspace.domains.get_domain.return_value = _sdk_domain("Finance/Tax", "Old", parent="d0")
    workspace.domains.update_domain.return_value = _sdk_domain("Finance/Tax", "New", parent="d0")

    updated = client.update_domain("domain-1", description="New")

    call = workspace.domains.update_domain.call_args.kwargs
    assert call["name"] == "domains/domain-1"
    assert call["update_mask"].ToJsonString() == "description"
    assert "tag_key" not in call["update_mask"].ToJsonString()
    assert "parent_domain_id" not in call["update_mask"].ToJsonString()
    # The current tag_key rides along (the body requires it); the server keeps it.
    assert call["domain"].tag_key == "Finance/Tax"
    assert call["domain"].parent_domain_id is None
    assert call["domain"].description == "New"
    assert updated.description == "New"


def test_update_has_no_rename_parameter():
    _, client = _client()
    with pytest.raises(TypeError):
        client.update_domain("domain-1", name="Other")  # type: ignore[call-arg]


def test_update_without_changes_does_not_call_the_api():
    workspace, client = _client()
    workspace.domains.get_domain.return_value = _sdk_domain()

    client.update_domain("domain-1")

    workspace.domains.update_domain.assert_not_called()


# --- tag policies -------------------------------------------------------------


def test_ensure_tag_policy_reuses_an_existing_policy():
    workspace, client = _client()

    created = client.ensure_tag_policy("Finance")

    assert created is False
    workspace.tag_policies.create_tag_policy.assert_not_called()


def test_ensure_tag_policy_creates_a_missing_policy():
    workspace, client = _client()
    workspace.tag_policies.get_tag_policy.side_effect = NotFound(
        "Tag policy with name Finance not found in account"
    )

    created = client.ensure_tag_policy("Finance")

    assert created is True
    (policy,) = workspace.tag_policies.create_tag_policy.call_args.args
    assert policy.tag_key == "Finance"


def test_ensure_tag_policy_encodes_the_slash_of_a_subdomain_key_for_the_lookup():
    workspace, client = _client()
    workspace.tag_policies.get_tag_policy.side_effect = NotFound("Tag policy not found")

    client.ensure_tag_policy("Finance/Tax")

    assert workspace.tag_policies.get_tag_policy.call_args.args == ("Finance%2FTax",)
    # The body keeps the key as is.
    (policy,) = workspace.tag_policies.create_tag_policy.call_args.args
    assert policy.tag_key == "Finance/Tax"


def test_ensure_tag_policy_treats_a_concurrent_create_as_reuse():
    workspace, client = _client()
    workspace.tag_policies.get_tag_policy.side_effect = NotFound("not found")
    workspace.tag_policies.create_tag_policy.side_effect = AlreadyExists("exists")

    assert client.ensure_tag_policy("Finance") is False


@pytest.mark.parametrize("error_class", [ResourceExhausted, InvalidParameterValue])
def test_ensure_tag_policy_reports_the_account_limit_with_a_code(error_class):
    workspace, client = _client()
    workspace.tag_policies.get_tag_policy.side_effect = NotFound("not found")
    workspace.tag_policies.create_tag_policy.side_effect = error_class(
        "The maximum number of tag policies allowed is reached for the account"
    )

    with pytest.raises(UcDomainError) as raised:
        client.ensure_tag_policy("Finance")

    assert raised.value.code == "tag_policy_limit_reached"
    assert raised.value.params == {"tag_key": "Finance"}
    assert "maximum number" not in raised.value.message  # the API text is not echoed


# --- create: coded refusals ---------------------------------------------------


def test_create_sends_the_full_tag_key_and_parent():
    workspace, client = _client()
    workspace.domains.create_domain.return_value = _sdk_domain("Finance/Tax", parent="d0")

    created = client.create_domain(
        "Tax", parent_domain_id="d0", tag_key="Finance/Tax", description="Taxes"
    )

    request = workspace.domains.create_domain.call_args.kwargs["domain"]
    assert (request.tag_key, request.parent_domain_id) == ("Finance/Tax", "d0")
    assert created.name == "Tax"


def test_create_reports_a_missing_tag_policy_with_a_code():
    workspace, client = _client()
    workspace.domains.create_domain.side_effect = NotFound(
        "Tag policy with name Finance/Tax not found in account"
    )

    with pytest.raises(UcDomainError) as raised:
        client.create_domain("Tax", parent_domain_id="d0", tag_key="Finance/Tax")

    assert raised.value.code == "tag_policy_missing"
    assert raised.value.params == {"tag_key": "Finance/Tax"}


def test_create_reports_a_rejected_subdomain_pattern_with_a_code():
    workspace, client = _client()
    workspace.domains.create_domain.side_effect = InvalidParameterValue(
        "Subdomain tag key 'Tax' must follow the pattern 'Finance/<SubdomainName>'"
    )

    with pytest.raises(UcDomainError) as raised:
        client.create_domain("Tax", parent_domain_id="d0", tag_key="Tax")

    assert raised.value.code == "tag_pattern_rejected"
    assert "must follow the pattern" not in raised.value.message  # the API text is not echoed


def test_an_immutable_field_refusal_has_a_code():
    workspace, client = _client()
    workspace.domains.get_domain.return_value = _sdk_domain()
    workspace.domains.update_domain.side_effect = InvalidParameterValue(
        "The provided FieldMask contains IMMUTABLE fields: tag_key"
    )

    with pytest.raises(UcDomainError) as raised:
        client.update_domain("domain-1", description="x")

    assert raised.value.code == "tag_key_immutable"


def test_a_permission_denied_becomes_the_domain_permission_error():
    workspace, client = _client()
    workspace.domains.list_domains.side_effect = PermissionDenied("denied")

    with pytest.raises(DomainPermissionError):
        client.list_domains()
