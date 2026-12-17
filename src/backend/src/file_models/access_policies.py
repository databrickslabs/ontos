"""File model for Access Policy releases (Indirect delivery writes Ontos YAML)."""

from typing import Any, Dict, List

from src.db_models.access_policies import AccessPolicyReleaseDb

from .base import FileModel, FileModelRegistry, register_file_model


def _git_delivered(entry: Dict[str, Any]) -> bool:
    return any(r.get("mode") == "indirect" and r.get("success") for r in entry.get("results") or [])


# A release in one of these statuses is no longer meant to ship: Sync All drops its file (an orphan) rather than keep it.
RELEASE_STATUSES_OUT_OF_GIT = ("discarded", "superseded")


def releases_in_git(db: Any) -> List[AccessPolicyReleaseDb]:
    """The Sync All fetcher (#258): every live release an Indirect delivery wrote to Git.

    Never a release that wasn't delivered to Git: a draft, an unapproved release or one shipped only Direct / Manual
    must not reach the CI that applies the repository. A discarded or superseded release leaves Git too, so a CI that
    applies the repository can't apply it again (#1085 review).
    """
    rows = (db.query(AccessPolicyReleaseDb)
            .filter(AccessPolicyReleaseDb.delivery_results.isnot(None),
                    AccessPolicyReleaseDb.status.notin_(RELEASE_STATUSES_OUT_OF_GIT))
            .order_by(AccessPolicyReleaseDb.target, AccessPolicyReleaseDb.sequence).all())
    return [r for r in rows if any(isinstance(e, dict) and _git_delivered(e) for e in r.delivery_results or [])]


@register_file_model
class AccessPolicyReleaseFileModel(FileModel[AccessPolicyReleaseDb]):
    """One YAML file per release: the full desired state, the diff and a SQL runbook.

    External CI applies ``spec.changes`` (or reconciles to ``spec.grants``) and an
    admin then marks the release as applied in Ontos, which updates the Grant Ledger.
    """

    ENTITY_TYPE = "AccessPolicyRelease"
    SUBDIRECTORY = "access-policies/releases"
    ONE_FILE_PER_RECORD = True

    # ``entity`` is the release row or the delivery snapshot (same attributes, ``changes`` = what ships).
    @classmethod
    def get_filename(cls, entity: AccessPolicyReleaseDb) -> str:
        return f"{entity.target}-release-{entity.sequence:05d}.yaml"

    @classmethod
    def _get_metadata(cls, entity: AccessPolicyReleaseDb) -> Dict[str, Any]:
        metadata = super()._get_metadata(entity)
        metadata['name'] = f"{entity.target}-release-{entity.sequence}"
        return metadata

    @classmethod
    def to_yaml_dict(cls, entity: AccessPolicyReleaseDb) -> Dict[str, Any]:
        changes = entity.changes or {}
        result: Dict[str, Any] = {
            'target': entity.target,
            'sequence': entity.sequence,
            'releaseKind': entity.release_kind,
            'approvedBy': entity.approved_by,
            'sourcePolicies': entity.source_policies or [],
            'changes': {
                'grant': changes.get('add') or [],
                'revoke': changes.get('remove') or [],
                'updateExpiry': changes.get('update') or [],
                # Pre-existing platform grants Ontos stops tracking; never revoke these.
                'untrack': changes.get('untrack') or [],
            },
            'sql': changes.get('sql') or [],
            'grants': (entity.plan or {}).get('grants') or [],
        }
        if entity.notes:
            result['notes'] = entity.notes
        return result


# The fetcher registry comes with Git Sync All (#258); before it, there's nothing to register.
if hasattr(FileModelRegistry, "register_fetcher"):
    FileModelRegistry.register_fetcher(AccessPolicyReleaseFileModel.ENTITY_TYPE, releases_in_git)
