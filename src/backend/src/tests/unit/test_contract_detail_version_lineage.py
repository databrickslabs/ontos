"""The contract detail response carries the version lineage and the personal-draft owner.

The detail page reads `parentContractId` (the "based on" link, back-to-parent) and
`draftOwnerId` (the Personal Draft banner and its Commit Changes button) from
`GET /api/data-contracts/{id}`. The detail model never received them, and sent the
lineage fields in snake_case, so a personal draft showed no Commit button and its
version diff could not be reached from the page.
"""
import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb


def _manager():
    return DataContractsManager(data_dir=Path("/tmp"))


def _add(db_session: Session, **fields) -> DataContractDb:
    row = DataContractDb(id=str(uuid.uuid4()), name="orders", kind="DataContract", api_version="v3.1.0", **fields)
    db_session.add(row)
    db_session.commit()
    return row


def test_personal_draft_detail_has_owner_and_parent_in_camel_case(db_session: Session):
    parent = _add(db_session, version="1.0.0", status="active")
    draft = _add(db_session, version="1.1.0", status="draft", parent_contract_id=parent.id,
                 version_family_id=parent.id, change_summary="volume in hl", draft_owner_id="alice@example.com")

    # As FastAPI serialises the response model (by alias)
    api = _manager()._build_contract_api_model(db_session, draft).model_dump(by_alias=True)

    assert api["draftOwnerId"] == "alice@example.com"
    assert api["parentContractId"] == parent.id
    assert api["versionFamilyId"] == parent.id
    assert api["changeSummary"] == "volume in hl"
    assert "draft_owner_id" not in api and "parent_contract_id" not in api


def test_root_version_has_no_parent_or_draft_owner(db_session: Session):
    root = _add(db_session, version="1.0.0", status="active")

    api = _manager()._build_contract_api_model(db_session, root).model_dump(by_alias=True)

    assert api["parentContractId"] is None
    assert api["draftOwnerId"] is None
