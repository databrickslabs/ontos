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
Indirect (Git, for the customer's CI) or Manual (runbook). The runbook needs a warehouse:
whoever runs it needs USAGE on that warehouse, besides the grant privileges on the scopes.
"""
from __future__ import annotations

import dataclasses
import hashlib
from typing import Any, Callable, Dict, List, Optional, Tuple

from collections import Counter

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


def _quoted(part: str) -> str:
    """One identifier, upper-cased (how Snowflake stores unquoted names) and quoted: always safe in SQL."""
    return '"' + part.upper().replace('"', '""') + '"'


def ident(name: str) -> str:
    """``main.sales`` → ``"MAIN"."SALES"``."""
    return ".".join(_quoted(part) for part in name.split("."))


def ident_role(name: str) -> str:
    """A role is one identifier, dots included (a group named ``eu.analysts``): never split like :func:`ident`."""
    return _quoted(name)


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
    user = odrl.strip_principal_prefix(principal)  # the same lower-case login derived_role hashes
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
    connection_keys = frozenset({"user_names", "user_name_case", "views"})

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
        # A membership keeps the login as its principal and stores the NAME it was granted to in its spec
        # (uc.MEMBER_NAME_KEY): when the mapping changes, the old NAME's membership is revoked and the new one granted.
        for problem in self.validate_connection(connection):
            # Targets saved before validation existed: report it here, not let a duplicate key win silently.
            plan.issue(SEVERITY_ERROR, problem.code, str(problem), params=problem.params)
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
                # The row keeps the login; the NAME it was granted to is stamped on it in the tail of build.
                add(user, KIND_ROLE, role, PRIV_MEMBER, e.expires_at, False, src)
        self._future_precedence(acc, plan)
        if any(_kind(self.native_name(e.securable)) == KIND_TABLE and self.native_name(e.securable) not in views
               for e in plan.entitlements):
            plan.issue(SEVERITY_INFO, "snowflake_objects_as_tables",
                       "Snowflake objects are granted as tables; list views in the target's connection "
                       "('views') so they are granted ON VIEW", params={})
        grants = acc.sorted()
        user_name = user_name_for(connection)
        for g in grants:
            if g.securable_type == KIND_ROLE:
                g.spec = {uc.MEMBER_NAME_KEY: user_name(g.principal)}
        self._check_names(plan, grants)
        return grants

    def settle(self, grant: uc.UCGrant, target: Any = None) -> uc.UCGrant:
        """A membership carries the NAME it renders to now: ledger rows and releases stored before NAMEs were kept."""
        if grant.securable_type != KIND_ROLE or (grant.spec or {}).get(uc.MEMBER_NAME_KEY):
            return grant
        connection = (target.connection if target is not None else None) or {}
        name = user_name_for(connection)(grant.principal)
        return dataclasses.replace(grant, spec={**(grant.spec or {}), uc.MEMBER_NAME_KEY: name})

    @staticmethod
    def _check_names(plan: EntitlementPlan, grants: List[uc.UCGrant]) -> None:
        """Two logins rendering to one NAME would share one membership: an explicit map value, or an unmapped login."""
        logins: Dict[str, set] = {}
        for g in grants:
            if g.securable_type == KIND_ROLE:
                logins.setdefault(g.spec[uc.MEMBER_NAME_KEY], set()).add(g.principal)
        for name, who in sorted(logins.items()):
            if len(who) > 1:
                plan.issue(SEVERITY_ERROR, "user_name_collision",
                           f"Several principals render to the Snowflake user {name}: {', '.join(sorted(who))}",
                           params={"user": name, "principals": ", ".join(sorted(who))})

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
        problems = super().validate_connection(connection)
        names = connection.get("user_names")
        if names is not None and not (isinstance(names, dict) and all(
                isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in names.items())):
            problems.append(odrl.Problem("user_names must map each principal to its Snowflake user NAME (text)",
                                         "connection_user_names"))
        elif isinstance(names, dict):
            padded = sorted(k for k, v in names.items() if v != v.strip())
            if padded:
                problems.append(odrl.Problem(f"user_names values must not start or end with a space: {', '.join(padded)}",
                                             "connection_user_names_padded", {"principals": ", ".join(padded)}))
            # Two keys that differ only in case would silently drop one mapping; two principals on one NAME
            # would grant one user another's memberships (#1247 review). Both are refused.
            logins = Counter(k.strip().lower() for k in names)
            dup_keys = sorted(k for k, n in logins.items() if n > 1)
            if dup_keys:
                problems.append(odrl.Problem(f"user_names lists principals twice (case-insensitively): {', '.join(dup_keys)}",
                                             "connection_user_names_collide", {"principals": ", ".join(dup_keys)}))
            shared = sorted(v for v, n in Counter(v.strip() for v in names.values()).items() if n > 1)
            if shared:
                problems.append(odrl.Problem(f"user_names maps several principals to one NAME: {', '.join(shared)}",
                                             "connection_user_names_collide", {"principals": ", ".join(shared)}))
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

        A membership is revoked by the NAME it was granted to. On a mapping change (same login and role, new NAME)
        the new NAME is granted first and the old one revoked last: REVOKE ROLE has no IF EXISTS form, so a NAME
        that never existed aborts the script, and only the statements after the revoke are at risk.
        """
        out: List[str] = []
        # Memberships are keyed by the login but revoked and re-granted by the NAME in their spec (see build).
        memberships = [g for g in diff.remove if g.securable_type == KIND_ROLE]
        members_on = [g for g in diff.add if g.securable_type == KIND_ROLE]
        granted = {(g.principal, g.securable_name) for g in members_on}
        renamed = [g for g in memberships if (g.principal, g.securable_name) in granted]
        members_off = [g for g in memberships if (g.principal, g.securable_name) not in granted]
        names = sorted({_quote_user(_member_name(g)) for g in memberships + members_on})
        if names:
            # One rendered (quoted) name per comment line; control characters can't end a comment.
            out.append("-- Quoted user names are case-sensitive: check each with SHOW USERS LIKE '<name>'"
                       " (map exceptions in the target connection's user_names):")
            out += [f"--   {_comment_safe(n)}" for n in names]
        out += [f"REVOKE ROLE {ident_role(g.securable_name)} FROM USER {_quote_user(_member_name(g))};" for g in members_off]
        for verb, prep, grants in (("REVOKE", "FROM", diff.remove), ("GRANT", "TO", diff.add)):
            objects = [g for g in grants if g.securable_type != KIND_ROLE]
            if verb == "GRANT":
                derived = sorted({g.principal for g in objects if g.principal.startswith(DERIVED_ROLE_PREFIX)})
                out += [f"CREATE ROLE IF NOT EXISTS {ident_role(r)};" for r in derived]
            for item in uc.group_for_apply(objects):
                privs = ", ".join(item["privileges"])
                out.append(f"{verb} {privs} ON {_on_clause(item['securable_type'], item['securable_name'])} "
                           f"{prep} ROLE {ident_role(item['principal'])};")
        out += [f"GRANT ROLE {ident_role(g.securable_name)} TO USER {_quote_user(_member_name(g))};" for g in members_on]
        out += [f"REVOKE ROLE {ident_role(g.securable_name)} FROM USER {_quote_user(_member_name(g))};" for g in renamed]
        return out

USER_NAME_CASES = ("as_is", "upper")


def _comment_safe(text: str) -> str:
    """One line of a SQL ``--`` comment: control characters (line breaks) can't end it."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _quote_user(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _member_name(grant: uc.UCGrant) -> str:
    """The NAME a membership was granted to (stamped by build or settle); the login for an unstamped one."""
    return (grant.spec or {}).get(uc.MEMBER_NAME_KEY) or grant.principal


def user_name_for(connection: Optional[Dict[str, Any]] = None) -> Callable[[str], str]:
    """``login → Snowflake user NAME`` (unquoted) for a target connection (the map is read once).

    The connection's ``user_names`` entry wins (keys matched case-insensitively); else the login
    as Ontos knows it, upper-cased when ``user_name_case`` is ``upper``. Malformed settings are
    ignored here (``validate_connection`` reports them). See the module docstring for why users
    aren't upper-cased by default; the adapter never shipped with the old upper-casing, so no
    ledger holds memberships rendered that way.
    """
    connection = connection or {}
    raw = connection.get("user_names")
    names = {k.strip().lower(): v.strip() for k, v in raw.items()
             if isinstance(k, str) and isinstance(v, str) and v.strip()} if isinstance(raw, dict) else {}
    upper = str(connection.get("user_name_case") or "").lower() == "upper"

    def name(login: str) -> str:
        mapped = names.get(login.strip().lower())
        return mapped if mapped is not None else (login.upper() if upper else login)
    return name

