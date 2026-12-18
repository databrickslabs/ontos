"""Behavioral contract for side-effect-free publication previews."""

import copy

import pytest
from pydantic import ValidationError

from src.common.knowledge_composer import canonical_hash, compose, group_sources, three_way_diff
from src.models.knowledge_publications import (
    BodySection,
    Destination,
    FieldRule,
    PublicationConfig,
    PublicationLink,
    SourceRef,
    SourceSnapshot,
)


def snapshot(entity_id="one", **attributes):
    return SourceSnapshot(
        ref=SourceRef(entity_type="data_product", entity_id=entity_id),
        name=f"Product {entity_id}",
        version="v1",
        attributes=attributes,
    )


def config(sources=None, **kwargs):
    return PublicationConfig(
        destination=Destination(account_id="account", domain="operations"),
        sources=sources or [SourceRef(entity_type="data_product", entity_id="one")],
        **kwargs,
    )


def title_fields(**extra):
    return {"display_name": FieldRule(source="data_product:one.name"), **extra}


def codes(plan):
    return {issue["code"] for issue in plan["issues"]}


def test_defaults_map_real_fields_without_dumping_other_attributes():
    result = compose(
        config(preset="product"),
        [
            snapshot(
                description="Summary",
                owner_ids=["principal"],
                domain="operations",
                confidential="Do not publish",
            )
        ],
    )
    assert result["page"] == {
        "display_name": "Product one",
        "description": "Summary",
        "owner_ids": ["principal"],
        "domain": "operations",
    }
    assert not any(i["blocking"] for i in result["issues"])
    assert result["provenance"]["description"]["selected"][0]["version"] == "v1"
    assert "confidential" not in str(result)


def test_explicit_fallback_order_and_ignored_candidates():
    plan = compose(
        config(
            fields=title_fields(
                description=FieldRule(
                    source="data_product:one.absent",
                    fallback=["data_product:one.summary", "data_product:one.description"],
                )
            )
        ),
        [snapshot(summary="Preferred", description="Ignored")],
    )
    assert plan["page"]["description"] == "Preferred"
    assert [c["source"] for c in plan["ignored_candidates"]["description"]] == [
        "data_product:one.absent",
        "data_product:one.description",
    ]
    assert "ignored_candidate" in codes(plan)
    assert not any(i["blocking"] for i in plan["issues"])


def test_clear_omit_preserve_and_unresolved_are_distinct():
    plan = compose(
        config(
            fields=title_fields(
                description=FieldRule(mode="clear"),
                synonyms=FieldRule(mode="clear"),
                body=FieldRule(mode="preserve"),
                owner_ids=FieldRule(mode="omit"),
                state=FieldRule(source="data_product:one.absent"),
            )
        ),
        [snapshot()],
    )
    assert plan["page"]["description"] is None
    assert plan["page"]["synonyms"] == []
    assert not {"body", "owner_ids", "state"} & set(plan["update_mask"])
    assert plan["provenance"]["body"]["mode"] == "preserve"
    assert plan["provenance"]["owner_ids"]["mode"] == "omit"
    assert "unresolved_mapping" in codes(plan)


def test_custom_null_is_not_an_unset_mapping_and_hashes_differ():
    explicit = config(fields=title_fields(description=FieldRule(value=None)))
    absent = config(fields=title_fields(description=FieldRule()))
    a, b = compose(explicit, [snapshot()]), compose(absent, [snapshot()])
    assert "description" in a["update_mask"]
    assert "description" not in b["update_mask"]
    assert a["config_hash"] != b["config_hash"]


def test_source_selection_and_missing_snapshot_never_leak_extra_input():
    plan = compose(
        config(fields=title_fields(description=FieldRule(source="data_product:two.description"))),
        [snapshot(), snapshot("two", description="Unselected")],
    )
    assert "description" not in plan["page"]
    assert plan["source_versions"] == {"data_product:one": "v1"}
    missing = compose(config(fields=title_fields()), [])
    assert {"missing_source", "required_field"} <= codes(missing)


def test_duplicate_snapshots_fail_closed_instead_of_selecting_one():
    plan = compose(config(fields=title_fields()), [snapshot(), snapshot(description="different")])
    assert "duplicate_source" in codes(plan)
    assert not plan["source_versions"]
    assert "display_name" not in plan["page"]


def test_ambiguous_primary_mapping_and_placement_require_review():
    refs = [snapshot().ref, snapshot("two").ref]
    plan = compose(
        config(sources=refs, preset="product", grouping="combined"), [snapshot(), snapshot("two")]
    )
    assert "ambiguous_mapping" in codes(plan)
    assert "display_name" not in plan["page"]
    wrong_domain = compose(config(preset="product"), [snapshot(domain="other-domain")])
    assert "destination_mismatch" in codes(wrong_domain)


def test_body_placement_and_simple_formatting():
    plan = compose(
        config(
            fields=title_fields(),
            body_sections=[
                BodySection(
                    title="Purpose",
                    rule=FieldRule(
                        source="data_product:one.description", format="Context: {value}"
                    ),
                )
            ],
        ),
        [snapshot(description="Operations", other="Do not dump")],
    )
    assert plan["page"]["body"] == "## Purpose\n\nContext: Operations"
    assert "other" not in str(plan)
    conflict = compose(
        config(
            fields=title_fields(body=FieldRule(mode="preserve")),
            body_sections=[BodySection(title="Purpose", rule=FieldRule(value="Text"))],
        ),
        [snapshot()],
    )
    assert "ambiguous_body" in codes(conflict)
    assert "body" not in conflict["update_mask"]


@pytest.mark.parametrize(
    "template", ["{value.__class__}", "{value[0]}", "{other}", "{value!r}", "{{value}}"]
)
def test_executable_or_advanced_format_syntax_is_rejected(template):
    with pytest.raises(ValidationError):
        FieldRule(format=template)


def test_aggregation_is_explicit_and_records_all_contributors():
    plan = compose(
        config(
            fields=title_fields(
                description=FieldRule(
                    source="data_product:one.a",
                    fallback=["data_product:one.b"],
                    aggregation="join",
                    separator=" / ",
                ),
                synonyms=FieldRule(
                    source="data_product:one.synonyms",
                    fallback=["data_product:one.more"],
                    aggregation="unique",
                ),
            )
        ),
        [snapshot(a="A", b="B", synonyms=["X", "Y"], more=["Y", "Z"])],
    )
    assert plan["page"]["description"] == "A / B"
    assert plan["page"]["synonyms"] == ["X", "Y", "Z"]
    assert len(plan["provenance"]["description"]["selected"]) == 2


def test_invalid_types_and_lifecycle_are_blocking():
    plan = compose(
        config(
            fields=title_fields(
                owner_ids=FieldRule(value="not-a-list"), state=FieldRule(value="certified")
            )
        ),
        [snapshot()],
    )
    assert {"invalid_field_type", "invalid_state"} <= codes(plan)
    assert all(i["blocking"] for i in plan["issues"])


def test_determinism_hash_binding_and_input_immutability():
    one, two = snapshot(description="A"), snapshot("two", description="B")
    cfg = config(sources=[one.ref, two.ref], fields=title_fields())
    before = copy.deepcopy((cfg, one, two))
    plan = compose(cfg, [one, two])
    assert plan == compose(cfg, [two, one])
    assert (cfg, one, two) == before
    assert canonical_hash({"a": 1, "b": 2}) == canonical_hash({"b": 2, "a": 1})
    two.version = "v2"
    assert plan["plan_hash"] != compose(cfg, [one, two])["plan_hash"]
    assert plan["config_hash"] == compose(cfg, [one, two])["config_hash"]
    cfg.destination.account_id = "another-account"
    assert plan["config_hash"] != compose(cfg, [one, two])["config_hash"]
    plan["page"]["display_name"] = "Mutated result"
    assert compose(cfg, [one, two])["page"]["display_name"] == "Product one"


def test_nested_attributes_and_ids_containing_dots():
    source = snapshot("id.with.dots", metadata={"summary": "Nested"})
    plan = compose(
        config(
            sources=[source.ref],
            fields={
                "display_name": FieldRule(source="data_product:id.with.dots.name"),
                "description": FieldRule(source="data_product:id.with.dots.metadata.summary"),
            },
        ),
        [source],
    )
    assert plan["page"]["description"] == "Nested"


@pytest.mark.parametrize(
    "target",
    [
        "http://example.org",
        "javascript:alert(1)",
        "//example.org",
        "https://user:secret@example.org",
        "https://example.org\n/path",
        "https://",
        "https://example.org:bad",
    ],
)
def test_unsafe_links_are_rejected(target):
    with pytest.raises(ValidationError):
        PublicationLink(category="SOURCE", target_type="external_url", target=target)


def test_links_deduplicate_and_multiple_source_links_block():
    link = PublicationLink(
        category="SOURCE", target_type="external_url", target="https://example.org/a"
    )
    other = PublicationLink(category="SOURCE", target_type="page", target="accounts/a/pages/b")
    plan = compose(config(fields=title_fields(), links=[link, link]), [snapshot()])
    assert len(plan["links"]) == 1
    assert "ambiguous_source_link" not in codes(plan)
    plan = compose(config(fields=title_fields(), links=[link, other]), [snapshot()])
    assert "ambiguous_source_link" in codes(plan)


def test_groups_use_identity_not_duplicate_names_and_keep_missing_sources():
    one, two = snapshot(), snapshot("two")
    two.name = one.name
    cfg = config(sources=[one.ref, two.ref])
    groups = group_sources(cfg, [one])
    assert [g.sources for g in groups] == [[one.ref], [two.ref]]
    assert "missing_source" in codes(compose(groups[1], [one]))
    cfg.grouping = "combined"
    assert len(group_sources(cfg, [one, two])) == 1
    assert len(group_sources(cfg, [one, two])[0].sources) == 2


@pytest.mark.parametrize(
    "baseline,local,remote,status",
    [
        ("A", "A", "A", "unchanged"),
        ("A", "B", "A", "outbound"),
        ("A", "A", "B", "inbound"),
        ("A", "B", "C", "conflict"),
        ("A", "B", "B", "unchanged"),
    ],
)
def test_three_way_change_classification(baseline, local, remote, status):
    assert (
        three_way_diff({"body": baseline}, {"body": local}, {"body": remote})[0]["status"] == status
    )


def test_three_way_unknown_unmanaged_missing_and_null_do_not_delete_data():
    assert three_way_diff({"body": "A"}, {"body": "B"}, None)[0]["status"] == "unknown"
    assert three_way_diff({}, {}, {"unmanaged": "External"}) == []
    result = three_way_diff({"body": "A"}, {}, {"body": "External"})[0]
    assert result["status"] == "inbound"
    assert not result["presence"]["local"]
    missing = three_way_diff({"body": None}, {"body": None}, {})[0]
    assert missing["status"] == "inbound"
    assert not missing["presence"]["remote"]
    assert three_way_diff({"body": "A"}, {"body": "A"}, {})[0]["status"] == "inbound"


def test_rules_reject_ambiguous_overrides_and_unknown_native_fields():
    with pytest.raises(ValidationError):
        FieldRule(source="data_product:one.name", value="Override")
    with pytest.raises(ValidationError):
        config(fields={"unsupported": FieldRule(value="value")})


def test_api_json_round_trip_preserves_unset_and_explicit_null():
    cfg = config(fields=title_fields(description=FieldRule(value=None)))
    reloaded = PublicationConfig.model_validate_json(cfg.model_dump_json())
    assert "value" not in reloaded.fields["display_name"].model_fields_set
    assert "value" in reloaded.fields["description"].model_fields_set
    assert compose(cfg, [snapshot()]) == compose(reloaded, [snapshot()])


def test_combined_preset_uses_product_identity_and_concept_definition_fallback():
    product = snapshot()
    concept = SourceSnapshot(
        ref=SourceRef(entity_type="ontology_concept", entity_id="semantic"),
        name="Concept label",
        version="v3",
        attributes={"definition": "Business meaning", "synonyms": ["Operations"]},
    )
    plan = compose(
        config(sources=[product.ref, concept.ref], preset="combined", grouping="combined"),
        [concept, product],
    )
    assert plan["page"]["display_name"] == product.name
    assert plan["page"]["description"] == "Business meaning"
    assert plan["page"]["synonyms"] == ["Operations"]
    assert plan["provenance"]["description"]["selected"][0]["version"] == "v3"
    assert "body" not in plan["page"]


def test_concept_preset_does_not_require_a_product():
    concept = SourceSnapshot(
        ref=SourceRef(entity_type="ontology_concept", entity_id="semantic"),
        name="Operations",
        version="v3",
        attributes={"definition": "Meaning"},
    )
    plan = compose(config(sources=[concept.ref], preset="concept"), [concept])
    assert plan["page"]["display_name"] == "Operations"
    assert plan["page"]["description"] == "Meaning"
    assert not any(i["blocking"] for i in plan["issues"])


def test_custom_asset_led_publication_has_no_concept_dependency():
    asset = SourceSnapshot(
        ref=SourceRef(entity_type="asset", entity_id="table"),
        name="Operations table",
        version="1",
        attributes={},
    )
    plan = compose(
        config(sources=[asset.ref], fields={"display_name": FieldRule(source="asset:table.name")}),
        [asset],
    )
    assert plan["page"]["display_name"] == "Operations table"
    assert not any(i["blocking"] for i in plan["issues"])
