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
        destination=Destination(account_id="account", domain="domains/operations"),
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
                owner_ids=["123"],
                domain="domains/operations",
                confidential="Do not publish",
            )
        ],
    )
    assert result["page"] == {
        "display_name": "Product one",
        "description": "Summary",
        "owner_ids": ["123"],
        "domain": "domains/operations",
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


def relation_fixture():
    from src.models.knowledge_publications import RelationEdge, RelationRule

    refs = [SourceRef(entity_type="ontology_concept", entity_id=str(i)) for i in range(4)]
    edges = [
        RelationEdge(source=refs[a], target=refs[b], predicate="skos:related")
        for a, b in [(0, 1), (1, 2), (2, 0), (0, 3)]
    ]
    return refs, edges, RelationRule(predicates=["skos:related"], depth=4)


def test_relation_traversal_determinism_cycles_and_bounds():
    from src.common.knowledge_composer import traverse_relations

    refs, edges, rule = relation_fixture()
    pages = {
        r.key: PublicationLink(
            category="RELATED_ASSETS",
            target_type="page",
            target=f"page-{r.entity_id}",
            asset_scope_id="account",
        )
        for r in refs
    }
    result = traverse_relations([refs[0]], edges, rule, pages)
    assert result == traverse_relations([refs[0]], list(reversed(edges)), rule, pages)
    assert result["visited"] == [refs[1].key, refs[3].key, refs[2].key]
    assert len(result["links"]) == 3
    assert any(i["code"] == "relation_revisit" for i in result["issues"])
    assert not any(i["blocking"] for i in result["issues"])
    rule.max_items = 1
    bounded = traverse_relations([refs[0]], edges, rule, pages)
    assert len(bounded["visited"]) == 1
    assert any(i["code"] == "relation_item_limit" and i["blocking"] for i in bounded["issues"])
    rule.max_items = 100
    rule.depth = 1
    bounded = traverse_relations([refs[0]], edges, rule, pages)
    assert refs[2].key not in bounded["visited"]
    assert any(i["code"] == "relation_depth_limit" for i in bounded["issues"])


def test_relation_missing_handling_never_creates_pages():
    from src.common.knowledge_composer import traverse_relations

    refs, edges, rule = relation_fixture()
    result = traverse_relations([refs[0]], edges, rule)
    assert result["links"] == result["candidates"] == []
    rule.missing = "review_candidate"
    result = traverse_relations([refs[0]], edges, rule)
    assert len(result["candidates"]) == 3
    assert all(item["requires_review"] for item in result["candidates"])
    assert any(i["blocking"] for i in result["issues"])
    rule.missing = "external_url"
    external = {
        r.key: PublicationLink(
            category="RELATED_ASSETS",
            target_type="external_url",
            target=f"https://example.org/{r.entity_id}",
            asset_scope_id="account",
        )
        for r in refs
    }
    assert len(traverse_relations([refs[0]], edges, rule, external_links=external)["links"]) == 3
    assert traverse_relations([refs[0]], edges, rule)["links"] == []
    rule.predicates = ["skos:broader"]
    assert traverse_relations([refs[0]], edges, rule)["visited"] == []


def test_delivery_operation_defaults_and_scopes():
    cfg = config(fields=title_fields())
    assert cfg.delivery_modes == ["direct"]
    assert cfg.operation == "create_or_update"
    assert cfg.relation_rules == []
    cfg.operation = "unpublish"
    assert compose(cfg, [snapshot()])["page"]["state"] == "DRAFT"
    cfg.operation = "delete"
    assert "explicit_operation_review" in codes(compose(cfg, [snapshot()]))
    cfg.links = [
        PublicationLink(category="SOURCE", target_type="external_url", target="https://example.org")
    ]
    assert "missing_link_scope" in codes(compose(cfg, [snapshot()]))


def test_documented_api_limits_and_invalid_domain():
    result = compose(
        config(
            fields=title_fields(
                synonyms=FieldRule(value=["X"] * 51),
                owner_ids=FieldRule(value=["email@example.org"]),
                domain=FieldRule(value="bare-id"),
            )
        ),
        [snapshot()],
    )
    assert {"synonym_limit", "invalid_owner", "invalid_domain"} <= codes(result)


def test_composed_relation_plan_binds_resolved_links_and_requires_graph():
    refs, edges, rule = relation_fixture()
    cfg = config(
        sources=[refs[0]],
        fields={"display_name": FieldRule(value="Concept")},
        relation_rules=[rule],
    )
    root = SourceSnapshot(ref=refs[0], name="Concept", version="1")
    assert "relation_resolution_required" in codes(compose(cfg, [root]))
    pages = {
        r.key: PublicationLink(
            category="RELATED_ASSETS",
            target_type="page",
            target=f"page-{r.entity_id}",
            asset_scope_id="account",
        )
        for r in refs
    }
    plan = compose(cfg, [root], relation_edges=edges, relation_pages=pages)
    assert len(plan["links"]) == 3
    assert "relation_resolution_required" not in codes(plan)
    assert plan["plan_hash"] != compose(cfg, [root], relation_edges=[])["plan_hash"]


def test_adoption_mapping_defaults_and_resolution_optional_target():
    from src.models.knowledge_publications import PublicationResolution

    cfg = config(fields=title_fields())
    assert cfg.adoption_target is None
    resolution = PublicationResolution(
        field="description",
        action="adopt",
        target_source=cfg.sources[0],
        target_field="description.purpose",
    )
    assert resolution.target_source == cfg.sources[0]
    assert resolution.target_field == "description.purpose"
    assert PublicationResolution(field="body", action="restore").target_source is None


def test_adopt_plan_contains_only_reviewed_remote_value_and_no_outbound_mask():
    from src.models.knowledge_publications import AdoptionMapping

    ref = SourceRef(entity_type="asset", entity_id="table")
    cfg = config(
        sources=[ref],
        operation="adopt",
        adoption_target=AdoptionMapping(
            source=ref, field="description", remote_field="description"
        ),
        fields={
            "description": FieldRule(value="Reviewed external edit"),
            "body": FieldRule(value="Unrelated local body"),
        },
    )
    plan = compose(cfg, [SourceSnapshot(ref=ref, name="Table", version="1")])
    assert plan["page"] == {"description": "Reviewed external edit"}
    assert plan["update_mask"] == []
    assert plan["links"] == []
    assert not any(i["blocking"] for i in plan["issues"])
    assert "explicit_operation_review" not in codes(plan)
    assert (
        compose(
            PublicationConfig.model_validate_json(cfg.model_dump_json()),
            [SourceSnapshot(ref=ref, name="Table", version="1")],
        )
        == plan
    )
    changed = cfg.model_copy(deep=True)
    changed.adoption_target.field = "other_field"
    assert (
        compose(changed, [SourceSnapshot(ref=ref, name="Table", version="1")])["config_hash"]
        != plan["config_hash"]
    )


@pytest.mark.parametrize(
    "remote_rule",
    [
        None,
        FieldRule(mode="omit"),
        FieldRule(mode="preserve"),
        FieldRule(mode="clear"),
        FieldRule(source="data_product:one.description"),
        FieldRule(value=None),
        FieldRule(value="Remote", format="Prefix: {value}"),
    ],
)
def test_adopt_requires_explicit_resolved_remote_override(remote_rule):
    from src.models.knowledge_publications import AdoptionMapping

    ref = SourceRef(entity_type="data_product", entity_id="one")
    with pytest.raises(ValidationError):
        config(
            operation="adopt",
            adoption_target=AdoptionMapping(
                source=ref, field="description.purpose", remote_field="description"
            ),
            fields={} if remote_rule is None else {"description": remote_rule},
        )


def test_adopt_rejects_unrelated_target_and_missing_target():
    from src.models.knowledge_publications import AdoptionMapping

    with pytest.raises(ValidationError):
        config(operation="adopt", fields={"description": FieldRule(value="Remote")})
    unrelated = SourceRef(entity_type="asset", entity_id="unrelated")
    with pytest.raises(ValidationError):
        config(
            operation="adopt",
            fields={"description": FieldRule(value="Remote")},
            adoption_target=AdoptionMapping(
                source=unrelated, field="description", remote_field="description"
            ),
        )
    cfg = config(fields=title_fields())
    cfg.operation = "adopt"
    # Revalidate even an in-memory model mutated after initial validation.
    with pytest.raises(ValidationError):
        compose(cfg, [snapshot()])


@pytest.mark.parametrize("field", ["display_name", "domain"])
def test_preserving_required_field_blocks_create_but_allows_existing_page(field):
    fields = title_fields()
    fields[field] = FieldRule(mode="preserve")
    cfg = config(fields=fields)
    create = compose(cfg, [snapshot()])
    failures = [i for i in create["issues"] if i["field"] == field and i["blocking"]]
    assert len(failures) == 1
    assert failures[0]["code"] == "required_field"
    assert "new Page has no remote value to preserve" in failures[0]["message"]
    assert field not in create["page"]
    assert field not in create["update_mask"]
    assert create == compose(cfg, [snapshot()], remote_exists=False)

    update = compose(cfg, [snapshot()], remote_exists=True)
    assert not any(i["blocking"] for i in update["issues"])
    assert field not in update["page"]
    assert field not in update["update_mask"]
    assert update["provenance"][field]["mode"] == "preserve"
    assert create["plan_hash"] != update["plan_hash"]
    assert create["config_hash"] == update["config_hash"]


def test_existing_page_still_requires_resolved_values_when_not_preserved():
    for mode in ("omit", "clear"):
        cfg = config(fields={"display_name": FieldRule(mode=mode)})
        result = compose(cfg, [snapshot()], remote_exists=True)
        assert any(i["field"] == "display_name" and i["blocking"] for i in result["issues"])


@pytest.mark.parametrize("remote_exists", [False, True])
def test_adoption_does_not_require_title_with_remote_existence_context(remote_exists):
    from src.models.knowledge_publications import AdoptionMapping

    ref = SourceRef(entity_type="data_product", entity_id="one")
    cfg = config(
        operation="adopt",
        adoption_target=AdoptionMapping(
            source=ref, field="description.purpose", remote_field="description"
        ),
        fields={"description": FieldRule(value="Reviewed remote description")},
    )
    result = compose(cfg, [snapshot()], remote_exists=remote_exists)
    assert result["page"] == {"description": "Reviewed remote description"}
    assert not any(i["blocking"] for i in result["issues"])
    assert result["update_mask"] == []
