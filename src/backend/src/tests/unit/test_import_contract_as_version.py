"""Re-importing a contract file creates a new version of the contract imported before.

A pipeline that pushes every commit of a contracts repository uploads the same
file again with each change. With ``on_duplicate="version"`` the file's own id
(any string; Ontos records it as ``ontosOriginalId``) finds the contract it came
from: a version already imported is skipped, any other version joins the family
as a new version of the newest one, in the first lifecycle stage.
"""
import uuid
from pathlib import Path

import yaml
from sqlalchemy.orm import Session

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb


def _manager() -> DataContractsManager:
    mgr = DataContractsManager(data_dir=Path("/tmp"))
    mgr._update_search_index = lambda *a, **k: None
    return mgr


def _file(version: str, source_id: str = "urn:contracts:sales:sell-out", status: str = "draft", **extra):
    doc = {"apiVersion": "v3.1.0", "kind": "DataContract", "id": source_id, "name": "Sell-out",
           "version": version, "status": status, **extra}
    return [("sell-out.odcs.yaml", yaml.safe_dump(doc), "application/x-yaml")]


def _upload(db, version, **kw):
    return _manager().create_contracts_from_files(
        db=db, files=_file(version, **{k: v for k, v in kw.items() if k != "on_duplicate"}),
        current_user="ci@example.com", on_duplicate=kw.get("on_duplicate", "version"),
    )


def test_first_upload_creates_the_family_root(db_session: Session):
    result = _upload(db_session, "1.0.0")

    assert result.created == 1 and result.items[0].version_of is None
    root = db_session.get(DataContractDb, result.items[0].entity_id)
    assert root.version_family_id == root.id and root.parent_contract_id is None


def test_new_version_joins_the_family_of_the_newest_version(db_session: Session):
    first = _upload(db_session, "1.0.0").items[0]
    second = _upload(db_session, "1.1.0").items[0]
    third = _upload(db_session, "2.0.0").items[0]

    assert second.status == "created" and second.version_of == first.entity_id
    assert third.version_of == second.entity_id
    rows = {r.version: r for r in db_session.query(DataContractDb).filter(
        DataContractDb.version_family_id == first.entity_id)}
    assert set(rows) == {"1.0.0", "1.1.0", "2.0.0"}
    assert rows["2.0.0"].parent_contract_id == rows["1.1.0"].id


def test_same_version_again_is_skipped(db_session: Session):
    first = _upload(db_session, "1.0.0").items[0]

    again = _upload(db_session, "1.0.0")

    assert again.created == 0 and again.skipped == 1
    assert again.items[0].code == "import.versionExists"
    assert db_session.query(DataContractDb).filter(
        DataContractDb.version_family_id == first.entity_id).count() == 1


def test_new_version_starts_in_the_first_stage_whatever_the_file_says(db_session: Session):
    _upload(db_session, "1.0.0")

    item = _upload(db_session, "1.1.0", status="active").items[0]

    assert db_session.get(DataContractDb, item.entity_id).status == "draft"


def test_uuid_id_matches_a_contract_exported_from_ontos(db_session: Session):
    contract_id = str(uuid.uuid4())
    db_session.add(DataContractDb(id=contract_id, name="Sell-out", version="1.0.0", status="active",
                                  kind="DataContract", api_version="v3.1.0", version_family_id=contract_id))
    db_session.flush()

    item = _upload(db_session, "1.0.1", source_id=contract_id).items[0]

    assert item.version_of == contract_id
    assert db_session.get(DataContractDb, item.entity_id).version_family_id == contract_id


def test_without_version_mode_a_reimport_is_a_separate_contract(db_session: Session):
    first = _upload(db_session, "1.0.0").items[0]

    other = _upload(db_session, "1.1.0", on_duplicate="skip").items[0]

    assert other.status == "created" and other.version_of is None
    assert db_session.get(DataContractDb, other.entity_id).version_family_id != first.entity_id
