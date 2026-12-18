"""Observable compiler, policy isolation, preview, and immutable hash contracts."""

import copy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from src.common.knowledge_templates import (
    PublicationTemplateError,
    compile_configuration,
    compose_configuration,
)
from src.models.knowledge_publications import PublicationConfig, SourceSnapshot


def database(**policy):
    db = Mock()
    db.query.return_value.filter_by.return_value.one_or_none.return_value = SimpleNamespace(
        configuration=json.dumps(policy)
    )
    return db


def config(**changes):
    return PublicationConfig.model_validate({
        "destination": {"account_id": "a", "domain": "domains/general"},
        "sources": [{"entity_type": "asset", "entity_id": "one"}],
        **changes,
    })


def snapshot(cfg, version="v1"):
    return SourceSnapshot(ref=cfg.sources[0], name="Inventory", version=version,
                          attributes={"description": "Summary", "unused": "Never dump this"})


def policy():
    return database(
        knowledge_default_fields={
            "display_name": {"source": "asset.name"},
            "description": {"value": "Workspace"},
            "synonyms": {"value": ["Default"]},
        },
        knowledge_templates={"overview": {
            "fields": {"description": {"source": "asset.description"}},
            "body_sections": [{"title": "Purpose", "rule": {"source": "asset.description"}}],
        }},
    )


def test_real_compilation_precedence_aliases_and_declared_immutability():
    cfg = config(template_id="overview", fields={"synonyms": {"mode": "omit"}})
    before = cfg.model_dump(mode="json")
    expanded = compile_configuration(policy(), cfg)
    assert expanded.fields["display_name"].source == "asset:one.name"
    assert expanded.fields["description"].source == "asset:one.description"
    assert expanded.fields["synonyms"].mode == "omit"
    assert expanded.body_sections[0].rule.source == "asset:one.description"
    plan = compose_configuration(policy(), cfg, [snapshot(cfg)])
    assert plan["page"]["description"] == "Summary"
    assert plan["page"]["body"] == "## Purpose\n\nSummary"
    assert "synonyms" not in plan["update_mask"]
    assert "Never dump this" not in str(plan)
    assert plan["provenance"]["display_name"]["configuration_layer"] == "workspace_default"
    assert plan["provenance"]["description"]["template_id"] == "overview"
    assert plan["provenance"]["synonyms"]["configuration_layer"] == "publication"
    assert cfg.model_dump(mode="json") == before
    expanded.fields["description"].source = "changed"
    assert compile_configuration(policy(), cfg).fields["description"].source == "asset:one.description"


@pytest.mark.parametrize("mode", ["preserve", "omit", "clear"])
def test_whole_rule_override_preserves_explicit_modes(mode):
    cfg = config(template_id="overview", body_sections=[], fields={"description": {"mode": mode}})
    expanded = compile_configuration(policy(), cfg)
    assert expanded.fields["description"].source is None
    plan = compose_configuration(policy(), cfg, [snapshot(cfg)])
    assert ("description" in plan["update_mask"]) == (mode == "clear")
    if mode == "clear":
        assert plan["page"]["description"] is None
    assert "body" not in plan["page"]


def test_omitted_vs_empty_sections_round_trip_with_presence_preserved():
    for changes, count in [({}, 1), ({"body_sections": []}, 0)]:
        cfg = config(template_id="overview", **changes)
        saved = cfg.model_dump(mode="json", exclude_unset=True)
        loaded = PublicationConfig.model_validate(saved)
        assert len(compile_configuration(policy(), loaded).body_sections) == count


@pytest.mark.parametrize("count", [0, 2])
def test_alias_never_first_wins_and_blocks_even_with_available_fallback(count):
    refs = [{"entity_type": "asset", "entity_id": str(i)} for i in range(count)]
    refs.append({"entity_type": "data_product", "entity_id": "product"})
    cfg = config(sources=refs, fields={"description": {
        "source": "asset.description", "fallback": ["data_product.description"]
    }, "display_name": {"value": "Title"}})
    sources = [SourceSnapshot(ref=r, name="Source", version="1", attributes={"description": "Text"})
               for r in cfg.sources]
    expanded = compile_configuration(database(), cfg)
    assert expanded.fields["description"].source == "asset.description"
    plan = compose_configuration(database(), cfg, sources)
    assert any(i["code"] == "unresolved_source_alias" and i["blocking"] for i in plan["issues"])
    assert plan["provenance"]["description"]["source_aliases"]["asset.description"] is None
    assert plan == compose_configuration(database(), cfg, list(reversed(sources)))


def test_exact_paths_dotted_ids_and_primary_concept_role():
    cfg = config(sources=[{"entity_type": "ontology_concept", "entity_id": "id.with.dots"}],
                 fields={"description": {"source": "primary_concept.definition"},
                         "display_name": {"source": "ontology_concept:id.with.dots.name"}})
    expanded = compile_configuration(database(), cfg)
    assert expanded.fields["description"].source == "ontology_concept:id.with.dots.definition"
    assert expanded.fields["display_name"].source == "ontology_concept:id.with.dots.name"


def test_preview_selected_ignored_and_source_version_evidence():
    cfg = config(fields={"display_name": {"value": "Title"}, "description": {
        "source": "asset.name", "fallback": ["asset.description"]}})
    plan = compose_configuration(database(), cfg, [snapshot(cfg)])
    assert plan["provenance"]["description"]["selected"][0]["version"] == "v1"
    assert plan["ignored_candidates"]["description"][0]["value"] == "Summary"
    assert plan["provenance"]["description"]["source_aliases"]["asset.name"] == "asset:one.name"


def test_admin_change_and_source_version_require_new_immutable_plan():
    db = policy()
    cfg = config(template_id="overview")
    old = compose_configuration(db, cfg, [snapshot(cfg)])
    frozen = copy.deepcopy(old)
    row = db.query.return_value.filter_by.return_value.one_or_none.return_value
    raw = json.loads(row.configuration)
    raw["knowledge_templates"]["overview"]["fields"]["description"] = {"value": "New policy"}
    row.configuration = json.dumps(raw)
    new = compose_configuration(db, cfg, [snapshot(cfg)])
    assert old == frozen
    assert old["config_hash"] != new["config_hash"]
    assert old["plan_hash"] != new["plan_hash"]
    versioned = compose_configuration(db, cfg, [snapshot(cfg, "v2")])
    assert new["config_hash"] == versioned["config_hash"]
    assert new["plan_hash"] != versioned["plan_hash"]
    assert old["source_versions"] == {"asset:one": "v1"}


@pytest.mark.parametrize("raw", [
    {"knowledge_default_fields": {"secret": {"value": "sensitive"}}},
    {"knowledge_default_fields": {"description": {"format": "{value.__class__}"}}},
    {"knowledge_templates": {"x": {"fields": {}, "executable": "sensitive"}}},
    {"knowledge_templates": {"x": {"fields": {"body": {"template": "sensitive"}}}}},
    {"knowledge_templates": {"x": {"fields": {}, "body_sections": [{"title": "X", "rule": {"format": "{other}"}}]}}},
    {"knowledge_templates": []},
])
def test_strict_allowlist_sanitizes_invalid_policy(raw):
    with pytest.raises(PublicationTemplateError) as error:
        compile_configuration(database(**raw), config())
    assert str(error.value) == "Publication template settings are invalid or unavailable"
    assert "sensitive" not in str(error.value)


def test_unknown_template_and_browser_policy_are_rejected():
    with pytest.raises(PublicationTemplateError, match="Unknown publication template"):
        compile_configuration(database(), config(template_id="sensitive"))
    with pytest.raises(ValidationError):
        config(knowledge_templates={"browser": {"fields": {}}})
    with pytest.raises(ValidationError):
        config(knowledge_default_fields={})


def test_absent_row_is_real_empty_policy_and_malformed_row_fails_closed():
    db = database()
    chain = db.query.return_value.filter_by.return_value.one_or_none
    chain.return_value = None
    cfg = config()
    assert compile_configuration(db, cfg).fields == {}
    chain.return_value = SimpleNamespace(configuration="[1]")
    with pytest.raises(PublicationTemplateError):
        compile_configuration(db, cfg)
    chain.return_value = SimpleNamespace(configuration="not json")
    with pytest.raises(PublicationTemplateError):
        compile_configuration(db, cfg)


@pytest.mark.parametrize("mode", ["preserve", "omit", "clear"])
def test_publication_body_rule_supersedes_inherited_section_placement(mode):
    cfg = config(template_id="overview", fields={"body": {"mode": mode}})
    expanded = compile_configuration(policy(), cfg)
    assert expanded.body_sections == []
    plan = compose_configuration(policy(), cfg, [snapshot(cfg)])
    assert not any(i["code"] == "ambiguous_body" for i in plan["issues"])
    assert ("body" in plan["update_mask"]) == (mode == "clear")


def test_explicit_sections_supersede_lower_layer_body_rule():
    db = database(knowledge_default_fields={"body": {"value": "Default body"}})
    cfg = config(body_sections=[])
    assert "body" not in compile_configuration(db, cfg).fields


def test_json_text_settings_from_generic_workflow_editor_match_object_policy():
    fields = {"display_name": {"source": "asset.name"}}
    recipes = {"overview": {"fields": {"description": {"source": "asset.description"}}}}
    cfg = config(template_id="overview")
    text = database(knowledge_default_fields=json.dumps(fields), knowledge_templates=json.dumps(recipes))
    objects = database(knowledge_default_fields=fields, knowledge_templates=recipes)
    assert compose_configuration(text, cfg, [snapshot(cfg)]) == compose_configuration(objects, cfg, [snapshot(cfg)])


@pytest.mark.parametrize("value", ['not json', '[]', 'null', 'false', '"{}"', 1, None])
@pytest.mark.parametrize("key", ['knowledge_default_fields', 'knowledge_templates'])
def test_json_text_policy_requires_an_object_and_sanitizes_errors(key, value):
    with pytest.raises(PublicationTemplateError) as error:
        compile_configuration(database(**{key: value}), config())
    assert str(error.value) == "Publication template settings are invalid or unavailable"


def test_json_text_still_rejects_executable_format_and_unknown_recipe_keys():
    for recipe in [
        {"fields": {"description": {"format": "{value.__class__}"}}},
        {"fields": {}, "code": "private text"},
    ]:
        with pytest.raises(PublicationTemplateError):
            compile_configuration(database(knowledge_templates=json.dumps({"x": recipe})), config(template_id="x"))


def test_yaml_admin_keys_use_existing_string_editor_without_becoming_job_arguments():
    from pathlib import Path
    import yaml

    path = Path(__file__).parents[2] / "workflows/knowledge_page_sync/knowledge_page_sync.yaml"
    data = yaml.safe_load(path.read_text())
    definitions = {p['name']: p for p in data['configurable_parameters']}
    for key in ('knowledge_default_fields', 'knowledge_templates'):
        assert definitions[key]['type'] == 'string'
        assert json.loads(definitions[key]['default']) == {}
        assert key not in data['parameters']
        assert '--' + key not in data['tasks'][0]['spark_python_task']['parameters']


def test_available_templates_lists_sorted_ids_without_private_recipe_content():
    from src.common.knowledge_templates import available_templates

    db = database(knowledge_templates=json.dumps({
        'zeta': {'fields': {'description': {'value': 'private policy content'}}},
        'alpha': {'fields': {}},
    }))
    assert available_templates(db) == [{'id': 'alpha'}, {'id': 'zeta'}]
    assert available_templates(database()) == []
    with pytest.raises(PublicationTemplateError):
        available_templates(database(knowledge_templates='not json'))
