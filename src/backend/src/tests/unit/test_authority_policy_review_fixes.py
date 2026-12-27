"""ARF 1.2.0 review fixes on Authority Policies (#1294 review of #1495).

Policy tags are saved (they were dropped: dicts reached the tag repository), and the
validity template refuses a reference that isn't effective yet.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.common import authority_rule as arule
from src.common.authority_check_templates import get_template
from src.common.compliance_dsl import evaluate_rule_strict
from src.controller import authority_policy_manager as apm
from src.models.tags import AssignedTagCreate

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _policy(valid_from=None, valid_to=None):
    return SimpleNamespace(valid_from=valid_from, valid_to=valid_to, policy_key="P", version="1",
                           parent_policy_id=None, url=None, title="t", summary=None)


def test_dict_tags_become_assigned_tag_creates_by_fqn():
    tags = apm.AuthorityPolicyManager._tag_creates([
        {"fully_qualified_name": "Gov.Risk", "assigned_value": "high"},
        {"tag_fqn": "Gov.Owner"},
        "Gov.Plain",
        {"assigned_value": "no identity"},
    ])
    assert [(t.tag_fqn, t.assigned_value) for t in tags] == [
        ("Gov.Risk", "high"), ("Gov.Owner", None), ("Gov.Plain", None),
    ]
    assert all(isinstance(t, AssignedTagCreate) for t in tags)


def test_set_tags_hands_the_repository_objects_not_dicts(monkeypatch):
    seen = {}
    fake = MagicMock()
    fake.set_tags_for_entity.side_effect = lambda db, **kw: seen.update(kw)
    monkeypatch.setattr("src.controller.tags_manager.TagsManager", lambda: fake)

    apm.AuthorityPolicyManager()._set_tags(MagicMock(), "pol-1", [{"fully_qualified_name": "Gov.Risk"}], "me@x.com")

    assert [t.tag_fqn for t in seen["tags"]] == ["Gov.Risk"]
    assert seen["user_email"] == "me@x.com"


def test_a_reference_not_yet_effective_is_reported_and_not_expired():
    view = apm.policy_ref_view(_policy(valid_from=NOW + timedelta(days=30)), at=NOW)
    assert view["not_yet_valid"] is True
    assert view["expired"] is False


def test_an_effective_reference_is_not_not_yet_valid():
    assert apm.policy_ref_view(_policy(valid_from=NOW - timedelta(days=1)), at=NOW)["not_yet_valid"] is False


def test_the_validity_template_refuses_a_reference_not_yet_effective():
    rule = get_template("justification_within_window").rule
    assert "policy_ref.not_yet_valid = False" in rule
    future = apm.policy_ref_view(_policy(valid_from=NOW + timedelta(days=30)), at=NOW)
    obj = arule.evaluation_object({}, {}, policy_ref=future)
    assert evaluate_rule_strict(rule, obj).passed is False
    current = apm.policy_ref_view(_policy(valid_from=NOW - timedelta(days=1)), at=NOW)
    assert evaluate_rule_strict(rule, arule.evaluation_object({}, {}, policy_ref=current)).passed is True
