"""Snowflake target adapter: Entitlement IR → Snowflake role grants (RBAC). Pure module.

Snowflake grants object privileges to *roles* only, and a grant on a container does
not reach its children. The adapter bridges both, as an implementation detail of
the target (Lars, 2026-10-17: "joint groups are an adapter detail"):

* **Principals → roles.** ``group:X`` → the role ``X`` (SCIM provisioning creates a
  role per IdP group with the group's name); everyone → ``PUBLIC``; a user or
  service principal gets a derived role ``ONTOS_U_<hash>`` per target that Ontos creates and
  grants to that user. Role memberships are ledger rows (securable_type ``role``)
  like any grant, so they are diffed, revoked and expire the same way.
* **Containers → ALL + FUTURE grants.** ``read`` on a schema becomes SELECT on all
  existing and future tables and views in it (database: in every schema), plus the
  ``USAGE`` on the parents a role needs to reach them.

Object and role identifiers are rendered upper-cased and double-quoted: that is how
Snowflake stores unquoted names, and quoting keeps every name safe in SQL. Mixed-case
(quoted) object names aren't supported — Ontos refs are case-insensitive.

User names are different: SCIM stores the IdP's ``userName`` as the user's ``NAME``
exactly as sent (usually the lower-case e-mail / UPN), and a quoted identifier is
case-sensitive, so ``"ALICE@X.COM"`` is not the user ``alice@x.com``. Users are therefore
rendered as Ontos knows them (lower-case) unless the target's connection says otherwise:
``user_names`` maps a principal to its exact Snowflake ``NAME`` (e.g. a mixed-case UPN, or
``MAP_SCIM_USERNAME_TO_ENTERPRISE_ATTR`` accounts where NAME isn't the login), and
``user_name_case: upper`` suits accounts whose users were created unquoted. The mapping applies
when the release is compiled: a role membership row names the user by that exact NAME, so the
Grant Ledger remembers who holds the role, and a later mapping change revokes it from the old
NAME and grants it to the new one. The runbook names the ``SHOW USERS`` check for every user it
grants to or revokes from.

No Direct delivery: there's no Snowflake connection in Ontos yet, so releases ship
Indirect (Git, for the customer's CI) or Manual (runbook).
"""
from __future__ import annotations

import hashlib
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.common import odrl
from src.common import uc_policy_adapter as uc
from src.common.odrl_compiler import (
    EVERYONE,
    GATE_UNSUPPORTED,
    SEVERITY_ERROR,
    SEVERITY_INFO,
    EntitlementPlan,
    GatedRule,
)
from src.common.policy_targets import TargetAdapter

SYSTEM = "snowflake"
PUBLIC_ROLE = "PUBLIC"
DERIVED_ROLE_PREFIX = "ONTOS_U_"

KIND_DATABASE = "database"
KIND_SCHEMA = "schema"
KIND_TABLE = "table"
KIND_VIEW = "view"
KIND_ROLE = "role"  # role membership rows: principal = user, securable_name = role
PRIV_MEMBER = "MEMBER"

# Bulk securables: "<scope kind>:<object plural>:<all|future>", e.g. schema:tables:future on db.s.
_PLURALS = ("tables", "views")

_READ = {
    KIND_TABLE: [("table", "SELECT")],
    KIND_SCHEMA: [(f"schema:{p}:{w}", "SELECT") for p in _PLURALS for w in ("all", "future")],
    KIND_DATABASE: [(f"database:{p}:{w}", "SELECT") for p in _PLURALS for w in ("all", "future")],
}
_WRITE_PRIVS = ("INSERT", "UPDATE", "DELETE", "TRUNCATE")
PRIVILEGE_MAP: Dict[str, Dict[str, List[Tuple[str, str]]]] = {
    "read": {**_READ, KIND_VIEW: [("view", "SELECT")]},
    "modify": {
        KIND_TABLE: [("table", p) for p in _WRITE_PRIVS],
        KIND_SCHEMA: [(f"schema:tables:{w}", p) for w in ("all", "future") for p in _WRITE_PRIVS],
        KIND_DATABASE: [(f"database:tables:{w}", p) for w in ("all", "future") for p in _WRITE_PRIVS],
    },
    "ontos:create": {
        KIND_SCHEMA: [("schema", "CREATE TABLE"), ("schema", "CREATE VIEW")],
        KIND_DATABASE: [("database", "CREATE SCHEMA")],
    },
    "use": {
        KIND_TABLE: [("table", "ALL PRIVILEGES")],
        KIND_VIEW: [("view", "ALL PRIVILEGES")],
    },
}


def _kind(name: str) -> str:
    return {1: KIND_DATABASE, 2: KIND_SCHEMA}.get(len(name.split(".")), KIND_TABLE)


def ident(name: str) -> str:
    """``main.sales`` → ``"MAIN"."SALES"`` (how Snowflake stores unquoted names; always safe to quote)."""
    return ".".join('"' + part.upper().replace('"', '""') + '"' for part in name.split("."))


def derived_role(principal: str, target_key: str = "") -> str:
    """One role per (user, target): targets with disjoint scopes never share (or revoke) a membership."""
    seed = f"{target_key}|{odrl.strip_principal_prefix(principal)}"
    return DERIVED_ROLE_PREFIX + hashlib.sha1(seed.encode()).hexdigest()[:10].upper()


def role_for(principal: str, target_key: str = "") -> Tuple[str, Optional[str]]:
    """(role that receives the grants, user to grant the role to — None for groups / PUBLIC)."""
    if principal == EVERYONE:
        return PUBLIC_ROLE, None
    low = principal.lower()
    if low.startswith("group:"):
        return principal.split(":", 1)[1].upper(), None
    user = principal.split(":", 1)[1] if ":" in principal else principal
    return derived_role(principal, target_key), user


def _on_clause(securable_type: str, name: str) -> str:
    if securable_type in (KIND_TABLE, KIND_VIEW, KIND_SCHEMA, KIND_DATABASE):
        return f"{securable_type.upper()} {ident(name)}"
    scope, plural, which = securable_type.split(":")
    bulk = "ALL" if which == "all" else "FUTURE"
    return f"{bulk} {plural.upper()} IN {scope.upper()} {ident(name)}"


class SnowflakeAdapter(TargetAdapter):
    system = SYSTEM
    label = "Snowflake"
    asset_prefix = odrl.SNOWFLAKE_PREFIX
    capabilities = frozenset()  # no Direct apply / live read / ABAC yet
    implied_privileges = ("USAGE",)

    def scope_name(self, grant: uc.UCGrant) -> Optional[str]:
        # A membership in this target's own derived role belongs to this target.
        return None if grant.securable_type == KIND_ROLE else grant.securable_name

    def assume_preexisting(self, grant: uc.UCGrant) -> bool:
        # Only plain USAGE for a group / PUBLIC role is plausibly granted outside Ontos; bulk
        # (ALL / FUTURE) grants and anything on an Ontos-derived role are Ontos-made → revocable.
        return (grant.implied and grant.securable_type in (KIND_DATABASE, KIND_SCHEMA)
                and not grant.principal.startswith(DERIVED_ROLE_PREFIX))

    def build(self, plan: EntitlementPlan, abac: Any, resolve_object_kind: Any = None,
              target: Any = None) -> List[uc.UCGrant]:
        for rule in plan.abac:
            # A mask stands in for a denial, a row filter narrows a grant: dropping either fails open.
            label = rule.source.label() if rule.source else rule.kind
            plan.issue(SEVERITY_ERROR, "abac_unsupported_platform",
                       f"{label}: Snowflake targets can't enforce {rule.kind.replace('_', ' ')}s yet", rule.source,
                       params={"rule": label, "kind": rule.kind})
        key = target.key if target is not None else ""
        connection = (target.connection if target is not None else None) or {}
        views = {str(v).strip().lower() for v in connection.get("views") or []}
        user_name = user_name_mapper(connection)
        acc = uc.GrantAccumulator()
        add = acc.add
        for e in plan.entitlements:
            name = self.native_name(e.securable)
            kind = KIND_VIEW if name in views else _kind(name)
            privileges = PRIVILEGE_MAP.get(e.action, {}).get(kind)
            if not privileges:
                if e.source:
                    plan.gated.append(GatedRule(e.source, GATE_UNSUPPORTED,
                                                f"action '{e.action}' has no Snowflake privilege on a {kind}"))
                continue
            role, user = role_for(e.principal, key)
            src = e.source.to_dict() if e.source else None
            for stype, priv in privileges:
                add(role, stype, name, priv, e.expires_at, False, src)
            parts = name.split(".")
            add(role, KIND_DATABASE, parts[0], "USAGE", e.expires_at, True, src)
            if len(parts) >= 2:
                add(role, KIND_SCHEMA, ".".join(parts[:2]), "USAGE", e.expires_at, True, src)
            else:
                # A database grant reaches tables in every schema: the role needs USAGE on all of them.
                add(role, "database:schemas:all", parts[0], "USAGE", e.expires_at, True, src)
                add(role, "database:schemas:future", parts[0], "USAGE", e.expires_at, True, src)
            if user:
                # Explicit, not implied: Ontos made the derived role, so the membership is revoked with it.
                # The row names the user by their exact Snowflake NAME (the mapping applied now), so the ledger
                # remembers who holds the role: a later mapping change revokes it from that NAME and grants it to
                # the new one, instead of revoking from a user who never had it (#1247 review).
                add(user_name(user), KIND_ROLE, role, PRIV_MEMBER, e.expires_at, False, src)
        self._future_precedence(acc, plan)
        if any(_kind(self.native_name(e.securable)) == KIND_TABLE and self.native_name(e.securable) not in views
               for e in plan.entitlements):
            plan.issue(SEVERITY_INFO, "snowflake_objects_as_tables",
                       "Snowflake objects are granted as tables; list views in the target's connection "
                       "('views') so they are granted ON VIEW", params={})
        return acc.sorted()

    @staticmethod
    def _future_precedence(acc: uc.GrantAccumulator, plan: EntitlementPlan) -> None:
        """Schema-level FUTURE grants override database-level ones for that schema (Snowflake rule):
        repeat each database-level future grant on the schemas that have their own."""
        schema_future = {(n, t.split(":")[1]) for (_, t, n, _) in acc.grants if t.startswith("schema:") and t.endswith(":future")}
        copied = 0
        for g in list(acc.grants.values()):
            if not (g.securable_type.startswith("database:") and g.securable_type.endswith(":future")):
                continue
            plural = g.securable_type.split(":")[1]
            if plural == "schemas":
                continue
            for schema, p in schema_future:
                if p == plural and schema.split(".")[0] == g.securable_name:
                    for s in g.sources or [None]:
                        acc.add(g.principal, f"schema:{plural}:future", schema, g.privilege, g.expires_at, False, s)
                    copied += 1
        if copied:
            plan.issue(SEVERITY_INFO, "snowflake_future_precedence",
                       f"{copied} database-level future grant(s) repeated on schemas with their own future grants "
                       "(Snowflake applies only the schema-level ones there)", params={"count": copied})

    def validate_connection(self, connection: Dict[str, Any]) -> List[str]:
        problems = []
        names = connection.get("user_names")
        if names is not None and not (isinstance(names, dict) and all(
                isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in names.items())):
            problems.append(odrl.Problem("user_names must map each principal to its Snowflake user NAME (text)",
                                         "connection_user_names"))
        if isinstance(names, dict) and not problems:
            # Two keys that differ only in case would silently drop one mapping; two principals on one NAME
            # would grant one user another's memberships (#1247 review). Both are refused.
            folded = [k.lower() for k in names]
            if len(set(folded)) != len(folded):
                problems.append(odrl.Problem("user_names has principals that differ only in case",
                                             "connection_user_names_collide"))
            elif len(set(names.values())) != len(names.values()):
                problems.append(odrl.Problem("user_names maps two principals to the same Snowflake user NAME",
                                             "connection_user_names_collide"))
        case = connection.get("user_name_case")
        if case is not None and str(case).lower() not in USER_NAME_CASES:
            problems.append(odrl.Problem(f"user_name_case must be one of: {', '.join(USER_NAME_CASES)}",
                                         "connection_user_name_case", {"allowed": ", ".join(USER_NAME_CASES)}))
        views = connection.get("views")
        if views is not None and not isinstance(views, list):
            problems.append(odrl.Problem("views must be a list of object names", "connection_views"))
        return problems

    def render_sql(self, diff: uc.GrantDiff, target: Any = None) -> List[str]:
        """Runbook / CI script, fail-safe order: memberships off, revokes, roles, grants, memberships on.

        A membership row names its user by the exact Snowflake NAME it was granted to: rendered as stored, never
        re-mapped, so a revoke always reaches the user who holds the role."""
        user = quote_user_name
        out: List[str] = []
        members_off = [g for g in diff.remove if g.securable_type == KIND_ROLE]
        members_on = [g for g in diff.add if g.securable_type == KIND_ROLE]
        names = sorted({user(g.principal) for g in members_off + members_on})
        if names:
            # One rendered (quoted) name per comment line; control characters can't end a comment.
            out.append("-- Quoted user names are case-sensitive: check each with SHOW USERS LIKE '<name>'"
                       " (map exceptions in the target connection's user_names):")
            out += [f"--   {_comment_safe(n)}" for n in names]
        out += [f"REVOKE ROLE {ident(g.securable_name)} FROM USER {user(g.principal)};" for g in members_off]
        for verb, prep, grants in (("REVOKE", "FROM", diff.remove), ("GRANT", "TO", diff.add)):
            objects = [g for g in grants if g.securable_type != KIND_ROLE]
            if verb == "GRANT":
                derived = sorted({g.principal for g in objects if g.principal.startswith(DERIVED_ROLE_PREFIX)})
                out += [f"CREATE ROLE IF NOT EXISTS {ident(r)};" for r in derived]
            for item in uc.group_for_apply(objects):
                privs = ", ".join(item["privileges"])
                out.append(f"{verb} {privs} ON {_on_clause(item['securable_type'], item['securable_name'])} "
                           f"{prep} ROLE {ident(item['principal'])};")
        out += [f"GRANT ROLE {ident(g.securable_name)} TO USER {user(g.principal)};" for g in members_on]
        return out


USER_NAME_CASES = ("as_is", "upper")


def _comment_safe(text: str) -> str:
    """One line of a SQL ``--`` comment: control characters (line breaks) can't end it."""
    return "".join(c if c.isprintable() else "?" for c in text)


def quote_user_name(name: str) -> str:
    """A Snowflake user NAME as a quoted (case-sensitive) identifier."""
    return '"' + name.replace('"', '""') + '"'


def user_name_mapper(connection: Optional[Dict[str, Any]] = None) -> Callable[[str], str]:
    """``login → exact Snowflake user NAME`` (unquoted) for a target connection; see :func:`user_renderer`."""
    render = user_renderer(connection)
    return lambda login: render(login)[1:-1].replace('""', '"')


def user_renderer(connection: Optional[Dict[str, Any]] = None) -> Callable[[str], str]:
    """``login → quoted Snowflake user NAME`` for a target connection (the map is read once).

    The connection's ``user_names`` entry wins (keys matched case-insensitively); else the login
    as Ontos knows it, upper-cased when ``user_name_case`` is ``upper``. Malformed settings are
    ignored here (``validate_connection`` reports them). See the module docstring for why users
    aren't upper-cased by default; the adapter never shipped with the old upper-casing, so no
    ledger holds memberships rendered that way.
    """
    connection = connection or {}
    raw = connection.get("user_names")
    names = {k.strip().lower(): v for k, v in raw.items()
             if isinstance(k, str) and isinstance(v, str) and v.strip()} if isinstance(raw, dict) else {}
    upper = str(connection.get("user_name_case") or "").lower() == "upper"

    def render(login: str) -> str:
        name = names.get(login.strip().lower())
        if name is None:
            name = login.upper() if upper else login
        return '"' + name.replace('"', '""') + '"'
    return render


def ident_user(login: str, connection: Optional[Dict[str, Any]] = None) -> str:
    """A user's exact Snowflake ``NAME``, quoted (see :func:`user_renderer`)."""
    return user_renderer(connection)(login)
