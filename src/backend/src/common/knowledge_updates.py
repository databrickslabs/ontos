"""Reviewed non-atomic Page updates, bound only to proven owned stored metadata.

There is no remote read or write here. A stored baseline is an observation,
not compare-and-swap: another writer can change it before the eventual patch.
Caller-owned source/destination authorization and human review remain mandatory.
"""

from copy import deepcopy
from typing import get_args

from src.common.knowledge_composer import canonical_hash
from src.db_models.knowledge_publications import KnowledgePublicationRevisionDb
from src.models.knowledge_publications import NativeField

NATIVE_FIELDS = frozenset(get_args(NativeField))
UPDATE_ISSUES = frozenset(
    {
        "owned_baseline_unavailable",
        "update_field_not_owned",
        "owned_field_baseline_missing",
        "unpublish_not_authorized",
        "reviewed_nonatomic_race",
    }
)


def _revisions(db, row):
    return (
        db.query(KnowledgePublicationRevisionDb)
        .filter_by(publication_id=row.id)
        .order_by(KnowledgePublicationRevisionDb.revision.desc())
        .all()
    )


def owned_baseline(db, row) -> dict:
    """Filter even legacy full-Page baselines using only persisted ownership proof.

    Successful revision masks accumulate ownership. An original create's Page
    checkpoint also proves the selected fields were written, even if later
    link work failed; it does not authorize a changed update before completion.
    """
    if row is None or not isinstance(row.baseline, dict):
        return {}
    fields = set()
    for revision in _revisions(db, row):
        if revision.status == "succeeded" or (revision.checkpoint or {}).get("page"):
            fields.update((revision.plan or {}).get("update_mask", []))
    return {
        key: deepcopy(row.baseline[key])
        for key in sorted(fields & NATIVE_FIELDS)
        if key in row.baseline
    }


def merge_owned_baseline(previous_owned: dict, observed: dict, update_mask: list[str]) -> dict:
    """Merge a successful write observation into an ALREADY ownership-filtered baseline.

    Pass owned_baseline(db,row) as previous_owned, never an unfiltered legacy
    remote response. Unselected observed fields never acquire ownership here.
    Missing selected response fields do not erase the last known observation.
    """
    merged = {key: deepcopy(value) for key, value in previous_owned.items() if key in NATIVE_FIELDS}
    for key in sorted(set(update_mask) & NATIVE_FIELDS):
        if key in observed:
            merged[key] = deepcopy(observed[key])
    return merged


def update_review_evidence(actor: str, plan: dict) -> dict:
    update = plan["remote_update"]
    return {
        "plan_hash": plan["plan_hash"],
        "remote_name": update["remote_name"],
        "baseline_hash": canonical_hash(update["baseline"]),
        "actor": actor,
    }


def bind_reviewed_update(
    db, row, plan: dict, *, operation="create_or_update", existing_revision=None
) -> dict:
    """Return a new deterministic plan with exact owned old/new field review.

    An ongoing original-create retry retains its original plan/hash. A succeeded
    Page always represents a new update intent, even for identical content.
    Only validation of an explicit current committed revision may reuse its
    frozen review envelope; fresh source/configuration/target projections remain
    untouched and must still compare equal in the executor.
    """
    result = deepcopy(plan)
    if row is None or not row.remote_name or operation != "create_or_update":
        return result
    revisions = _revisions(db, row)
    current = next((r for r in revisions if r.revision == row.current_revision), None)
    if (
        existing_revision is not None
        and current is not None
        and existing_revision.id == current.id
        and existing_revision.publication_id == row.id
        and existing_revision.revision == row.current_revision
        and (current.plan or {}).get("config_hash") == result.get("config_hash")
    ):
        frozen = current.plan or {}
        update = frozen.get("remote_update")
        if isinstance(update, dict) and update.get("remote_name") == row.remote_name:
            # Baseline advancement after an observed write cannot rewrite the
            # already confirmed revision used by its artifacts or recovery.
            # Never restore frozen page/source/configuration/target values.
            result["remote_update"] = deepcopy(update)
            result["issues"] = [
                issue for issue in result.get("issues", []) if issue["code"] not in UPDATE_ISSUES
            ] + [
                deepcopy(issue)
                for issue in frozen.get("issues", [])
                if issue["code"] in UPDATE_ISSUES
            ]
            result["plan_hash"] = canonical_hash(
                {key: value for key, value in result.items() if key != "plan_hash"}
            )
            return result
        page_checkpoint = (current.checkpoint or {}).get("page")
        if isinstance(page_checkpoint, dict):
            checkpoint_name = page_checkpoint.get("name") or (
                page_checkpoint.get("page") or {}
            ).get("name")
            if not update and checkpoint_name == row.remote_name:
                # A verified checkpoint binds the original create identity even
                # once its direct mode completed and artifacts remain readable.
                return result
    if (
        current is not None
        and row.status in ("queued", "running", "failed", "partial")
        and (current.checkpoint or {}).get("page")
        and not (current.plan or {}).get("remote_update")
        and (current.plan or {}).get("config_hash") == result.get("config_hash")
    ):
        return result
    result.pop("remote_update", None)
    result["issues"] = [i for i in result.get("issues", []) if i["code"] not in UPDATE_ISSUES]

    def block(code, field, message):
        result["issues"].append(
            {"code": code, "field": field, "message": message, "blocking": True}
        )

    baseline = owned_baseline(db, row)
    if not any(r.status == "succeeded" for r in revisions):
        block(
            "owned_baseline_unavailable",
            "remote_update",
            "Complete the original publication before reviewing a changed Page update; no successful owned baseline is available.",
        )
    selected = sorted(set(result.get("update_mask", [])) & NATIVE_FIELDS)
    known = set()
    for revision in revisions:
        if revision.status == "succeeded":
            known.update((revision.plan or {}).get("update_mask", []))
    patch = {key: deepcopy(result["page"][key]) for key in selected if key in result["page"]}
    for key in selected:
        if key not in known:
            block(
                "update_field_not_owned",
                key,
                "This field was not previously owned. Verified user remote access is required to acquire ownership and is currently unavailable; preserve or omit this field.",
            )
        elif key not in baseline:
            block(
                "owned_field_baseline_missing",
                key,
                "The selected owned field has no stored observation. Preserve it until a verified user review can establish its baseline.",
            )
    before = {key: deepcopy(baseline[key]) for key in selected if key in baseline and key in known}
    if baseline.get("state") == "PUBLISHED" and patch.get("state") == "DRAFT":
        block(
            "unpublish_not_authorized",
            "state",
            "Reviewed Page updates do not authorize unpublishing. Preserve the published state; unpublish remains unavailable.",
        )
    result["remote_update"] = {
        "remote_name": row.remote_name,
        "baseline": before,
        "patch": patch,
        "update_mask": selected,
        "diff": [
            {
                "field": key,
                "before": deepcopy(before[key]),
                "after": deepcopy(patch[key]),
                "changed": before[key] != patch[key],
            }
            for key in selected
            if key in before and key in patch
        ],
        "concurrency": "reviewed_nonatomic",
    }
    result["issues"].append(
        {
            "code": "reviewed_nonatomic_race",
            "field": "remote_update",
            "message": "This patch has no atomic concurrency protection. Another writer may change these fields after the stored observation; your reviewed values can overwrite those changes.",
            "blocking": False,
        }
    )
    result["plan_hash"] = canonical_hash(
        {key: value for key, value in result.items() if key != "plan_hash"}
    )
    return result


def reviewed_updates_enabled(db) -> bool:
    """Require an explicit saved administrator setting, never an environment default."""
    from src.common.knowledge_settings import publication_settings
    from src.db_models.workflow_configurations import WorkflowConfigurationDb

    saved = (
        db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one_or_none()
    )
    return saved is not None and publication_settings(db).KNOWLEDGE_ALLOW_NONATOMIC_UPDATES is True
