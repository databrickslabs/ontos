"""erwin Repository-format XML and JSON exports → IR (PRD #1718, #1719, #1723).

Both fixtures hold the same synthetic logical-only model ("Staffing Mini") in
the layout of real erwin DM 15 exports: array-wrapped references, UDP
instances, attached-object subject areas, numeric codes, and (in JSON)
metamodel IDs with derived values left out.
"""
from pathlib import Path

import pytest

from src.common.odcs_validation import validate_odcs_contract
from src.model_import.erwin.json_reader import read_erwin_json
from src.model_import.erwin.map_concepts import map_concepts
from src.model_import.erwin.map_contracts import map_contracts
from src.model_import.erwin.parse import parse_erwin
from src.model_import.erwin.xml_reader import ErwinParseError, read_erwin_xml
from src.models.model_import import ModelImportOptions

DATA = Path(__file__).resolve().parents[1] / "data" / "erwin"
XML = DATA / "staffing_mini_repository.xml"
JSON = DATA / "staffing_mini.json"


def _id(n: int) -> str:
    return "{0F0F0F0F-0000-4000-8000-%012d}+00000000" % n


ORG, PERSON, EMPLOYMENT = _id(100), _id(200), _id(300)
EMP_PERSON, EMP_NO, EMP_ORG, EMP_START = _id(301), _id(302), _id(303), _id(304)


def _load(path):
    with path.open("rb") as f:
        return parse_erwin(f)


@pytest.fixture(scope="module", params=["xml", "json"])
def model(request):
    return _load(XML if request.param == "xml" else JSON)


@pytest.fixture(scope="module")
def both():
    return _load(XML), _load(JSON)


def _entity(model, name):
    return next(e for e in model.entities if e.name == name)


def _attr(entity, name):
    return next(a for a in entity.attributes if a.name == name)


class TestBothFormats:
    def test_header(self, model):
        assert model.name == "Staffing Mini"
        assert model.target_dbms == "1075859235"
        assert model.target_dbms_version == "16"
        assert [e.id for e in model.entities] and {e.id for e in model.entities} == {ORG, PERSON, EMPLOYMENT}

    def test_subject_areas_from_attached_objects(self, model):
        by_name = {s.name: s.entity_ids for s in model.subject_areas}
        # relationships attached to a subject area are not entities
        assert by_name == {"People": [PERSON, EMPLOYMENT], "Organisations": [ORG]}
        assert not any("unknown entities" in w for w in model.warnings)

    def test_udp_values_and_defaults(self, model):
        person = _entity(model, "Person")
        assert person.udps == {"Notes": "Covers employees and applicants.", "Is Ref Data Entity": "0"}
        # the default applies where the UDP is not stated
        assert _entity(model, "Organisation").udps == {"Is Ref Data Entity": "0"}
        assert _attr(person, "Person Identifier").udps == {"Attribute Source": "HR system"}

    def test_logical_only(self, model):
        assert all(a.logical_only for e in model.entities for a in e.attributes)
        assert not any(a.physical_only for e in model.entities for a in e.attributes)
        assert model.is_logical_only()
        assert any("logical only" in w for w in model.warnings)

    def test_attribute_order_follows_erwin_order(self, model):
        names = [a.name for a in _entity(model, "Employment").attributes]
        assert names == ["Person Identifier", "Employment Number", "Organisation Identifier", "Employment Start Date"]

    def test_primary_key_member_order(self, model):
        assert _entity(model, "Employment").primary_key().attribute_ids == [EMP_PERSON, EMP_NO]

    def test_relationship_codes(self, model):
        rels = {r.name: r for r in model.relationships}
        assert rels["R/1"].kind.value == "identifying" and rels["R/1"].optional is False
        assert rels["R/1"].cardinality == "one_or_more"
        assert rels["R/2"].kind.value == "non_identifying" and rels["R/2"].optional is True
        assert rels["R/2"].fk_pairs == [[EMP_ORG, _id(101)]]
        assert not any(r.kind_inferred for r in model.relationships)

    def test_nullability(self, model):
        emp = _entity(model, "Employment")
        assert _attr(emp, "Person Identifier").nullable is False      # primary key
        assert _attr(emp, "Organisation Identifier").nullable is True  # via a nulls-allowed relationship
        assert _attr(_entity(model, "Person"), "Person Full Name").nullable is False  # stated

    def test_structural_domains_are_not_mapped(self, model):
        builtin = {d.name for d in model.domains if d.is_builtin}
        assert builtin == {"<default>", "Staffing Logical Types"}

    def test_types_come_from_domains(self, model):
        emp = _entity(model, "Employment")
        assert _attr(emp, "Employment Start Date").logical_type == "date"
        assert _attr(emp, "Person Identifier").logical_type == "identifier"


class TestJsonMatchesXml:
    def test_same_ids_and_content(self, both):
        """JSON omits derived physical types; everything else matches the XML export."""
        x, j = both

        def dump(m):
            d = m.model_dump(exclude={"source_format"})
            for e in d["entities"]:
                for a in e["attributes"]:
                    a.pop("physical_type")
            for dom in d["domains"]:
                dom.pop("physical_type")
            return d

        assert dump(x) == dump(j)
        assert j.source_format == "erwin_json" and x.source_format == "erwin_xml"

    def test_migrated_attribute_inherits_from_its_source(self, both):
        _, j = both
        a = _attr(_entity(j, "Employment"), "Person Identifier")
        assert a.domain_id == _id(13)
        assert a.definition == "Unique identifier of the person."
        assert a.udps == {"Attribute Source": "HR system"}
        assert a.physical_name == "Person_Identifier"

    def test_contracts_are_identical(self, both):
        """A model exported as XML and then as JSON re-imports as unchanged."""
        drafts = []
        for m in both:
            cm = map_concepts(m, "urn:test:staffing")
            drafts.append(map_contracts(m, ModelImportOptions(), cm.iri_by_id, {e.id: None for e in m.entities}))
        assert [d.fingerprint for d in drafts[0]] == [d.fingerprint for d in drafts[1]]


class TestLogicalOnlyContracts:
    def _drafts(self, options=None):
        m = _load(JSON)
        cm = map_concepts(m, "urn:test:staffing")
        return map_contracts(m, options or ModelImportOptions(), cm.iri_by_id, {e.id: None for e in m.entities})

    def _employment(self, drafts):
        return next(o for d in drafts for o in d.odcs["schema"] if o["name"] == "Employment")

    def test_logical_design_becomes_the_table_design(self):
        drafts = self._drafts()
        for d in drafts:
            validate_odcs_contract(d.odcs, strict=True)
        emp = self._employment(drafts)
        cols = {p["name"]: p for p in emp["properties"]}
        assert list(cols) == ["Person_Identifier", "Employment_Number", "Organisation_Identifier", "Employment_Start_Date"]
        # domain names such as "identifier" are not database types
        assert not any("physicalType" in p for p in cols.values())
        assert cols["Employment_Start_Date"]["logicalType"] == "date"
        assert cols["Person_Identifier"]["primaryKey"] and cols["Person_Identifier"]["required"]
        assert cols["Organisation_Identifier"]["required"] is False
        assert emp["relationships"]

    def test_migration_mode_types_from_logical_types(self):
        emp = self._employment(self._drafts(ModelImportOptions(migration_mode=True, dbms="postgresql")))
        types = {p["name"]: p["physicalType"] for p in emp["properties"]}
        assert types["Person_Identifier"] == "STRING"
        assert types["Employment_Start_Date"] == "DATE"


class TestJsonReader:
    def test_unknown_types_and_header_are_ignored(self):
        raw = read_erwin_json(str(JSON))
        assert {o.type for o in raw.objects} <= {
            "Model", "Entity", "Attribute", "Domain", "Key_Group", "Key_Group_Member",
            "Subject_Area", "Relationship", "Property_Type",
        }
        assert raw.root_attributes["Format"] == "erwin_JSON"

    def test_works_without_header(self, tmp_path):
        import json
        data = json.loads(JSON.read_text())[1:]
        p = tmp_path / "m.json"
        p.write_text(json.dumps(data))
        with p.open("rb") as f:
            assert parse_erwin(f).name == "Staffing Mini"

    def test_no_model_object(self, tmp_path):
        p = tmp_path / "m.json"
        p.write_text('[{"O_Id": "5", "O_Type": "1075838979", "Name": "x", "Properties": {}}]')
        with pytest.raises(ErwinParseError):
            with p.open("rb") as f:
                parse_erwin(f)


class TestRepositoryXmlReader:
    def test_udp_instances_are_not_objects(self):
        raw = read_erwin_xml(str(XML))
        assert "UDP_Instance" not in {o.type for o in raw.objects}
        person = next(o for o in raw.objects if o.id == PERSON)
        assert person.first("UDP:Entity.Logical.Notes") == "Covers employees and applicants."
        assert person.all("Attributes_Order_Ref")[0] == _id(201)


class TestBuilderRules:
    """Rules found while testing against real exports."""

    def _build(self, objects, source_format="erwin_xml"):
        from src.model_import.erwin.builder import build_model
        from src.model_import.erwin.xml_reader import RawModel, RawObject
        raw = [RawObject(id="M", type="Model", name="m", parent_id=None, props={"Name": ["m"]})]
        raw += [RawObject(id=i, type=t, name=i, parent_id=p, props=props) for i, t, p, props in objects]
        return build_model(RawModel(root_attributes={}, objects=raw), source_format=source_format)

    def _entity_with_nullable_domain(self):
        return [
            ("D", "Domain", "M", {"Name": ["d"], "Logical_Data_Type": ["text"], "Null_Option_Type": ["0"]}),
            ("E", "Entity", "M", {"Name": ["E"]}),
            ("A1", "Attribute", "E", {"Name": ["Key"], "Parent_Domain_Ref": ["D"]}),
            ("A2", "Attribute", "E", {"Name": ["Other"], "Parent_Domain_Ref": ["D"]}),
            ("K", "Key_Group", "E", {"Name": ["XPKE"], "Key_Group_Type": ["PK"]}),
            ("KM", "Key_Group_Member", "K", {"Attribute_Ref": ["A1"]}),
        ]

    def test_primary_key_beats_a_nullable_domain(self):
        m = self._build(self._entity_with_nullable_domain())
        attrs = {a.name: a.nullable for a in m.entities[0].attributes}
        assert attrs == {"Key": False, "Other": True}

    def test_min_info_warning_when_no_attribute_states_its_null_option(self):
        m = self._build(self._entity_with_nullable_domain())
        assert any("Min Info" in w for w in m.warnings)

    def test_subject_area_counts_unknown_referenced_entities(self):
        m = self._build([
            ("E", "Entity", "M", {"Name": ["E"]}),
            ("SA", "Subject_Area", "M", {
                "Name": ["S"], "Referenced_Entities_Ref": ["E", "GONE"],
                "User_Attached_Objects_Ref": ["E", "SOME-RELATIONSHIP"],
            }),
        ])
        assert m.subject_areas[0].entity_ids == ["E"]
        assert [w for w in m.warnings if "unknown entities" in w] == [
            "Subject area 'S' references 1 unknown entities; ignored."
        ]

    def test_numeric_target_server_code(self):
        from src.model_import.erwin.types import normalize_dbms
        assert normalize_dbms(_load(JSON).target_dbms) == "postgresql"


class TestJsonSkippedContent:
    def _write(self, tmp_path, extra):
        import json
        data = json.loads(JSON.read_text()) + extra
        p = tmp_path / "m.json"
        p.write_text(json.dumps(data))
        with p.open("rb") as f:
            return parse_erwin(f)

    def test_unrecognised_object_types_are_reported(self, tmp_path):
        m = self._write(tmp_path, [
            {"O_Id": "9001", "O_Type": "1075839999", "Parent_Id": "1", "Name": "V_STAFF", "Properties": {}},
            {"O_Id": "9002", "O_Type": "1075839999", "Parent_Id": "1", "Name": "V_ORG", "Properties": {}},
        ])
        assert any("2 object(s) of 1 type(s)" in w and "XML" in w for w in m.warnings)

    def test_diagram_objects_are_not_reported(self):
        assert not any("object(s) of" in w for w in _load(JSON).warnings)

    def test_deeply_nested_json_is_a_parse_error(self, tmp_path):
        p = tmp_path / "m.json"
        p.write_text("[" * 100_000 + "]" * 100_000)
        with pytest.raises(ErwinParseError):
            with p.open("rb") as f:
                parse_erwin(f)


class TestLogicalOnlyDrift:
    def test_no_type_mismatches_from_domain_names(self):
        from src.model_import.erwin.match_uc import UcColumn, table_drift
        m = _load(XML)  # XML carries erwin's derived physical types ("identifier", ...)
        org = _entity(m, "Organisation")
        cols = [UcColumn(name="Organisation_Identifier", data_type="STRING", nullable=False),
                UcColumn(name="Organisation_Name", data_type="STRING", nullable=True)]
        drift = table_drift(org, cols, "postgresql", model=m)
        assert drift.type_mismatches == []
        assert drift.missing_in_uc == [] and drift.extra_in_uc == []


class TestUdpsOnConcepts:
    """UDP values (business notes, sources, guidance) reach the concepts too."""

    def test_relationship_and_domain_udps_are_read(self, model):
        r1 = next(r for r in model.relationships if r.name == "R/1")
        assert r1.udps == {"Notes": "A person can hold several employments over time."}
        date = next(d for d in model.domains if d.name == ".date")
        assert date.udps == {"Use For": "calendar dates such as start and end dates"}
        assert {"Notes", "Use For", "Attribute Source"} <= set(model.udp_names)

    def test_udps_become_erwin_annotations(self, model):
        from rdflib import Literal, URIRef
        from src.model_import.erwin.map_concepts import ERWIN, udp_predicate
        cm = map_concepts(model, "urn:test:staffing")
        g = cm.graph

        def values(object_id, name):
            return {str(o) for o in g.objects(URIRef(cm.iri_by_id[object_id]), ERWIN[udp_predicate(name)])}

        assert values(PERSON, "Notes") == {"Covers employees and applicants."}
        assert values(PERSON, "Is Ref Data Entity") == {"0"}
        assert values(_id(201), "Attribute Source") == {"HR system"}
        assert values(_id(400), "Notes") == {"A person can hold several employments over time."}
        assert values(_id(14), "Use For") == {"calendar dates such as start and end dates"}
        assert (URIRef(cm.iri_by_id[PERSON]), ERWIN["udp.notes"], Literal("Covers employees and applicants.")) in g

    @pytest.mark.parametrize("name,local", [
        ("Typical Sources", "udp.typicalSources"), ("Notes", "udp.notes"),
        ("DDA Use For", "udp.dDAUseFor"), ("Is Ref Data Entity", "udp.isRefDataEntity"), ("—", "udp.value"),
    ])
    def test_udp_predicate_names(self, name, local):
        from src.model_import.erwin.map_concepts import udp_predicate
        assert udp_predicate(name) == local


class TestJsonPhysicalNames:
    def test_derived_names_follow_the_max_physical_name_length(self):
        from src.model_import.erwin.builder import build_model
        from src.model_import.erwin.xml_reader import RawModel, RawObject
        objects = [
            RawObject(id="M", type="Model", name="m", parent_id=None, props={"Name": ["m"]}),
            RawObject(id="N1", type="Naming_Options", name="PhysicalAttributeNamingOption", parent_id="M",
                      props={"Name": ["PhysicalAttributeNamingOption"], "Max_Length": ["12"]}),
            RawObject(id="N2", type="Naming_Options", name="LogicalAttributeNamingOption", parent_id="M",
                      props={"Name": ["LogicalAttributeNamingOption"], "Max_Length": ["5"]}),
            RawObject(id="E", type="Entity", name="Staff Member Record", parent_id="M", props={}),
            RawObject(id="A", type="Attribute", name="Contract Start Date", parent_id="E", props={}),
        ]
        m = build_model(RawModel(root_attributes={}, objects=objects), source_format="erwin_json")
        e = m.entities[0]
        assert e.physical_name == "Staff_Member_Record"   # no entity limit stated
        assert e.attributes[0].physical_name == "Contract_Sta"

    def test_reader_maps_naming_options(self, tmp_path):
        import json
        data = json.loads(JSON.read_text()) + [{
            "O_Id": "700", "O_Type": "1075839056", "Parent_Id": "1", "Name": "PhysicalAttributeNamingOption",
            "Properties": {"1073742126": ["PhysicalAttributeNamingOption", "kString"],
                           "1073742128": ["{0F0F0F0F-0000-4000-8000-000000000700}+00000000", "kLongId"],
                           "1075849198": ["10", "kInteger"]},
        }]
        p = tmp_path / "m.json"
        p.write_text(json.dumps(data))
        with p.open("rb") as f:
            m = parse_erwin(f)
        names = {a.physical_name for e in m.entities for a in e.attributes}
        assert names and all(len(n) <= 10 for n in names)
        assert not any("object(s) of" in w for w in m.warnings)


class TestReviewRules:
    """Builder and mapping rules tightened in review."""

    def _build(self, objects, source_format="erwin_xml", model_props=None):
        from src.model_import.erwin.builder import build_model
        from src.model_import.erwin.xml_reader import RawModel, RawObject
        raw = [RawObject(id="M", type="Model", name="m", parent_id=None, props={"Name": ["m"], **(model_props or {})})]
        raw += [RawObject(id=i, type=t, name=n, parent_id=p, props=props) for i, t, n, p, props in objects]
        return build_model(RawModel(root_attributes={}, objects=raw), source_format=source_format)

    def _parent_child(self, rel_null=None, domain_null="1"):
        rel = {"Parent_Entity_Ref": ["P"], "Child_Entity_Ref": ["C"], "Type": ["7"]}
        if rel_null:
            rel["Null_Option_Type"] = [rel_null]
        return [
            ("D", "Domain", "d", "M", {"Name": ["d"], "Logical_Data_Type": ["text"], "Null_Option_Type": [domain_null]}),
            ("P", "Entity", "P", "M", {}),
            ("PK1", "Attribute", "Key", "P", {"Parent_Domain_Ref": ["D"]}),
            ("PKG", "Key_Group", "XPKP", "P", {"Key_Group_Type": ["PK"]}),
            ("PKM", "Key_Group_Member", "m", "PKG", {"Attribute_Ref": ["PK1"]}),
            ("C", "Entity", "C", "M", {}),
            ("FK1", "Attribute", "Key", "C", {"Parent_Domain_Ref": ["D"], "Parent_Attribute_Ref": ["PK1"],
                                              "Parent_Relationship_Ref": ["R"]}),
            ("R", "Relationship", "R/1", "M", rel),
        ]

    def test_relationship_optionality_uses_stated_null_options_only(self):
        # The FK column's only null option is its domain's ("Not Null"); that
        # default must not decide whether the relationship is optional.
        m = self._build(self._parent_child(domain_null="1"))
        assert m.relationships[0].optional is None
        fk = m.entities[1].attributes[0]
        assert fk.nullable is False  # domain fallback, applied afterwards

    def test_json_relationship_rule_beats_the_domain(self):
        m = self._build(self._parent_child(rel_null="101", domain_null="0"), source_format="erwin_json")
        assert m.entities[1].attributes[0].nullable is False

    def test_json_columns_default_to_nullable(self):
        m = self._build(self._parent_child(rel_null="100", domain_null=""), source_format="erwin_json")
        assert m.entities[1].attributes[0].nullable is True

    def test_truncated_names_stay_unique(self):
        m = self._build([
            ("N", "Naming_Options", "PhysicalAttributeNamingOption", "M",
             {"Name": ["PhysicalAttributeNamingOption"], "Max_Length": ["14"]}),
            ("E", "Entity", "E", "M", {}),
            ("A1", "Attribute", "Assignment Start Local", "E", {}),
            ("A2", "Attribute", "Assignment Start UTC", "E", {}),
        ], source_format="erwin_json")
        names = [a.physical_name for a in m.entities[0].attributes]
        assert names == ["Assignment_Sta", "Assignment_S_2"]
        assert all(len(n) <= 14 for n in names)

    def test_logical_model_type_is_logical_only(self):
        m = self._build([("E", "Entity", "E", "M", {}), ("A", "Attribute", "A", "E", {})],
                        model_props={"Type": ["1"]})
        assert m.is_logical_only()

    def test_attribute_less_entities_do_not_make_a_model_logical_only(self):
        m = self._build([
            ("E1", "Entity", "E1", "M", {}),
            ("E2", "Entity", "E2", "M", {}),
            ("A", "Attribute", "A", "E2", {"Physical_Data_Type": ["INTEGER"]}),
        ], model_props={"Type": ["3"]})
        assert not m.is_logical_only()

    def test_contract_names_match_json_naming(self):
        from src.model_import.erwin.map_contracts import _column_name, table_name
        m = self._build([("E", "Entity", "Staff's Record", "M", {}),
                         ("A", "Attribute", "Employee's-Id", "E", {"Physical_Data_Type": ["INTEGER"]})],
                        model_props={"Type": ["3"]})
        e = m.entities[0]
        assert table_name(e) == "Staff_s_Record"
        assert _column_name(e.attributes[0]) == "Employee_s_Id"


def test_json_size_limit(monkeypatch, tmp_path):
    import io
    from src.model_import.erwin import parse
    monkeypatch.setattr(parse, "MODEL_IMPORT_MAX_JSON_BYTES", 100)
    with pytest.raises(ErwinParseError, match="XML"):
        parse_erwin(io.BytesIO(b"[" + b" " * 200 + b"]"))


class TestUnifiedColumns:
    """erwin unifies migrated attributes of the same name into one column."""

    def _model(self, source_format="erwin_xml"):
        b = TestReviewRules()
        return b._build([
            ("E", "Entity", "E", "M", {}),
            ("A1", "Attribute", "Org Id", "E", {"Physical_Name": ["Org_Id"], "Physical_Data_Type": ["INTEGER"]}),
            ("A2", "Attribute", "Name", "E", {"Physical_Name": ["Name"], "Physical_Data_Type": ["TEXT"]}),
            ("A3", "Attribute", "Org Id", "E", {"Physical_Name": ["Org_Id"], "Physical_Data_Type": ["INTEGER"]}),
            ("K", "Key_Group", "XPKE", "E", {"Key_Group_Type": ["PK"]}),
            ("KM", "Key_Group_Member", "m", "K", {"Attribute_Ref": ["A3"]}),
        ], source_format=source_format, model_props={"Type": ["3"]})

    def test_one_contract_column_per_name(self):
        from src.model_import.erwin.map_contracts import table_columns
        m = self._model()
        cols = table_columns(m, m.entities[0])
        assert [a.id for a in cols] == ["A3", "A2"]  # the key member stands for Org_Id

    def test_equal_full_names_stay_equal_when_cut(self):
        b = TestReviewRules()
        m = b._build([
            ("N", "Naming_Options", "PhysicalAttributeNamingOption", "M",
             {"Name": ["PhysicalAttributeNamingOption"], "Max_Length": ["8"]}),
            ("E", "Entity", "E", "M", {}),
            ("A1", "Attribute", "Organisation Identifier", "E", {}),
            ("A2", "Attribute", "Organisation Identifier", "E", {}),
        ], source_format="erwin_json")
        assert [a.physical_name for a in m.entities[0].attributes] == ["Organisa", "Organisa"]
