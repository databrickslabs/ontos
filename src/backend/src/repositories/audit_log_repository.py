from datetime import datetime
from typing import List, Optional, Sequence

from sqlalchemy import select, func, or_, not_, distinct
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from src.common.repository import CRUDBase
from src.models.audit_log import AuditLogCreate  # Pydantic model for creation
from src.db_models.audit_log import AuditLogDb # Corrected import

# Action-type buckets for the audit trail filters. Actions are free-form names
# written by the call sites, so the buckets are name patterns, matched
# case-insensitively. Anything that matches no bucket is "other" and only
# appears when no action-type filter is applied.
AUDIT_ACTION_TYPES = ("create", "update", "approve", "delete")

_READ_EXACT = ("GET", "LIST", "VIEW", "READ")
_READ_PREFIXES = ("GET_", "LIST_", "VIEW_", "READ_", "QUERY_", "SPARQL_QUERY")

# Per bucket: names that start with / end with / contain one of these.
_ACTION_TYPE_PREFIXES = {
    "create": ("CREATE", "ADD_", "IMPORT", "UPLOAD", "LINK_"),
    "update": ("UPDATE", "REPLACE_", "STATUS_CHANGE", "MATURITY_CHANGED", "TAG_ASSIGN", "TAGS_SET",
               "ASSIGN_OWNER", "SET_", "RESET_", "RESTORE_"),
    "approve": ("HANDLE_", "CERTIFY"),
    "delete": ("DELETE", "REMOVE", "UNLINK_", "DETACH", "REVOKE_"),
}
_ACTION_TYPE_SUFFIXES = {
    "create": ("_CREATE", "_ADD"),
    "update": ("_UPDATE",),
    "approve": (),
    "delete": ("_REMOVE",),
}
_ACTION_TYPE_CONTAINS = {
    "create": (),
    "update": (),
    "approve": ("APPROV",),
    "delete": ("DELETE",),
}


def normalize_feature(feature: str) -> str:
    """Feature ids are written with both '_' and '-' over time; compare them as '-'."""
    return feature.replace("_", "-")


def _feature_condition(column, feature: str) -> ColumnElement:
    return func.replace(column, "_", "-") == normalize_feature(feature)


def _is_read_condition(column) -> ColumnElement:
    upper = func.upper(column)
    clauses = [upper.in_(_READ_EXACT)]
    clauses += [upper.startswith(prefix, autoescape=True) for prefix in _READ_PREFIXES]
    return or_(*clauses)


def _action_type_condition(column, action_type: str) -> ColumnElement:
    upper = func.upper(column)
    clauses = [upper.startswith(p, autoescape=True) for p in _ACTION_TYPE_PREFIXES[action_type]]
    clauses += [upper.endswith(s, autoescape=True) for s in _ACTION_TYPE_SUFFIXES[action_type]]
    clauses += [upper.contains(c, autoescape=True) for c in _ACTION_TYPE_CONTAINS[action_type]]
    return or_(*clauses)


class AuditLogRepository(CRUDBase[AuditLogDb, AuditLogCreate, AuditLogCreate]):

    def _apply_filters(
        self,
        statement,
        *,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        username: Optional[str] = None,
        feature: Optional[str] = None,
        action: Optional[str] = None,
        success: Optional[bool] = None,
        action_type: Optional[str] = None,
        include_reads: bool = True,
    ):
        if start_time:
            statement = statement.where(self.model.timestamp >= start_time)
        if end_time:
            statement = statement.where(self.model.timestamp <= end_time)
        if username:
            statement = statement.where(self.model.username == username)
        if feature:
            statement = statement.where(_feature_condition(self.model.feature, feature))
        if action:
            statement = statement.where(self.model.action == action)
        if success is not None:
            statement = statement.where(self.model.success == success)
        if action_type:
            statement = statement.where(_action_type_condition(self.model.action, action_type))
        if not include_reads:
            statement = statement.where(not_(_is_read_condition(self.model.action)))
        return statement

    def get_multi(
        self,
        db: Session,
        *,
        skip: int = 0,
        limit: int = 100,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        username: Optional[str] = None,
        feature: Optional[str] = None,
        action: Optional[str] = None,
        success: Optional[bool] = None,
        action_type: Optional[str] = None,
        include_reads: bool = True,
    ) -> Sequence[AuditLogDb]:
        """Retrieve multiple audit logs with filtering and pagination."""
        statement = select(self.model).order_by(self.model.timestamp.desc())
        statement = self._apply_filters(
            statement, start_time=start_time, end_time=end_time, username=username,
            feature=feature, action=action, success=success,
            action_type=action_type, include_reads=include_reads,
        )
        statement = statement.offset(skip).limit(limit)

        result = db.execute(statement)
        return result.scalars().all()

    def get_multi_count(
        self,
        db: Session,
        *,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        username: Optional[str] = None,
        feature: Optional[str] = None,
        action: Optional[str] = None,
        success: Optional[bool] = None,
        action_type: Optional[str] = None,
        include_reads: bool = True,
    ) -> int:
        """Count audit logs with filtering."""
        statement = select(func.count()).select_from(self.model)
        statement = self._apply_filters(
            statement, start_time=start_time, end_time=end_time, username=username,
            feature=feature, action=action, success=success,
            action_type=action_type, include_reads=include_reads,
        )

        result = db.execute(statement)
        return result.scalar_one()

    def get_distinct_features(self, db: Session) -> List[str]:
        """Distinct feature ids in the trail, normalised and sorted."""
        result = db.execute(select(distinct(self.model.feature)))
        return sorted({normalize_feature(f) for f in result.scalars().all() if f})


audit_log_repository = AuditLogRepository(AuditLogDb)
