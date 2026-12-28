import json
import os
import re
import signal
import sys
import time
import argparse
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple, Union
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from pyspark.sql import SparkSession

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound


# ============================================================================
# OAuth Token Generation & Database Connection (for Lakebase Postgres)
# ============================================================================

def get_oauth_token(ws_client: WorkspaceClient, instance_name: str) -> Tuple[str, str]:
    """Generate OAuth token for the service principal to access Lakebase Postgres.

    ``instance_name`` is either a provisioned instance name or an autoscale
    endpoint resource name (``projects/…/endpoints/…``).  The correct SDK API
    is chosen automatically.
    """
    if not instance_name or instance_name == 'None' or instance_name == '':
        raise RuntimeError(
            "Lakebase identifier is required but was not provided.\n"
            "This is auto-detected from the Databricks App resources.\n"
            "Ensure your app has a Lakebase database resource configured."
        )

    is_autoscale = instance_name.startswith("projects/")
    print(f"  Generating OAuth token for {'autoscale' if is_autoscale else 'provisioned'} Lakebase: {instance_name}")

    current_user = ws_client.current_user.me().user_name
    print(f"  Service Principal: {current_user}")

    try:
        if is_autoscale:
            cred = ws_client.postgres.generate_database_credential(
                endpoint=instance_name,
            )
        else:
            cred = ws_client.database.generate_database_credential(
                request_id=str(uuid4()),
                instance_names=[instance_name],
            )
    except AttributeError as e:
        raise RuntimeError(
            f"Failed to generate OAuth token: {e}\n"
            "This may indicate that the Databricks SDK version doesn't support database OAuth,\n"
            "or that the workspace client is not properly initialized.\n"
            "Please ensure you're using databricks-sdk >= 0.81.0."
        )

    print(f"  ✓ Successfully generated OAuth token")
    return current_user, cred.token


def build_db_url(
    host: str,
    db: str, 
    port: str, 
    schema: str,
    instance_name: str,
    ws_client: WorkspaceClient
) -> Tuple[str, str]:
    """Build PostgreSQL connection URL using OAuth authentication.
    
    Returns: (connection_url, auth_user)
    """
    
    print(f"  POSTGRES_HOST: {host}")
    print(f"  POSTGRES_DB: {db}")
    print(f"  POSTGRES_PORT: {port}")
    print(f"  POSTGRES_DB_SCHEMA: {schema}")
    print(f"  LAKEBASE_INSTANCE_NAME: {instance_name}")
    print(f"  Authentication: OAuth (Lakebase Postgres)")
    
    # Generate OAuth token
    oauth_user, oauth_token = get_oauth_token(ws_client, instance_name)
    print(f"  Using OAuth user: {oauth_user}")
    
    if not all([host, oauth_user, oauth_token, db]):
        missing = []
        if not host: missing.append("host")
        if not oauth_user: missing.append("oauth_user")
        if not oauth_token: missing.append("oauth_token")
        if not db: missing.append("db")
        raise RuntimeError(f"Missing required Postgres parameters: {', '.join(missing)}")
    
    query = f"?options=-csearch_path%3D{schema}" if schema else ""
    connection_url = f"postgresql+psycopg2://{oauth_user}:****@{host}:{port}/{db}{query}"
    print(f"  Connection URL (token redacted): {connection_url}")
    
    actual_url = f"postgresql+psycopg2://{oauth_user}:{oauth_token}@{host}:{port}/{db}{query}"
    return actual_url, oauth_user


def create_engine_from_params(
    ws_client: WorkspaceClient,
    host: str,
    db: str,
    port: str,
    schema: str,
    instance_name: str
) -> Engine:
    """Create SQLAlchemy engine using OAuth authentication."""
    if not instance_name:
        raise RuntimeError("lakebase_instance_name parameter is required")
    
    url, auth_user = build_db_url(host, db, port, schema, instance_name, ws_client)
    return create_engine(url, pool_pre_ping=True)


# --- Helpers -----------------------------------------------------------------


def slugify_iri(iri: str) -> str:
    last = iri.rstrip('/').split('/')[-1]
    last = last.split('#')[-1]
    return re.sub(r"[^a-z0-9-]", "-", last.lower()).strip('-')


def qualify_uc_name(physical_name: str, default_catalog: Optional[str], default_schema: Optional[str]) -> Optional[str]:
    if not physical_name:
        return None
    parts = physical_name.split(".")
    if len(parts) == 3:
        return physical_name
    if len(parts) == 2 and default_catalog:
        return f"{default_catalog}.{physical_name}"
    if len(parts) == 1 and default_catalog and default_schema:
        return f"{default_catalog}.{default_schema}.{physical_name}"
    return None


@dataclass
class SemanticLink:
    """Semantic link information"""
    iri: str
    label: Optional[str]
    slug: str


@dataclass
class DatasetTagInfo:
    fqn: str
    catalog: str
    schema: str
    table: str
    # Contract metadata
    contract_id: Optional[str]
    contract_name: Optional[str]
    contract_version: Optional[str]
    contract_status: Optional[str]
    # Product metadata
    product_id: Optional[str]
    product_name: Optional[str]
    product_version: Optional[str]
    product_status: Optional[str]
    # Domain metadata: primary domain (prefer contract, fallback to product).
    # With multi-domain assignment the primary feeds the single-value ``data_domain``
    # tag; ``additional_domain_names`` carries the non-primary domains, each emitted as
    # its own numbered tag (``data_domain_1``, ``data_domain_2``, ...) since a UC
    # securable holds one value per tag key. See DomainExportAdapter.uc_tags.
    domain_id: Optional[str]
    domain_name: Optional[str]
    # Semantic links
    semantic_links: List[SemanticLink]
    # Asset metadata (populated when sourced from assets table)
    asset_id: Optional[str] = None
    asset_type_name: Optional[str] = None
    # The asset's maturity level (latest evaluation), for {ASSET.MATURITY} and
    # {ASSET.MATURITY_ORDER}; None when the asset has no level (see read_asset_maturity).
    asset_maturity_name: Optional[str] = None
    asset_maturity_order: Optional[int] = None
    # Additional (non-primary) domain names for the chosen domain source.
    additional_domain_names: List[str] = field(default_factory=list)
    # Internal: the domain is the product's (the contract or asset has none of its own).
    domain_from_product: bool = False
    # The domain names (primary and additional) that are linked to a native UC domain
    # (``data_domains.uc_domain_id`` set). Filled by mark_uc_linked_domains after the merge.
    uc_domain_names: List[str] = field(default_factory=list)
    # Certification levels (ordinals) of the deciding product and contract and of the asset,
    # and the Unity Catalog certification status derived from them (see
    # derive_certification_status); None = no tag.
    product_certification_level: Optional[int] = None
    contract_certification_level: Optional[int] = None
    asset_certification_level: Optional[int] = None
    certification_status: Optional[str] = None


# Shared tables ---------------------------------------------------------------
#
# Several products (or contracts) can use one table, but a UC tag key holds one value.
# The product, and separately the contract, with the best lifecycle status decides
# every product (contract) field of the table, so ``{PRODUCT.STATUS}`` and
# ``{PRODUCT.NAME}`` always describe the same product. Ties are broken by name.

# Precedence on a shared table, 1 wins (PRD "Status values"). A table is only
# ``deprecated`` when every user is deprecated or retired, only ``retired`` when all are.
STATUS_PRECEDENCE: Dict[str, int] = {
    "active": 1,
    "approved": 2,
    "under_review": 3,
    "proposed": 4,
    "sandbox": 5,
    "draft": 6,
    "deprecated": 7,
    "retired": 8,
}


def status_precedence(status: Optional[str]) -> int:
    """Rank of a lifecycle status on a shared table; unknown statuses rank last."""
    return STATUS_PRECEDENCE.get(str(status or "").strip().lower(), len(STATUS_PRECEDENCE) + 1)


def _entity_rank(entity_id: Any, name: Any, status: Any) -> Tuple[int, int, str, str]:
    """Sort key of a product or contract: present first, then status, name and id."""
    present = bool(entity_id or name)
    return (0 if present else 1, status_precedence(status), str(name or ""), str(entity_id or ""))


def _product_rank(d: DatasetTagInfo) -> Tuple[int, int, str, str]:
    return _entity_rank(d.product_id, d.product_name, d.product_status)


def _contract_rank(d: DatasetTagInfo) -> Tuple[int, int, str, str]:
    return _entity_rank(d.contract_id, d.contract_name, d.contract_status)


def _keep_deciding(obj: Dict[str, Any], candidate: Dict[str, Any], entity: str) -> None:
    """Take ``candidate``'s ``<entity>_*`` fields when its product/contract ranks first."""
    def rank(fields: Dict[str, Any]) -> Tuple[int, int, str, str]:
        return _entity_rank(
            fields.get(f"{entity}_id"), fields.get(f"{entity}_name"),
            fields.get(f"{entity}_status"),
        )

    if rank(candidate) < rank(obj):
        obj.update(candidate)


def _level(value: Any) -> Optional[int]:
    """A certification level ordinal from a row value; None when absent or not a number."""
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def certification_expired(expires_at: Any, now: datetime) -> bool:
    """Whether a certification expiry is at or before ``now``.

    None never expires. A naive timestamp is UTC (as in the app). A value that isn't a
    timestamp counts as expired: the job does not publish a trust signal it can't check.
    """
    if expires_at is None:
        return False
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.fromisoformat(expires_at.strip().replace("Z", "+00:00"))
        except ValueError:
            return True
    if not isinstance(expires_at, datetime):
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= now


def certification_level(data: Dict[str, Any], entity: str, now: datetime) -> Optional[int]:
    """The effective certification level of a product, contract or asset in a reader row.

    As in the app: ``max(own, inherited)`` (``<entity>_certification_level`` and
    ``<entity>_inherited_certification_level``), and none when
    ``<entity>_certification_expires_at`` is at or before ``now`` (the run's start), as
    the maturity gate counts an expired certification.
    """
    if certification_expired(data.get(f"{entity}_certification_expires_at"), now):
        return None
    levels = [level for level in (_level(data.get(f"{entity}_certification_level")),
                                  _level(data.get(f"{entity}_inherited_certification_level")))
              if level is not None]
    return max(levels) if levels else None


def _product_fields(r: Dict[str, Any]) -> Dict[str, Any]:
    """Every ``product_*`` column of a reader row, so the product's domains follow it."""
    fields = {k: v for k, v in r.items() if k.startswith("product_")}
    fields["product_name"] = r.get("product_name") or r.get("product_name_from_contract")
    return fields


def _contract_fields(r: Dict[str, Any]) -> Dict[str, Any]:
    """Every ``contract_*`` column of a reader row."""
    return {k: v for k, v in r.items() if k.startswith("contract_")}


def read_contracts_and_links(engine: Engine, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    sql = (
        """
        SELECT c.id AS contract_id,
               c.name AS contract_name,
               c.version AS contract_version,
               c.status AS contract_status,
               c.certification_level AS contract_certification_level,
               c.certification_expires_at AS contract_certification_expires_at,
               c.inherited_certification_level AS contract_inherited_certification_level,
               c.data_product AS product_name_from_contract,
               o.id   AS object_id,
               o.name AS schema_name,
               o.physical_name,
               el.iri AS schema_semantic_iri,
               el.label AS schema_semantic_label,
               d.id AS domain_id,
               d.name AS domain_name,
               (SELECT array_agg(dd.name ORDER BY dd.name)
                  FROM entity_domain_associations eda2
                  JOIN data_domains dd ON dd.id = eda2.domain_id
                 WHERE eda2.entity_type = 'data_contract'
                   AND eda2.entity_id = c.id
                   AND eda2.is_primary = FALSE) AS contract_additional_domains,
               p.id AS product_id,
               p.name AS product_name,
               p.version AS product_version,
               p.status AS product_status,
               p.certification_level AS product_certification_level,
               p.certification_expires_at AS product_certification_expires_at,
               p.inherited_certification_level AS product_inherited_certification_level,
               pd.name AS product_domain,
               (SELECT array_agg(dd.name ORDER BY dd.name)
                  FROM entity_domain_associations eda3
                  JOIN data_domains dd ON dd.id = eda3.domain_id
                 WHERE eda3.entity_type = 'data_product'
                   AND eda3.entity_id = p.id
                   AND eda3.is_primary = FALSE) AS product_additional_domains
        FROM data_contracts c
        JOIN data_contract_schema_objects o ON o.contract_id = c.id
        LEFT JOIN entity_semantic_links el
          ON el.entity_type = 'data_contract_schema'
         AND el.entity_id = c.id || '#' || o.name
        LEFT JOIN entity_domain_associations eda
          ON eda.entity_type = 'data_contract'
         AND eda.entity_id = c.id
         AND eda.is_primary = TRUE
        LEFT JOIN data_domains d ON d.id = eda.domain_id
        LEFT JOIN data_product_output_ports op ON op.contract_id = c.id AND op.asset_identifier = o.physical_name
        LEFT JOIN data_products p ON op.product_id = p.id
        LEFT JOIN entity_domain_associations pda
          ON pda.entity_type = 'data_product'
         AND pda.entity_id = p.id
         AND pda.is_primary = TRUE
        LEFT JOIN data_domains pd ON pd.id = pda.domain_id
        """
        + " ORDER BY c.id, o.id, p.id, el.iri"
        + (" LIMIT :limit" if limit else "")
    )
    params = {"limit": int(limit)} if limit else {}
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    return rows


def build_dataset_tag_infos(rows: List[Dict[str, Any]], default_catalog: Optional[str],
                            default_schema: Optional[str],
                            now: Optional[datetime] = None) -> List[DatasetTagInfo]:
    """``now``: the run's start; a certification that expired by then is not one."""
    now = now or datetime.now(timezone.utc)
    # Aggregate data per object (multiple rows per object due to semantic links)
    by_object: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        key = r["object_id"]
        obj = by_object.setdefault(
            key,
            {
                "physical_name": r.get("physical_name"),
                "contract_id": r.get("contract_id"),
                "contract_name": r.get("contract_name"),
                "contract_version": r.get("contract_version"),
                "contract_status": r.get("contract_status"),
                "contract_certification_level": r.get("contract_certification_level"),
                "contract_certification_expires_at": r.get("contract_certification_expires_at"),
                "contract_inherited_certification_level":
                    r.get("contract_inherited_certification_level"),
                "product_id": r.get("product_id"),
                "product_name": r.get("product_name") or r.get("product_name_from_contract"),
                "product_version": r.get("product_version"),
                "product_status": r.get("product_status"),
                "product_certification_level": r.get("product_certification_level"),
                "product_certification_expires_at": r.get("product_certification_expires_at"),
                "product_inherited_certification_level":
                    r.get("product_inherited_certification_level"),
                "domain_id": r.get("domain_id"),
                "domain_name": r.get("domain_name"),
                "contract_additional_domains": r.get("contract_additional_domains") or [],
                "product_domain": r.get("product_domain"),
                "product_additional_domains": r.get("product_additional_domains") or [],
                "semantic_links": [],
            },
        )
        # One row per product publishing this object: keep the deciding one, whatever
        # the row order.
        _keep_deciding(obj, _product_fields(r), "product")

        # Add semantic link if present
        iri = r.get("schema_semantic_iri")
        if iri:
            label = r.get("schema_semantic_label")
            slug = slugify_iri(str(iri))
            # Avoid duplicates
            if not any(link["iri"] == iri for link in obj["semantic_links"]):
                obj["semantic_links"].append({
                    "iri": str(iri),
                    "label": str(label) if label else None,
                    "slug": slug
                })

    out: List[DatasetTagInfo] = []
    for _obj_id, data in by_object.items():
        qualified = qualify_uc_name(str(data.get("physical_name") or ""), default_catalog, default_schema)
        if not qualified:
            continue
        parts = qualified.split(".")
        if len(parts) != 3:
            continue
        cat, sch, tbl = parts

        # Prefer contract domain, fallback to product domain. Additional (non-primary)
        # domains follow whichever source supplied the primary domain.
        domain_id = data.get("domain_id")
        domain_name = data.get("domain_name")
        additional_domains = list(data.get("contract_additional_domains") or [])
        domain_from_product = not domain_name and bool(data.get("product_domain"))
        if domain_from_product:
            domain_name = data.get("product_domain")
            additional_domains = list(data.get("product_additional_domains") or [])

        semantic_links = [
            SemanticLink(iri=link["iri"], label=link["label"], slug=link["slug"])
            for link in data["semantic_links"]
        ]

        out.append(
            DatasetTagInfo(
                fqn=qualified,
                catalog=cat,
                schema=sch,
                table=tbl,
                contract_id=str(data.get("contract_id") or "") or None,
                contract_name=str(data.get("contract_name") or "") or None,
                contract_version=str(data.get("contract_version") or "") or None,
                contract_status=str(data.get("contract_status") or "") or None,
                product_id=str(data.get("product_id") or "") or None,
                product_name=str(data.get("product_name") or "") or None,
                product_version=str(data.get("product_version") or "") or None,
                product_status=str(data.get("product_status") or "") or None,
                domain_id=str(domain_id) if domain_id else None,
                domain_name=str(domain_name) if domain_name else None,
                semantic_links=semantic_links,
                additional_domain_names=[str(n) for n in additional_domains if n],
                domain_from_product=domain_from_product,
                product_certification_level=certification_level(data, "product", now),
                contract_certification_level=certification_level(data, "contract", now),
            )
        )
    return out


def read_assets_and_links(engine: Engine, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Read UC-taggable assets (Table, View, Metric View) with their links.

    Each row carries the asset's domain, contract, product and semantic link metadata.

    The type names mirror PHYSICAL_TABLE_ASSET_TYPES in src/models/assets.py, written out as
    literals because this job runs without the app package. Metric views get the tag DDL views
    get today; ALTER VIEW for both is phase 4 of the UC semantic view lifecycle PRD.
    """
    sql = (
        """
        SELECT a.id::text    AS asset_id,
               a.name        AS asset_name,
               a.location    AS physical_name,
               at.name       AS asset_type_name,
               d.id          AS domain_id,
               d.name        AS domain_name,
               (SELECT array_agg(dd.name ORDER BY dd.name)
                  FROM entity_domain_associations eda2
                  JOIN data_domains dd ON dd.id = eda2.domain_id
                 WHERE eda2.entity_type = 'asset'
                   AND eda2.entity_id = a.id::text
                   AND eda2.is_primary = FALSE) AS asset_additional_domains,
               er.target_id  AS contract_id,
               c.name        AS contract_name,
               c.version     AS contract_version,
               c.status      AS contract_status,
               c.certification_level AS contract_certification_level,
               c.certification_expires_at AS contract_certification_expires_at,
               c.inherited_certification_level AS contract_inherited_certification_level,
               a.certification_level AS asset_certification_level,
               a.certification_expires_at AS asset_certification_expires_at,
               a.inherited_certification_level AS asset_inherited_certification_level,
               p.id          AS product_id,
               p.name        AS product_name,
               p.version     AS product_version,
               p.status      AS product_status,
               p.certification_level AS product_certification_level,
               p.certification_expires_at AS product_certification_expires_at,
               p.inherited_certification_level AS product_inherited_certification_level,
               pd.name       AS product_domain,
               (SELECT array_agg(dd.name ORDER BY dd.name)
                  FROM entity_domain_associations eda3
                  JOIN data_domains dd ON dd.id = eda3.domain_id
                 WHERE eda3.entity_type = 'data_product'
                   AND eda3.entity_id = p.id
                   AND eda3.is_primary = FALSE) AS product_additional_domains,
               esl.iri       AS asset_semantic_iri,
               esl.label     AS asset_semantic_label
        FROM assets a
        JOIN asset_types at ON a.asset_type_id = at.id
        LEFT JOIN entity_domain_associations ada
          ON ada.entity_type = 'asset'
         AND ada.entity_id = a.id::text
         AND ada.is_primary = TRUE
        LEFT JOIN data_domains d ON d.id = ada.domain_id
        LEFT JOIN entity_relationships er
          ON er.source_id = a.id::text
         AND er.source_type IN ('Table', 'View', 'MetricView', 'Metric View')
         AND er.target_type = 'DataContract'
         AND er.relationship_type = 'implementsContract'
        LEFT JOIN data_contracts c ON er.target_id = c.id
        LEFT JOIN data_product_output_ports op
          ON op.contract_id = c.id
         AND op.asset_identifier = a.location
        LEFT JOIN data_products p ON op.product_id = p.id
        LEFT JOIN entity_domain_associations pda
          ON pda.entity_type = 'data_product'
         AND pda.entity_id = p.id
         AND pda.is_primary = TRUE
        LEFT JOIN data_domains pd ON pd.id = pda.domain_id
        LEFT JOIN entity_semantic_links esl
          ON esl.entity_id = a.id::text
         AND esl.entity_type = 'asset'
        WHERE at.name IN ('Table', 'View', 'Metric View')
          AND a.status = 'active'
          AND a.location IS NOT NULL
        """
        + " ORDER BY a.id, er.target_id, p.id, esl.iri"
        + (" LIMIT :limit" if limit else "")
    )
    params = {"limit": int(limit)} if limit else {}
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    return rows


def build_asset_tag_infos(rows: List[Dict[str, Any]], default_catalog: Optional[str],
                          default_schema: Optional[str],
                          now: Optional[datetime] = None) -> List[DatasetTagInfo]:
    """Convert asset query rows into DatasetTagInfo objects, aggregating semantic links.

    ``now``: the run's start; a certification that expired by then is not one.
    """
    now = now or datetime.now(timezone.utc)
    by_asset: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        key = r["asset_id"]
        obj = by_asset.setdefault(
            key,
            {
                "asset_id": r.get("asset_id"),
                "asset_type_name": r.get("asset_type_name"),
                "physical_name": r.get("physical_name"),
                "contract_id": r.get("contract_id"),
                "contract_name": r.get("contract_name"),
                "contract_version": r.get("contract_version"),
                "contract_status": r.get("contract_status"),
                "contract_certification_level": r.get("contract_certification_level"),
                "contract_certification_expires_at": r.get("contract_certification_expires_at"),
                "contract_inherited_certification_level":
                    r.get("contract_inherited_certification_level"),
                "asset_certification_level": r.get("asset_certification_level"),
                "asset_certification_expires_at": r.get("asset_certification_expires_at"),
                "asset_inherited_certification_level":
                    r.get("asset_inherited_certification_level"),
                "product_id": r.get("product_id"),
                "product_name": r.get("product_name"),
                "product_version": r.get("product_version"),
                "product_status": r.get("product_status"),
                "product_certification_level": r.get("product_certification_level"),
                "product_certification_expires_at": r.get("product_certification_expires_at"),
                "product_inherited_certification_level":
                    r.get("product_inherited_certification_level"),
                "domain_id": r.get("domain_id"),
                "domain_name": r.get("domain_name"),
                "asset_additional_domains": r.get("asset_additional_domains") or [],
                "product_domain": r.get("product_domain"),
                "product_additional_domains": r.get("product_additional_domains") or [],
                "semantic_links": [],
            },
        )
        # One row per implemented contract and product: keep the deciding ones.
        _keep_deciding(obj, _contract_fields(r), "contract")
        _keep_deciding(obj, _product_fields(r), "product")

        iri = r.get("asset_semantic_iri")
        if iri:
            label = r.get("asset_semantic_label")
            slug = slugify_iri(str(iri))
            if not any(link["iri"] == iri for link in obj["semantic_links"]):
                obj["semantic_links"].append({
                    "iri": str(iri),
                    "label": str(label) if label else None,
                    "slug": slug,
                })

    out: List[DatasetTagInfo] = []
    for _asset_id, data in by_asset.items():
        qualified = qualify_uc_name(str(data.get("physical_name") or ""), default_catalog, default_schema)
        if not qualified:
            continue
        parts = qualified.split(".")
        if len(parts) != 3:
            continue
        cat, sch, tbl = parts

        domain_id = data.get("domain_id")
        domain_name = data.get("domain_name")
        additional_domains = list(data.get("asset_additional_domains") or [])
        domain_from_product = not domain_name and bool(data.get("product_domain"))
        if domain_from_product:
            domain_name = data.get("product_domain")
            additional_domains = list(data.get("product_additional_domains") or [])

        semantic_links = [
            SemanticLink(iri=link["iri"], label=link["label"], slug=link["slug"])
            for link in data["semantic_links"]
        ]

        out.append(
            DatasetTagInfo(
                fqn=qualified,
                catalog=cat,
                schema=sch,
                table=tbl,
                contract_id=str(data.get("contract_id") or "") or None,
                contract_name=str(data.get("contract_name") or "") or None,
                contract_version=str(data.get("contract_version") or "") or None,
                contract_status=str(data.get("contract_status") or "") or None,
                product_id=str(data.get("product_id") or "") or None,
                product_name=str(data.get("product_name") or "") or None,
                product_version=str(data.get("product_version") or "") or None,
                product_status=str(data.get("product_status") or "") or None,
                domain_id=str(domain_id) if domain_id else None,
                domain_name=str(domain_name) if domain_name else None,
                semantic_links=semantic_links,
                asset_id=str(data.get("asset_id") or "") or None,
                asset_type_name=str(data.get("asset_type_name") or "") or None,
                additional_domain_names=[str(n) for n in additional_domains if n],
                domain_from_product=domain_from_product,
                product_certification_level=certification_level(data, "product", now),
                contract_certification_level=certification_level(data, "contract", now),
                asset_certification_level=certification_level(data, "asset", now),
            )
        )
    return out


# Asset maturity -------------------------------------------------------------
#
# {ASSET.MATURITY} (level name) and {ASSET.MATURITY_ORDER} (level order) come from the
# latest maturity evaluation of a table or view asset (``maturity_snapshots`` rows with
# entity type ``Asset``), named after the current ``Asset`` level of that order: a
# renamed level is published under its new name, and a level that no longer exists
# isn't published. The job reads levels, it doesn't evaluate them: the app evaluates
# an asset when it changes, when its page is opened, and on demand.
#
# Only table-level tags: the maturity entries are left out of the schema and catalog
# aggregation (a schema has no maturity of its own).

MATURITY_VARIABLES = ("{ASSET.MATURITY}", "{ASSET.MATURITY_ORDER}")
# {ASSET.MATURITY_AT_LEAST:<order>} publishes "true" when the asset's level number is at
# least <order>, and "false" when it has no level. The order is part of the variable, so
# any threshold works without a code change (e.g. agent_readable = ...AT_LEAST:1).
MATURITY_AT_LEAST_PREFIX = "{ASSET.MATURITY_AT_LEAST:"
_MATURITY_AT_LEAST_RE = re.compile(r"\{ASSET\.MATURITY_AT_LEAST:(\d+)\}")
# A deliberate subset of MATURITY_ASSET_TYPES in src/controller/entity_dict_builder.py
# (this job runs without the app package): metric views get no maturity tag.
MATURITY_ASSET_TYPES = ("Table", "View")

# Why an asset gets no maturity tag; counted in the run output.
MATURITY_SKIP_NO_UC_NAME = "no Unity Catalog table name (catalog.schema.table)"
MATURITY_SKIP_ASSET_TYPE = "maturity levels apply to table and view assets only"
MATURITY_SKIP_NO_LEVEL = "no maturity level (not evaluated yet, or no level reached)"
MATURITY_SKIP_REASONS = (
    MATURITY_SKIP_NO_UC_NAME, MATURITY_SKIP_ASSET_TYPE, MATURITY_SKIP_NO_LEVEL,
)


def uses_asset_maturity(config: Dict[str, Any]) -> bool:
    """True when a tag_sync_configs entry formats a maturity variable."""
    formats = f"{config.get('tag_key_format') or ''}{config.get('tag_value_format') or ''}"
    return any(v in formats for v in MATURITY_VARIABLES) or MATURITY_AT_LEAST_PREFIX in formats


def maturity_configured(tag_sync_configs: List[Dict[str, Any]]) -> bool:
    """True when an enabled asset entry uses a maturity variable (see uses_asset_maturity)."""
    return any(
        c.get("entity_type") == "asset" and c.get("enabled", True) and uses_asset_maturity(c)
        for c in tag_sync_configs
    )


def _asset_key(asset_id: Any) -> str:
    # Postgres renders a uuid with hyphens; compare ids in one form whatever the source.
    return str(asset_id or "").replace("-", "").lower()


def read_asset_maturity(engine: Engine) -> Dict[str, Tuple[str, int]]:
    """Latest maturity level of every evaluated asset: asset key -> (name, order).

    Assets whose latest evaluation reached no level, or reached a level that no longer
    exists, are absent. Errors are raised: publishing without the levels would remove
    the maturity tags this job delivered before.
    """
    sql = """
        SELECT s.entity_id AS asset_id, ml.name AS level_name,
               s.achieved_level_order AS level_order
        FROM (
            SELECT entity_id, achieved_level_order,
                   ROW_NUMBER() OVER (
                       PARTITION BY entity_id ORDER BY evaluated_at DESC, id DESC
                   ) AS rn
            FROM maturity_snapshots
            WHERE entity_type = 'Asset'
        ) s
        JOIN maturity_levels ml
          ON ml.entity_type = 'Asset'
         AND ml.level_order = s.achieved_level_order
        WHERE s.rn = 1
    """
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql))]
    return {
        _asset_key(r["asset_id"]): (str(r["level_name"]), int(r["level_order"]))
        for r in rows
        if r.get("level_name") and r.get("level_order") is not None
    }


def attach_asset_maturity(
    asset_rows: List[Dict[str, Any]],
    asset_datasets: List[DatasetTagInfo],
    maturity: Dict[str, Tuple[str, int]],
) -> Dict[str, List[str]]:
    """Set the maturity fields on the asset datasets; return the skipped ones by reason.

    ``asset_rows`` are the rows of read_assets_and_links: an asset with no dataset in
    ``asset_datasets`` had no ``catalog.schema.table`` name. Skips name the asset id,
    or the table when there is one.
    """
    skipped: Dict[str, List[str]] = {reason: [] for reason in MATURITY_SKIP_REASONS}
    by_id = {_asset_key(d.asset_id): d for d in asset_datasets if d.asset_id}
    seen: set = set()
    for r in asset_rows:
        key = _asset_key(r.get("asset_id"))
        if not key or key in seen:
            continue
        seen.add(key)
        d = by_id.get(key)
        if d is None:
            skipped[MATURITY_SKIP_NO_UC_NAME].append(f"asset {r.get('asset_id')}")
            continue
        if d.asset_type_name not in MATURITY_ASSET_TYPES:
            skipped[MATURITY_SKIP_ASSET_TYPE].append(d.fqn)
            continue
        level = maturity.get(key)
        if level is None:
            skipped[MATURITY_SKIP_NO_LEVEL].append(d.fqn)
            continue
        d.asset_maturity_name, d.asset_maturity_order = level
    return skipped


def report_maturity_skips(skipped: Dict[str, List[str]], tagged: int,
                          verbose: bool = False) -> int:
    """Print the asset maturity counts; return how many assets were skipped."""
    total = sum(len(items) for items in skipped.values())
    print(f"  Asset maturity: {tagged} asset(s) with a level, {total} skipped")
    for reason in MATURITY_SKIP_REASONS:
        items = skipped.get(reason) or []
        if not items:
            continue
        print(f"    - {len(items)} skipped: {reason}")
        if verbose:
            for item in items:
                print(f"        {item}")
    return total


def read_output_ports_without_contract(
    engine: Engine, limit: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Read output ports that name a table without a contract, with their product.

    Ports with a contract are reached through ``read_contracts_and_links``. Every product
    status is read: a deprecated or retired product still tags its tables.
    """
    sql = (
        """
        SELECT op.id AS port_id,
               op.asset_identifier AS physical_name,
               p.id AS product_id,
               p.name AS product_name,
               p.version AS product_version,
               p.status AS product_status,
               p.certification_level AS product_certification_level,
               p.certification_expires_at AS product_certification_expires_at,
               p.inherited_certification_level AS product_inherited_certification_level,
               pd.name AS product_domain,
               (SELECT array_agg(dd.name ORDER BY dd.name)
                  FROM entity_domain_associations eda3
                  JOIN data_domains dd ON dd.id = eda3.domain_id
                 WHERE eda3.entity_type = 'data_product'
                   AND eda3.entity_id = p.id
                   AND eda3.is_primary = FALSE) AS product_additional_domains
        FROM data_product_output_ports op
        JOIN data_products p ON p.id = op.product_id
        LEFT JOIN entity_domain_associations pda
          ON pda.entity_type = 'data_product'
         AND pda.entity_id = p.id
         AND pda.is_primary = TRUE
        LEFT JOIN data_domains pd ON pd.id = pda.domain_id
        WHERE (op.contract_id IS NULL OR op.contract_id = '')
          AND op.asset_identifier IS NOT NULL
          AND (op.asset_type IS NULL OR op.asset_type = ''
               OR LOWER(op.asset_type) IN ('table', 'view'))
        ORDER BY op.asset_identifier, p.name, p.id, op.id
        """
        + (" LIMIT :limit" if limit else "")
    )
    params = {"limit": int(limit)} if limit else {}
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    return rows


def build_output_port_tag_infos(
    rows: List[Dict[str, Any]], default_catalog: Optional[str], default_schema: Optional[str],
    now: Optional[datetime] = None,
) -> List[DatasetTagInfo]:
    """One DatasetTagInfo per output port row; ``merge_dataset_tag_infos`` combines them.

    ``now``: the run's start; a certification that expired by then is not one.
    """
    now = now or datetime.now(timezone.utc)
    out: List[DatasetTagInfo] = []
    for r in rows:
        qualified = qualify_uc_name(str(r.get("physical_name") or ""), default_catalog,
                                    default_schema)
        if not qualified or len(qualified.split(".")) != 3:
            continue
        cat, sch, tbl = qualified.split(".")
        out.append(
            DatasetTagInfo(
                fqn=qualified, catalog=cat, schema=sch, table=tbl,
                contract_id=None, contract_name=None,
                contract_version=None, contract_status=None,
                product_id=str(r.get("product_id") or "") or None,
                product_name=str(r.get("product_name") or "") or None,
                product_version=str(r.get("product_version") or "") or None,
                product_status=str(r.get("product_status") or "") or None,
                domain_id=None,
                domain_name=str(r.get("product_domain") or "") or None,
                semantic_links=[],
                additional_domain_names=[
                    str(n) for n in (r.get("product_additional_domains") or []) if n
                ],
                domain_from_product=True,
                product_certification_level=certification_level(r, "product", now),
            )
        )
    return out


# Direct physical links ---------------------------------------------------------
#
# Concepts can be linked straight to Unity Catalog objects (``entity_type`` =
# ``uc_catalog`` | ``uc_schema`` | ``uc_table`` | ``uc_column``) without a contract or
# asset wrapper. ``entity_id`` is the UC fully-qualified name.

DIRECT_UC_ENTITY_TYPES = ("uc_catalog", "uc_schema", "uc_table", "uc_column")


@dataclass
class ColumnTagInfo:
    """Semantic links attached directly to one UC column."""
    table_fqn: str
    column: str
    semantic_links: List[SemanticLink] = field(default_factory=list)

    @property
    def fqn(self) -> str:
        return f"{self.table_fqn}.{self.column}"


@dataclass
class DirectLinkInfos:
    """Result of converting direct UC link rows, grouped by UC object level."""
    tables: List[DatasetTagInfo] = field(default_factory=list)
    columns: List[ColumnTagInfo] = field(default_factory=list)
    # fqn ("catalog.schema" / "catalog") -> semantic links
    schemas: Dict[str, List[SemanticLink]] = field(default_factory=dict)
    catalogs: Dict[str, List[SemanticLink]] = field(default_factory=dict)


def read_direct_uc_links(engine: Engine, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Read semantic links attached directly to UC catalogs, schemas, tables and columns."""
    sql = (
        """
        SELECT esl.entity_type AS entity_type,
               esl.entity_id   AS entity_id,
               esl.iri         AS iri,
               esl.label       AS label
        FROM entity_semantic_links esl
        WHERE esl.entity_type IN ('uc_catalog', 'uc_schema', 'uc_table', 'uc_column')
        ORDER BY esl.entity_type, esl.entity_id, esl.iri
        """
        + (" LIMIT :limit" if limit else "")
    )
    params = {"limit": int(limit)} if limit else {}
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    return rows


def _normalize_uc_name(name: Any) -> str:
    # UC object names are case-insensitive and stored lower-case; normalizing keeps two
    # spellings of one table from becoming two reconcile targets (which would flap).
    return ".".join(p.strip().strip("`") for p in str(name or "").strip().split(".")).lower()


def _add_link(links: List[SemanticLink], iri: Any, label: Any) -> None:
    if not iri:
        return
    iri = str(iri)
    if any(link.iri == iri for link in links):
        return
    links.append(SemanticLink(iri=iri, label=str(label) if label else None, slug=slugify_iri(iri)))


def build_direct_link_infos(
    rows: List[Dict[str, Any]], default_catalog: Optional[str], default_schema: Optional[str]
) -> DirectLinkInfos:
    """Convert direct UC link rows into table datasets, column links and parent-level links.

    Rows whose ``entity_id`` cannot be resolved to a fully-qualified UC name are skipped.
    """
    tables: Dict[str, DatasetTagInfo] = {}
    columns: Dict[Tuple[str, str], ColumnTagInfo] = {}
    out = DirectLinkInfos()
    catalog_default = default_catalog.lower() if default_catalog else None
    schema_default = default_schema.lower() if default_schema else None

    for r in rows:
        etype = r.get("entity_type")
        name = _normalize_uc_name(r.get("entity_id"))
        if not name:
            continue
        iri, label = r.get("iri"), r.get("label")

        if etype == "uc_catalog":
            if "." in name:
                continue
            _add_link(out.catalogs.setdefault(name, []), iri, label)
        elif etype == "uc_schema":
            if len(name.split(".")) == 1 and default_catalog:
                name = f"{default_catalog.lower()}.{name}"
            if len(name.split(".")) != 2:
                continue
            _add_link(out.schemas.setdefault(name, []), iri, label)
        elif etype == "uc_table":
            qualified = qualify_uc_name(name, catalog_default, schema_default)
            if not qualified or len(qualified.split(".")) != 3:
                continue
            ds = tables.get(qualified)
            if ds is None:
                cat, sch, tbl = qualified.split(".")
                ds = tables[qualified] = DatasetTagInfo(
                    fqn=qualified, catalog=cat, schema=sch, table=tbl,
                    contract_id=None, contract_name=None,
                    contract_version=None, contract_status=None,
                    product_id=None, product_name=None, product_version=None, product_status=None,
                    domain_id=None, domain_name=None, semantic_links=[],
                )
            _add_link(ds.semantic_links, iri, label)
        elif etype == "uc_column":
            table_part, _, column = name.rpartition(".")
            qualified = qualify_uc_name(table_part, catalog_default, schema_default)
            if not qualified or not column or len(qualified.split(".")) != 3:
                continue
            col = columns.setdefault(
                (qualified, column), ColumnTagInfo(table_fqn=qualified, column=column)
            )
            _add_link(col.semantic_links, iri, label)

    out.tables = list(tables.values())
    out.columns = list(columns.values())
    return out


def build_desired_for_links(
    links: List[SemanticLink], tag_sync_configs: List[Dict[str, Any]]
) -> Dict[str, Optional[str]]:
    """Build desired ``semantic_assignment`` tags for an object that only has semantic links.

    Used for columns and for directly-linked schemas/catalogs, where contract, product,
    domain and asset metadata do not exist. Uses the same key/value formatting as tables.
    """
    desired: Dict[str, Optional[str]] = {}
    for config in tag_sync_configs:
        if config.get("entity_type") != "semantic_assignment" or not config.get("enabled", True):
            continue
        for link in links:
            variables = {"LINK.IRI": link.iri, "LINK.LABEL": link.label, "LINK.SLUG": link.slug}
            key = format_tag_string(config.get("tag_key_format", ""), variables)
            value = format_tag_string(config.get("tag_value_format", ""), variables)
            if key and value:
                desired[sanitize_tag_key(key)] = value
    return desired



def merge_dataset_tag_infos(
    contract_datasets: List[DatasetTagInfo],
    asset_datasets: List[DatasetTagInfo],
    direct_datasets: Optional[List[DatasetTagInfo]] = None,
) -> List[DatasetTagInfo]:
    """Merge contract-, asset- and direct-link DatasetTagInfo lists, deduplicating by FQN.

    When both sources provide an entry for the same FQN, fields from the richer
    source win per-field, and semantic links are unioned. The product fields come
    from the deciding product and the contract fields from the deciding contract
    (see *Shared tables*), whatever the input order. A domain a contract or asset owns
    wins; else the domain is the deciding product's.
    """
    by_fqn: Dict[str, DatasetTagInfo] = {}
    deciding_product: Dict[str, DatasetTagInfo] = {}
    deciding_contract: Dict[str, DatasetTagInfo] = {}
    owned_domain: Dict[str, Tuple[Optional[str], str, List[str]]] = {}
    sources = (list(contract_datasets), list(asset_datasets), list(direct_datasets or []))

    # UC names are case-insensitive: key (and parent aggregation) on lower case so the
    # same table reached through differently-cased sources is reconciled once.
    for d in sources[0] + sources[1] + sources[2]:
        d.fqn, d.catalog, d.schema, d.table = (
            d.fqn.lower(), d.catalog.lower(), d.schema.lower(), d.table.lower()
        )

    # Contracts first, so their fields win when another source has the same FQN; within
    # a source, the deciding contract (then product) first, so the domain doesn't depend
    # on the row order either.
    ordered = sorted(
        ((rank, d) for rank, datasets in enumerate(sources) for d in datasets),
        key=lambda item: (item[0], _contract_rank(item[1]), _product_rank(item[1])),
    )
    for _source_rank, d in ordered:
        best = deciding_product.get(d.fqn)
        if best is None or _product_rank(d) < _product_rank(best):
            deciding_product[d.fqn] = d
        best = deciding_contract.get(d.fqn)
        if best is None or _contract_rank(d) < _contract_rank(best):
            deciding_contract[d.fqn] = d

        # Domain: a primary and its additional domains belong to the SAME source.
        # - no owned primary yet  -> adopt d's primary + its additionals.
        # - both sources share the same primary -> union the additionals (both are
        #   legitimate additional domains for this FQN).
        # - primaries differ -> keep the first; do NOT attach d's additionals to a
        #   different source's primary.
        if d.domain_name and not d.domain_from_product:
            seen = owned_domain.get(d.fqn)
            if seen is None:
                owned_domain[d.fqn] = (d.domain_id, d.domain_name, list(d.additional_domain_names))
            elif d.domain_name == seen[1]:
                seen[2].extend(n for n in d.additional_domain_names if n not in seen[2])

        existing = by_fqn.get(d.fqn)
        if existing is None:
            by_fqn[d.fqn] = d
        else:
            # Merge: prefer non-None values, union semantic links
            existing.asset_id = existing.asset_id or d.asset_id
            existing.asset_type_name = existing.asset_type_name or d.asset_type_name
            # Two assets on one table: the higher level wins, whatever the order.
            levels = [lvl for lvl in (existing.asset_certification_level,
                                      d.asset_certification_level) if lvl is not None]
            existing.asset_certification_level = max(levels) if levels else None
            if existing.asset_maturity_name is None:
                existing.asset_maturity_name = d.asset_maturity_name
                existing.asset_maturity_order = d.asset_maturity_order
            # Union semantic links
            existing_iris = {link.iri for link in existing.semantic_links}
            for link in d.semantic_links:
                if link.iri not in existing_iris:
                    existing.semantic_links.append(link)

    # Product and contract fields come as one block each, from the deciding entity.
    for fqn, merged in by_fqn.items():
        p, c = deciding_product[fqn], deciding_contract[fqn]
        merged.product_id, merged.product_name = p.product_id, p.product_name
        merged.product_version, merged.product_status = p.product_version, p.product_status
        merged.contract_id, merged.contract_name = c.contract_id, c.contract_name
        merged.contract_version, merged.contract_status = c.contract_version, c.contract_status
        merged.product_certification_level = p.product_certification_level
        merged.contract_certification_level = c.contract_certification_level
        # A domain the contract or asset owns wins; else the deciding product's (if any).
        if fqn in owned_domain:
            domain_id, domain_name, additional = owned_domain[fqn]
        elif p.domain_from_product:
            domain_id, domain_name = p.domain_id, p.domain_name
            additional = list(p.additional_domain_names)
        else:
            domain_id, domain_name, additional = None, None, []
        merged.domain_id, merged.domain_name = domain_id, domain_name
        merged.additional_domain_names = additional
        merged.domain_from_product = fqn not in owned_domain and p.domain_from_product

    return list(by_fqn.values())


# Tag formatting and validation helpers --------------------------------------------

# Certification status (Unity Catalog system tag) ---------------------------------------
#
# ``system.certification_status`` is a governed system tag with the values ``certified``
# and ``deprecated``; Discover, search (``certificationStatus:``) and Genie read it. An
# entry with entity type ``certification`` publishes it (value ``{CERTIFICATION.STATUS}``).
# The mapping lives on that entry: ``min_level`` (a level at or above it is certified),
# ``deprecated_statuses`` (lifecycle statuses that map to deprecated) and
# ``source_of_truth`` (overwrite a value that differs in Unity Catalog; default: report it).
# Deprecated wins over certified. Everything else is unset.

CERT_STATUS_KEY = "system.certification_status"
# System tag keys keep their dot (sanitize_tag_key) and are not created as governed tags.
SYSTEM_TAG_KEYS = frozenset({CERT_STATUS_KEY})
CERT_CERTIFIED = "certified"
CERT_DEPRECATED = "deprecated"
CERT_DEFAULT_MIN_LEVEL = 1
CERT_DEFAULT_DEPRECATED_STATUSES = ("deprecated", "retired")
CERT_ENTITY_TYPE = "certification"

# Coded errors of a failed write (the job log and the run result carry the code, never the
# SDK text, which can carry paths and principals).
CERT_ERROR_PRIVILEGE = "uc_cert_status_privilege_missing"
CERT_ERROR_WRITE = "uc_cert_status_write_failed"
CERT_ERROR_REMOVE = "uc_cert_status_remove_failed"
CERT_ERROR_PREFIX = "uc_cert_status_"
# Error classes of a missing privilege. Only the class is matched: the message can echo
# the statement (SET TAG, UNASSIGN) or name a privilege in another error.
_PRIVILEGE_ERROR_CLASSES = frozenset({"PERMISSION_DENIED", "INSUFFICIENT_PERMISSIONS"})


@dataclass(frozen=True)
class CertificationMapping:
    """How certification levels and lifecycle statuses map to the system tag."""
    min_level: int = CERT_DEFAULT_MIN_LEVEL
    deprecated_statuses: FrozenSet[str] = frozenset(CERT_DEFAULT_DEPRECATED_STATUSES)
    source_of_truth: bool = False

    @classmethod
    def from_config(cls, config: Optional[Dict[str, Any]]) -> "CertificationMapping":
        config = config or {}
        try:
            min_level = max(1, int(config.get("min_level", CERT_DEFAULT_MIN_LEVEL)))
        except (TypeError, ValueError):
            min_level = CERT_DEFAULT_MIN_LEVEL
        raw = config.get("deprecated_statuses")
        if raw is None:  # not set: the defaults; an empty list turns the mapping off
            raw = CERT_DEFAULT_DEPRECATED_STATUSES
        elif isinstance(raw, str):
            raw = raw.split(",")
        statuses = frozenset(str(x).strip().lower() for x in raw if str(x).strip())
        sot = config.get("source_of_truth", False)
        if isinstance(sot, str):
            sot = sot.strip().lower() in ("true", "1", "yes")
        return cls(min_level, statuses, bool(sot))


def certification_config(tag_sync_configs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The first enabled ``certification`` entry, or None."""
    for config in tag_sync_configs:
        if is_certification_entry(config) and entry_enabled(config):
            return config
    return None


def derive_certification_status(
    d: DatasetTagInfo, mapping: CertificationMapping
) -> Optional[str]:
    """``deprecated`` / ``certified`` / None for a table.

    Deprecated: the deciding product or contract has a deprecated status (on a shared table
    the best status decides, see *Shared tables*). Certified: the product, the contract or
    the asset has a level at or above the minimum.
    """
    for status in (d.product_status, d.contract_status):
        if status and status.strip().lower() in mapping.deprecated_statuses:
            return CERT_DEPRECATED
    levels = (d.product_certification_level, d.contract_certification_level,
              d.asset_certification_level)
    if any(level is not None and level >= mapping.min_level for level in levels):
        return CERT_CERTIFIED
    return None


def apply_certification_status(
    datasets: List[DatasetTagInfo], mapping: CertificationMapping
) -> Dict[str, int]:
    """Set ``certification_status`` on each dataset; return the counts by value."""
    counts = {CERT_CERTIFIED: 0, CERT_DEPRECATED: 0, "unset": 0}
    for d in datasets:
        d.certification_status = derive_certification_status(d, mapping)
        counts[d.certification_status or "unset"] += 1
    return counts


def system_tag_error(code: str, object_type: str, object_name: str, key: str,
                     error: Optional[Exception] = None) -> str:
    """A coded error line for a system tag; a missing privilege gets its own code."""
    if error is not None and error_class(error).split(".")[0] in _PRIVILEGE_ERROR_CLASSES:
        code = CERT_ERROR_PRIVILEGE
    return f"{code}: {object_type} {object_name} key={key}"


def is_certification_entry(config: Dict[str, Any]) -> bool:
    return config.get("entity_type") == CERT_ENTITY_TYPE


def entry_enabled(config: Dict[str, Any]) -> bool:
    """Whether a tag sync entry is on.

    An entry without ``enabled`` is on, except a ``certification`` entry: writing the
    system tag has not been checked on a workspace yet, so it only runs when someone sets
    ``enabled`` to true.
    """
    return bool(config.get("enabled", not is_certification_entry(config)))


def sanitize_tag_key(key: str, system_ok: bool = False) -> str:
    """Sanitize tag key by replacing UC-invalid characters with underscores.

    UC tag keys cannot contain: commas, periods, colons, hyphens, forward slashes,
    backticks, equals signs. Also strip leading/trailing spaces. A system tag key
    (``system.certification_status``) is kept as it is only with ``system_ok``, which
    only a ``certification`` entry passes: no other entry writes into the system tag.
    """
    if system_ok and key.strip() in SYSTEM_TAG_KEYS:
        return key.strip()
    invalid_chars = [',', '.', ':', '-', '/', '`', '=']
    sanitized = key.strip()
    for char in invalid_chars:
        sanitized = sanitized.replace(char, '_')
    return sanitized


# A native UC domain marks its members with a governed tag whose key is the domain's
# tag_key and whose value is empty (``SET TAGS ('Sales')``; a value is rejected). Ontos
# creates and links those domains with ``tag_key = name`` (common/uc_domains_client.py),
# so the Ontos name of a linked domain is its tag key. The entry that turns this on is a
# ``data_domain`` entry with this mapping id; it has no key or value format.
UC_DOMAIN_PRESENCE_MAPPING = "uc_domain_presence"
UC_TAG_KEY_INVALID_CHARS = (",", ".", ":", "-", "/", "`", "=", "'", "\\")
UC_TAG_KEY_MAX_LENGTH = 255


def is_uc_domain_presence(config: Dict[str, Any]) -> bool:
    """True for the ``data_domain`` entry that tags datasets with their UC domains."""
    return (
        config.get("entity_type") == "data_domain"
        and config.get("mapping") == UC_DOMAIN_PRESENCE_MAPPING
    )


def uc_domain_presence_configured(tag_sync_configs: List[Dict[str, Any]]) -> bool:
    """True when the UC domain presence entry is enabled (it is off by default)."""
    return any(
        is_uc_domain_presence(c) and c.get("enabled", False) for c in tag_sync_configs
    )


def is_valid_uc_tag_key(name: str) -> bool:
    """True when a domain name can be used as it is as a UC tag key.

    The key is never sanitized: another key would not match the domain's tag_key. Besides
    the characters UC rejects in a key (see sanitize_tag_key), quotes and backslashes are
    refused so the key is safe inside the SQL string literal.
    """
    if not name or name != name.strip() or len(name) > UC_TAG_KEY_MAX_LENGTH:
        return False
    if any(ch in name for ch in UC_TAG_KEY_INVALID_CHARS):
        return False
    return all(ch.isprintable() for ch in name)


def uc_domain_tag_keys(d: DatasetTagInfo) -> List[str]:
    """The presence tag keys of a dataset: its UC-linked domains with a valid name."""
    return sorted({n for n in d.uc_domain_names if is_valid_uc_tag_key(n)})


def read_uc_linked_domain_names(engine: Engine) -> Set[str]:
    """Names of the Ontos domains that are linked to a native UC domain."""
    sql = "SELECT name FROM data_domains WHERE uc_domain_id IS NOT NULL AND uc_domain_id <> ''"
    with engine.connect() as conn:
        return {str(r[0]) for r in conn.execute(text(sql)) if r[0]}


def mark_uc_linked_domains(datasets: List[DatasetTagInfo], linked: Set[str]) -> None:
    """Set ``uc_domain_names`` of each dataset: its primary and additional domains in ``linked``."""
    for d in datasets:
        names = ([d.domain_name] if d.domain_name else []) + list(d.additional_domain_names)
        d.uc_domain_names = [n for n in dict.fromkeys(names) if n in linked]


def invalid_uc_domain_keys(datasets: List[DatasetTagInfo]) -> List[str]:
    """Linked domain names that can't be a UC tag key (skipped, reported once per run)."""
    return sorted({
        n for d in datasets for n in d.uc_domain_names if not is_valid_uc_tag_key(n)
    })


# Tag ownership --------------------------------------------------------------------

@dataclass(frozen=True)
class TagOwnership:
    """The tag keys the enabled configs produce by name.

    A config without a placeholder produces its exact key (a data_domain key also its
    numbered additional keys, ``<key>_1``, ``<key>_2``...). A config whose key has a
    placeholder matches no tag by name: a literal such as ``x_`` would claim every user
    tag under it. ``prefixes`` stays for callers that pass a plain prefix string (see
    as_ownership).

    A matching key is not enough to remove a tag: the customer may have set that key
    too. Only tags the delivery state recorded on the object, still with the recorded
    value, are removed. A matching tag that wasn't recorded is the customer's and is
    kept; dry runs list it as such.
    """
    exact: FrozenSet[str] = frozenset()
    numbered: FrozenSet[str] = frozenset()
    prefixes: Tuple[str, ...] = ()

    def owns(self, key: str) -> bool:
        if key in self.exact or any(key.startswith(p) for p in self.prefixes):
            return True
        match = re.fullmatch(r"(.+)_(\d+)", key)
        return match is not None and match.group(1) in self.numbered

    def describe(self) -> str:
        names = sorted(self.exact)
        names += [f"{key}_<N>" for key in sorted(self.numbered)]
        names += [f"{prefix}*" for prefix in self.prefixes]
        return ", ".join(names) or "(none)"

    @classmethod
    def from_configs(cls, tag_sync_configs: List[Dict[str, Any]]) -> "TagOwnership":
        exact = set()
        numbered = set()
        for config in tag_sync_configs:
            if not entry_enabled(config):
                continue
            key_format = config.get("tag_key_format", "") or ""
            if "{" in key_format:
                continue
            key = sanitize_tag_key(key_format, system_ok=is_certification_entry(config))
            if not key:
                continue
            exact.add(key)
            if config.get("entity_type") == "data_domain":
                numbered.add(key)
        return cls(frozenset(exact), frozenset(numbered))


def duplicate_tag_keys(tag_sync_configs: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Exact tag keys produced by more than one enabled config: key -> entity types.

    On an object that two such configs tag, only one value can be stored: the config
    listed last wins. Keys with a placeholder are only known per object, so they aren't
    checked here.
    """
    producers: Dict[str, List[str]] = {}
    for config in tag_sync_configs:
        key_format = config.get("tag_key_format", "") or ""
        if not entry_enabled(config) or "{" in key_format:
            continue
        key = sanitize_tag_key(key_format, system_ok=is_certification_entry(config))
        if key:
            producers.setdefault(key, []).append(str(config.get("entity_type")))
    return {key: types for key, types in producers.items() if len(types) > 1}


def legacy_cleanup_gate_prefix(tag_sync_configs: List[Dict[str, Any]], default: str) -> str:
    """The prefix handle_legacy_tag_cleanup has always been gated on.

    It is the common prefix of the enabled keys, or ``default`` when they share none.
    Kept exactly as it was: the legacy cleanup removes tags, so its gate does not change
    in this fix.
    """
    tag_prefixes = set()
    for config in tag_sync_configs:
        if entry_enabled(config):
            key_format = config.get("tag_key_format", "")
            if is_certification_entry(config) and sanitize_tag_key(
                    key_format, system_ok=True) in SYSTEM_TAG_KEYS:
                continue  # not a legacy tag: the gate stays what it was without it
            if "{" in key_format:
                tag_prefixes.add(key_format.split("{")[0])
            else:
                tag_prefixes.add(key_format)
    if not tag_prefixes:
        return default
    common_prefix = ""
    sorted_prefixes = sorted(tag_prefixes)
    first = sorted_prefixes[0]
    last = sorted_prefixes[-1]
    for i, char in enumerate(first):
        if i < len(last) and char == last[i]:
            common_prefix += char
        else:
            break
    return common_prefix if common_prefix else default


def as_ownership(owned: Union[str, TagOwnership]) -> TagOwnership:
    """Accept a TagOwnership, or a plain prefix string (every key starting with it)."""
    if isinstance(owned, TagOwnership):
        return owned
    return TagOwnership(prefixes=(owned,)) if owned else TagOwnership()


def format_tag_string(format_str: str, variables: Dict[str, Optional[str]]) -> Optional[str]:
    """Format a tag key or value string by replacing {VARIABLE} placeholders.

    Args:
        format_str: Format string with {VARIABLE} placeholders
        variables: Dictionary mapping variable names to values

    Returns:
        Formatted string, or None if any required variable is missing/None
    """
    result = format_str
    for var_name, var_value in variables.items():
        placeholder = f"{{{var_name}}}"
        if placeholder in result:
            if var_value is None:
                # Required variable is missing
                return None
            result = result.replace(placeholder, var_value)
    # A {ASSET.MATURITY_AT_LEAST:...} left over is malformed, or used outside an asset
    # entry (resolve_maturity_at_least runs there only): no tag rather than a literal.
    if MATURITY_AT_LEAST_PREFIX in result:
        return None
    return result


def resolve_maturity_at_least(
    format_str: str, level_order: Optional[str], applies: bool = True,
) -> Optional[str]:
    """Replace each valid {ASSET.MATURITY_AT_LEAST:<order>} with "true" or "false".

    "true" when the asset's level number (``level_order``, as text) is at least <order>;
    "false" when the asset has no level. With ``applies`` False (an asset type without
    maturity levels) a format that uses the variable resolves to None: there is nothing
    to say about the asset, so no tag. Malformed variables are left for format_tag_string.
    """
    if not applies and _MATURITY_AT_LEAST_RE.search(format_str):
        return None

    def _resolve(match: "re.Match[str]") -> str:
        if level_order is None:
            return "false"
        return "true" if int(level_order) >= int(match.group(1)) else "false"

    return _MATURITY_AT_LEAST_RE.sub(_resolve, format_str)


def build_variables_for_dataset(d: DatasetTagInfo, link: Optional[SemanticLink] = None) -> Dict[str, Optional[str]]:
    """Build variable dictionary for tag formatting.

    Args:
        d: Dataset tag info
        link: Optional semantic link (for semantic_assignment entity type)

    Returns:
        Dictionary mapping variable names to values
    """
    variables = {
        # Contract variables
        "CONTRACT.ID": d.contract_id,
        "CONTRACT.NAME": d.contract_name,
        "CONTRACT.VERSION": d.contract_version,
        "CONTRACT.STATUS": d.contract_status,
        # Product variables
        "PRODUCT.ID": d.product_id,
        "PRODUCT.NAME": d.product_name,
        "PRODUCT.VERSION": d.product_version,
        "PRODUCT.STATUS": d.product_status,
        # Domain variables
        "DOMAIN.ID": d.domain_id,
        "DOMAIN.NAME": d.domain_name,
        # Asset variables
        "ASSET.ID": d.asset_id,
        "ASSET.TYPE": d.asset_type_name,
        "ASSET.FQN": d.fqn,
        "CERTIFICATION.STATUS": d.certification_status,
        "ASSET.MATURITY": d.asset_maturity_name,
        "ASSET.MATURITY_ORDER": (
            str(d.asset_maturity_order) if d.asset_maturity_order is not None else None
        ),
    }

    # Add semantic link variables if provided
    if link:
        variables.update({
            "LINK.IRI": link.iri,
            "LINK.LABEL": link.label,
            "LINK.SLUG": link.slug,
        })

    return variables


# Databricks governed tags helpers ------------------------------------------------

def ensure_tag_key(ws: WorkspaceClient, key: str) -> None:
    """Create the governed tag key if it is missing.

    A key that already exists is fine. Any other failure is raised, so the caller counts
    it as an error for the object instead of going on as if the key were there.
    """
    if key in SYSTEM_TAG_KEYS:
        return  # a system tag already exists and can't be created
    try:
        ws.tags.create(key=key)
    except Exception as e:
        text = f"{getattr(e, 'error_code', '') or ''} {_error_text(e)}".upper()
        if "ALREADY_EXISTS" in text or "ALREADY EXISTS" in text:
            return
        raise


def get_existing_prefixed_tags(spark: SparkSession, object_type: str, object_name: str, prefix: str) -> Dict[str, Optional[str]]:
    """Read existing tags via information_schema views.

    object_type: CATALOG | SCHEMA | TABLE | COLUMN
    object_name: fully-qualified UC name (catalog.schema.table for TABLE,
                 catalog.schema.table.column for COLUMN, etc.)
    """
    parts = object_name.split(".")
    catalog = parts[0]

    if object_type == "CATALOG":
        q = (
            f"SELECT tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.catalog_tags "
            f"WHERE catalog_name = '{catalog}'"
        )
    elif object_type == "SCHEMA":
        schema = parts[1] if len(parts) > 1 else ""
        q = (
            f"SELECT tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.schema_tags "
            f"WHERE catalog_name = '{catalog}' AND schema_name = '{schema}'"
        )
    elif object_type == "TABLE":
        schema = parts[1] if len(parts) > 1 else ""
        table = parts[2] if len(parts) > 2 else ""
        q = (
            f"SELECT tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.table_tags "
            f"WHERE catalog_name = '{catalog}' AND schema_name = '{schema}' AND table_name = '{table}'"
        )
    elif object_type == "COLUMN":
        schema = parts[1] if len(parts) > 1 else ""
        table = parts[2] if len(parts) > 2 else ""
        column = parts[3] if len(parts) > 3 else ""
        q = (
            f"SELECT tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.column_tags "
            f"WHERE catalog_name = '{catalog}' AND schema_name = '{schema}' "
            f"AND table_name = '{table}' AND column_name = '{column}'"
        )
    else:
        return {}

    rows = spark.sql(q).collect()
    existing: Dict[str, Optional[str]] = {}
    for r in rows:
        key = str(r["tag_name"])
        if key.startswith(prefix):
            existing[key] = r["tag_value"]
    return existing


def alter_target(object_type: str, object_name: str) -> str:
    """Return the ``ALTER`` target clause for a UC object.

    Columns are altered through their table: ``TABLE c.s.t ALTER COLUMN `col```.
    """
    if object_type == "COLUMN":
        table_fqn, _, column = object_name.rpartition(".")
        return f"TABLE {table_fqn} ALTER COLUMN `{column.replace('`', '``')}`"
    return f"{object_type} {object_name}"


# Each SET TAGS / UNSET TAGS statement is attempted up to TAG_SQL_ATTEMPTS times, waiting
# TAG_SQL_BACKOFFS[n] seconds after failed attempt n + 1. Whatever still fails is reported
# and retried by the next run. TAG_SQL_SLEEP is looked up per call, so tests replace it.
TAG_SQL_ATTEMPTS = 3
TAG_SQL_BACKOFFS: Tuple[float, ...] = (2.0, 10.0)
TAG_SQL_SLEEP = time.sleep

# The table or view (or its schema / catalog) doesn't exist: the object is skipped, not
# failed (see UcObjectMissing). Checked on a workspace: ALTER ... SET / UNSET TAGS on a
# missing table, schema or catalog, and a read of `<catalog>`.information_schema for a
# catalog that doesn't exist, raise TABLE_OR_VIEW_NOT_FOUND (SQLSTATE 42P01). A read
# without USE CATALOG raises INSUFFICIENT_PERMISSIONS (42501): not missing, it fails.
_MISSING_OBJECT_ERRORS = (
    "TABLE_OR_VIEW_NOT_FOUND",
    "SCHEMA_NOT_FOUND",
    "CATALOG_NOT_FOUND",
)

# The column doesn't exist on a table that does. Checked on a workspace: ALTER TABLE t
# ALTER COLUMN <missing> SET / UNSET TAGS raises COLUMN_NOT_FOUND_IN_TABLE (42703), not
# UNRESOLVED_COLUMN. Matched only on a column's ALTER statement: elsewhere (e.g. the
# information_schema reads) a column error is a bug in the job's own query.
_MISSING_COLUMN_ERRORS = ("COLUMN_NOT_FOUND_IN_TABLE",)

# Errors a retry can't fix, matched against the Spark error class and message:
_NON_RETRYABLE_TAG_ERRORS = _MISSING_OBJECT_ERRORS + _MISSING_COLUMN_ERRORS + (
    # The job's identity lacks a privilege on the object, e.g. APPLY TAG.
    "PERMISSION_DENIED",
    "INSUFFICIENT_PERMISSIONS",
    "APPLY TAG",
    # A column the statement names can't be resolved: the query is wrong.
    "UNRESOLVED_COLUMN",
    # A governed tag policy rejects the value. Checked on a workspace: a value the
    # policy doesn't allow raises INVALID_PARAMETER_VALUE.UC_TAG_POLICY_VALUE_NOT_ALLOWED.
    "UC_TAG_POLICY_VALUE_NOT_ALLOWED",
)


def error_class(error: Exception) -> str:
    """The error class of a Spark or SDK error (``PERMISSION_DENIED``), upper case.

    Spark: ``getErrorClass()``; SDK: ``error_code``; else the leading ``[CLASS]`` or
    ``CLASS:`` of the message. Empty when there is none.
    """
    get_error_class = getattr(error, "getErrorClass", None)
    cls = get_error_class() if callable(get_error_class) else None
    cls = cls or getattr(error, "error_code", None)
    if not cls:
        match = re.match(r"\s*\[([A-Z][A-Z0-9_.]*)\]|\s*([A-Z][A-Z0-9_.]*_[A-Z0-9_.]*):",
                         str(error))
        cls = (match.group(1) or match.group(2)) if match else ""
    return str(cls).upper()


def _error_text(error: Exception) -> str:
    get_error_class = getattr(error, "getErrorClass", None)
    error_class = get_error_class() if callable(get_error_class) else None
    return f"{error_class or ''} {error}".upper()


def _is_retryable_tag_error(error: Exception) -> bool:
    text = _error_text(error)
    return not any(marker in text for marker in _NON_RETRYABLE_TAG_ERRORS)


def is_missing_object_error(error: Exception, column_alter: bool = False) -> bool:
    """True when Unity Catalog says the object (or its schema / catalog) is gone.

    ``column_alter``: the error comes from an ALTER statement on a column, so a missing
    column also counts.
    """
    text = _error_text(error)
    markers = _MISSING_OBJECT_ERRORS + (_MISSING_COLUMN_ERRORS if column_alter else ())
    return any(marker in text for marker in markers)


class UcObjectMissing(Exception):
    """A UC object a link points to doesn't exist (any more).

    Raised without the SDK message, which can carry paths. The caller skips the object,
    logs it and carries on with the rest of the batch.
    """

    def __init__(self, object_type: str, object_name: str):
        super().__init__(f"{object_type} {object_name}: not found in Unity Catalog")
        self.object_type = object_type
        self.object_name = object_name


def _run_tag_sql(spark: SparkSession, sql: str, *, attempts: int,
                 backoffs: Tuple[float, ...], sleep: Any) -> None:
    """Run one tag statement, retrying transient errors; the last error is raised."""
    for attempt in range(1, attempts + 1):
        try:
            spark.sql(sql)
            return
        except Exception as e:
            if attempt >= attempts or not _is_retryable_tag_error(e):
                raise
            delay = backoffs[min(attempt, len(backoffs)) - 1] if backoffs else 0
            print(f"[WARN] Attempt {attempt}/{attempts} failed, retrying in {delay}s: {e}")
            sleep(delay)


def assign_tag(spark: SparkSession, object_type: str, object_name: str, key: str, value: Optional[str]) -> None:
    """Set one tag. A None value is a presence tag: ``SET TAGS ('key')``, stored as an
    empty value. A native UC domain tag accepts nothing else (``'key' = ''`` is not
    the same statement)."""
    k = key.replace("'", "''")
    if value is None:
        tag = f"'{k}'"
    else:
        escaped = value.replace("'", "''")
        tag = f"'{k}' = '{escaped}'"
    _run_tag_sql(
        spark, f"ALTER {alter_target(object_type, object_name)} SET TAGS ({tag})",
        attempts=TAG_SQL_ATTEMPTS, backoffs=TAG_SQL_BACKOFFS, sleep=TAG_SQL_SLEEP,
    )


def unassign_tag(spark: SparkSession, object_type: str, object_name: str, key: str) -> None:
    _run_tag_sql(
        spark, f"ALTER {alter_target(object_type, object_name)} UNSET TAGS ('{key}')",
        attempts=TAG_SQL_ATTEMPTS, backoffs=TAG_SQL_BACKOFFS, sleep=TAG_SQL_SLEEP,
    )


def same_tag_value(a: Optional[str], b: Optional[str]) -> bool:
    """A tag set to None (a presence tag) is stored as an empty value."""
    return (a or "") == (b or "")


def reconcile_tags(
    ws: WorkspaceClient,
    spark: SparkSession,
    object_type: str,
    object_name: str,
    desired: Dict[str, Optional[str]],
    owned: Union[str, TagOwnership],
    dry_run: bool = False,
    previously_delivered: Optional[Dict[str, Optional[str]]] = None,
    delivered: Optional[Dict[str, Optional[str]]] = None,
    warnings: Optional[List[str]] = None,
    cert_source_of_truth: bool = False,
    cert_report: Optional[List[str]] = None,
    cert_drift: Optional[List[str]] = None,
) -> Tuple[int, int, List[str]]:
    """Make the job's tags on one object match ``desired``.

    A system tag (``system.certification_status``) is only changed when the job wrote its
    current value; a different value set in Unity Catalog is drift: listed in
    ``cert_drift`` and left alone, unless ``cert_source_of_truth``. ``cert_report`` gets
    one line per set / change / remove of a system tag, the same in a dry run and a real
    run.

    ``previously_delivered`` is what the delivery state recorded on this object (key ->
    value), or None when the state is unknown. Only a recorded tag that isn't desired
    and still has the recorded value is removed: a tag the job didn't write, or whose
    value was changed outside the job, is the customer's and stays, even when its key is
    one the configs produce (``owned``; dry runs list those as customer-owned).

    ``delivered``, when given, is filled with the job's tags on the object after the
    call: the keys it assigned, the recorded ones that already had the desired value or
    whose removal failed, and the recorded value of a key whose update failed. A failed
    assignment is not recorded, so an unlink never removes the customer's value. A
    desired tag that already has the desired value is the job's only when it is recorded:
    with an unknown state it may be the customer's (set by hand), so it isn't adopted.
    The cost is that a tag the job wrote and lost the record of stays on the object
    (orphaned) once the object loses its link.
    """
    ownership = as_ownership(owned)
    recorded = previously_delivered or {}
    # Tag keys are case-sensitive in Unity Catalog (Owner and owner are two tags), so
    # keys are compared exactly; only object names are lowercased.
    # All tags are read (empty prefix) so the upsert check sees every key the job wrote.
    try:
        existing = get_existing_prefixed_tags(spark, object_type, object_name, "")
    except Exception as e:
        if is_missing_object_error(e):
            raise UcObjectMissing(object_type, object_name) from None
        raise
    to_remove = [
        k for k in existing
        if k not in desired and k in recorded and same_tag_value(recorded[k], existing[k])
    ]
    # Not removed: a configured key the job didn't record, or a recorded one whose value
    # was changed outside the job.
    customer_owned = [
        k for k in existing
        if k not in desired and k not in to_remove and (ownership.owns(k) or k in recorded)
    ]
    # A presence tag (None) equals an existing tag with an empty value, not a missing one.
    to_upsert = {
        k: v for k, v in desired.items()
        if k not in existing or not same_tag_value(existing[k], v)
    }
    drifted_keys: set = set()
    # One report line per system tag the call changes, added once the change is made (a
    # dry run adds them all): a failed write is an error, not a change.
    cert_lines: Dict[str, str] = {}
    for k in [k for k in to_upsert if k in SYSTEM_TAG_KEYS]:
        current = existing.get(k)
        if current in (None, ""):
            action = "SET"
        elif k in recorded and same_tag_value(recorded[k], current):
            action = "CHANGE"
        elif cert_source_of_truth:
            action = "OVERWRITE"
        else:
            action = "DRIFT"
            del to_upsert[k]
            drifted_keys.add(k)
        line = f"{action} {object_type} {object_name} {k}: {current or '-'} -> {desired[k]}"
        if action == "DRIFT":
            if cert_drift is not None:
                cert_drift.append(line)
        else:
            cert_lines[k] = line
    for k in to_remove:
        if k in SYSTEM_TAG_KEYS:
            cert_lines[k] = f"REMOVE {object_type} {object_name} {k}: {existing[k]} -> -"

    def report_cert(key: str) -> None:
        if cert_report is not None and key in cert_lines:
            cert_report.append(cert_lines[key])

    ours: Dict[str, Optional[str]] = {}
    for k, v in desired.items():
        # A drifted system tag holds a value set outside the job: not recorded as ours.
        if k not in to_upsert and k in recorded and k not in drifted_keys:
            ours[k] = v
        # Ontos as the source of truth adopts a system tag that already has its value, so
        # a later decertification removes it.
        elif k not in to_upsert and k in SYSTEM_TAG_KEYS and cert_source_of_truth:
            ours[k] = v

    updated = 0
    removed = 0
    errors: List[str] = []
    if dry_run:
        drifted = [k for k in desired if k in SYSTEM_TAG_KEYS and k in existing
                   and existing[k] != desired[k] and k not in to_upsert]
        if drifted:
            print(f"[DRY-RUN] {object_type} {object_name} drift (kept)={drifted}")
        if to_remove or to_upsert or customer_owned:
            print(f"[DRY-RUN] {object_type} {object_name} upsert={to_upsert} "
                  f"remove (recorded, will remove)={to_remove} "
                  f"kept (customer-owned)={customer_owned}")
        for k in cert_lines:
            report_cert(k)
        return (0, 0, [])

    # A tag written before the object went missing (or anything else stopped the
    # loop) is still the job's: it is recorded whatever happens next.
    try:
        for k in to_remove:
            try:
                unassign_tag(spark, object_type, object_name, k)
                removed += 1
                report_cert(k)
            except Exception as e:
                if is_missing_object_error(e, column_alter=object_type == "COLUMN"):
                    raise UcObjectMissing(object_type, object_name) from None
                msg = (system_tag_error(CERT_ERROR_REMOVE, object_type, object_name, k, e)
                       if k in SYSTEM_TAG_KEYS else
                       f"Failed to remove tag {k} from {object_type} {object_name}: {e}")
                print(f"[WARN] {msg}")
                errors.append(msg)
                # Still on the object: kept in the state, so the next run retries it.
                ours[k] = existing.get(k)

        for k, v in to_upsert.items():
            key_error: Optional[str] = None
            try:
                ensure_tag_key(ws, k)
            except Exception as e:
                if is_missing_object_error(e):
                    raise UcObjectMissing(object_type, object_name) from None
                # The write is still tried: the key may exist under a name the check
                # missed, or the job may be allowed to set tags it can't create.
                key_error = f"Failed to create tag key {k} for {object_type} {object_name}: {e}"
            try:
                assign_tag(spark, object_type, object_name, k, v)
                updated += 1
                ours[k] = v
                report_cert(k)
                if key_error is not None:
                    # The tag is on the object: a warning, without the SDK text, once
                    # per key and run (a job without CREATE TAG hits it on every object).
                    head = f"Tag key {k} could not be created"
                    if warnings is None or not any(w.startswith(head) for w in warnings):
                        msg = (f"{head}; tags with it were still set (first on "
                               f"{object_type} {object_name})")
                        print(f"[WARN] {msg}")
                        if warnings is not None:
                            warnings.append(msg)
            except Exception as e:
                if is_missing_object_error(e, column_alter=object_type == "COLUMN"):
                    raise UcObjectMissing(object_type, object_name) from None
                if key_error is not None:
                    print(f"[WARN] {key_error}")
                    errors.append(key_error)
                shown = k if v is None else f"{k}={v}"
                msg = (system_tag_error(CERT_ERROR_WRITE, object_type, object_name, k, e)
                       if k in SYSTEM_TAG_KEYS else
                       f"Failed to assign tag {shown} to {object_type} {object_name}: {e}")
                print(f"[WARN] {msg}")
                errors.append(msg)
                if k in recorded and k in existing and same_tag_value(recorded[k], existing[k]):
                    # The value the job wrote before is still there: still the job's.
                    ours[k] = recorded[k]
    finally:
        if delivered is not None:
            delivered.update(ours)
    return (updated, removed, errors)


# Delivery state storage (tags delivered by this job) ----

# Tags this job delivered, by UC object:
# object type -> object FQN -> tag key -> tag value.
DeliveryState = Dict[str, Dict[str, Dict[str, Optional[str]]]]

DELIVERY_OBJECT_TYPES = ("TABLE", "COLUMN", "SCHEMA", "CATALOG")

# For each recorded object UC reported as not found: how many full runs in a row did.
# object type -> object FQN -> count. UC can't tell a dropped object from one the job
# can't see, so time is the only signal: after MISSING_RUNS_BEFORE_DROP runs in a row
# the record is dropped (logged), so the skip doesn't recur forever and a recreated
# table with the same name doesn't lose a tag the job never wrote on it.
MissingRuns = Dict[str, Dict[str, int]]
MISSING_RUNS_BEFORE_DROP = 14


def read_missing_runs(engine: Engine) -> MissingRuns:
    """The not-found counts the last full run stored ({} when there are none or the
    state can't be read)."""
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT value FROM app_settings WHERE key = "
                    "'uc_tag_sync_delivery_state'"
                )
            ).first()
        counts = json.loads(row[0]).get("missing_runs", {}) if row and row[0] else {}
        return counts if isinstance(counts, dict) else {}
    except Exception:
        return {}


class CorruptDeliveryState(dict):
    """An empty state read from a stored value that did not parse.

    ``raw`` is the stored value. A full run backs it up (see backup_delivery_state) and
    then replaces the record, but there is no delivery history behind it, so the legacy
    cleanup treats it like an unreadable state.
    """

    def __init__(self, raw: str = ""):
        super().__init__()
        self.raw = raw


def read_delivery_state(engine: Engine) -> Optional[DeliveryState]:
    """Read the tags the previous run delivered from app_settings.

    Returns None when the state can't be read, so the caller can tell "nothing
    was delivered" (an empty dict) apart from "unknown".
    """
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT value FROM app_settings WHERE key = "
                    "'uc_tag_sync_delivery_state'"
                )
            ).first()
    except Exception as e:
        msg = f"Failed to read UC tag delivery state: {e}"
        print(f"[WARN] {msg}")
        return None
    if not row or not row[0]:
        return {}
    try:
        return json.loads(row[0]).get("objects", {})
    except Exception as e:
        # A stored value that doesn't parse can't be read again: read it as nothing
        # delivered, so a full run overwrites it and repairs the record.
        print(
            "[WARN] UC tag delivery state is not valid: a full run backs it up and "
            "replaces it. Tags it recorded on objects that lost their link can't be "
            f"found any more and may stay on those objects (orphaned): {e}"
        )
        return CorruptDeliveryState(row[0])


DELIVERY_STATE_KEY = "uc_tag_sync_delivery_state"


def backup_delivery_state(engine: Engine, raw: str) -> Optional[str]:
    """Copy a stored state that doesn't parse to ``<key>.corrupt-<UTC timestamp>``.

    It is the only delivery history, so it is kept for a manual look before a full run
    replaces it. Returns an error message on failure (the state must not be replaced).
    """
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup_key = f"{DELIVERY_STATE_KEY}.corrupt-{stamp}"
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app_settings (key, value, updated_at) "
                    "VALUES (:key, :value, CURRENT_TIMESTAMP) "
                    "ON CONFLICT (key) DO UPDATE "
                    "SET value = EXCLUDED.value, "
                    "updated_at = CURRENT_TIMESTAMP"
                ),
                {"key": backup_key, "value": raw},
            )
    except Exception as e:
        msg = f"Failed to back up the invalid UC tag delivery state, not replaced: {e}"
        print(f"[WARN] {msg}")
        return msg
    print(f"[WARN] The invalid UC tag delivery state was copied to app_settings key "
          f"{backup_key}")
    return None


def save_delivery_state(
    engine: Engine, state: DeliveryState, prefix: str, replace: bool = True,
    missing_runs: Optional[MissingRuns] = None,
) -> Optional[str]:
    """Store what this run delivered in app_settings, for the next run.

    replace=True stores ``state`` as the whole record (a full run that read the previous
    state: the objects it no longer tags were cleaned up). replace=False (a partial run,
    or a state that couldn't be read) merges ``state`` into the stored objects key by
    key: such a run removed nothing, so every stored key stays and this run's keys are
    added or updated. If the stored state can't be read, nothing is written.

    ``missing_runs`` (see MissingRuns) is stored with a replacing save; a merging save
    keeps the stored counts as they are.

    Returns an error message on failure.

    prefix is informational (a description of the managed keys); ownership is per key.
    """
    try:
        with engine.begin() as conn:
            objects: DeliveryState = state
            counts: MissingRuns = missing_runs or {}
            if not replace:
                row = conn.execute(
                    text(
                        "SELECT value FROM app_settings WHERE key = "
                        "'uc_tag_sync_delivery_state'"
                    )
                ).first()
                stored_payload = json.loads(row[0]) if row and row[0] else {}
                stored = stored_payload.get("objects", {})
                counts = stored_payload.get("missing_runs", {})
                objects = {object_type: dict(entries) for object_type, entries in stored.items()}
                for object_type, entries in state.items():
                    stored_objects = objects.setdefault(object_type, {})
                    for fqn, tags in entries.items():
                        stored_objects[fqn] = {**stored_objects.get(fqn, {}), **tags}
            payload = {"version": 1, "prefix": prefix, "objects": objects}
            if counts:
                payload["missing_runs"] = counts
            # Use CURRENT_TIMESTAMP for better database compatibility
            conn.execute(
                text(
                    "INSERT INTO app_settings (key, value, updated_at) "
                    "VALUES (:key, :value, CURRENT_TIMESTAMP) "
                    "ON CONFLICT (key) DO UPDATE "
                    "SET value = EXCLUDED.value, "
                    "updated_at = CURRENT_TIMESTAMP"
                ),
                {"key": "uc_tag_sync_delivery_state", "value": json.dumps(payload)},
            )
    except Exception as e:
        msg = f"Failed to save UC tag delivery state: {e}"
        print(f"[WARN] {msg}")
        return msg
    return None


def remove_delivered_tags(
    spark: SparkSession,
    object_type: str,
    object_name: str,
    delivered: Dict[str, Optional[str]],
    dry_run: bool = False,
    cert_report: Optional[List[str]] = None,
) -> Tuple[int, List[str], Dict[str, Optional[str]]]:
    """Remove tags this job delivered from an object that no longer has a link.

    Only the delivered keys that still have the delivered value are removed; other tags
    on the object stay, and so does a delivered key whose value was changed outside the
    job (it is the customer's now, and leaves the state). The delivery state is the
    ownership here, so no prefix is needed. Returns (removed, errors, still_delivered):
    still_delivered holds the keys that couldn't be checked or removed, so the next run
    tries again. Raises UcObjectMissing when the object no longer exists: there is
    nothing left to remove.
    """
    try:
        existing = get_existing_prefixed_tags(spark, object_type, object_name, "")
    except Exception as e:
        if is_missing_object_error(e):
            raise UcObjectMissing(object_type, object_name) from None
        # Not "nothing to remove": the object keeps its record and the run fails,
        # or a lost permission would end green with the tags still in place
        msg = f"Failed to read tags of {object_type} {object_name}: {e}"
        print(f"[WARN] {msg}")
        return (0, [msg], dict(delivered))
    to_remove = [
        k for k in delivered if k in existing and same_tag_value(delivered[k], existing[k])
    ]
    changed = [k for k in delivered if k in existing and k not in to_remove]

    def report_cert(key: str) -> None:
        # Added once the tag is gone (a dry run adds them all): a failure is an error.
        if cert_report is not None and key in SYSTEM_TAG_KEYS:
            cert_report.append(f"REMOVE {object_type} {object_name} {key}: {existing[key]} -> -")

    if dry_run:
        if to_remove or changed:
            print(f"[DRY-RUN] {object_type} {object_name} "
                  f"remove (recorded, will remove)={to_remove} "
                  f"kept (customer-owned)={changed}")
        for k in to_remove:
            report_cert(k)
        return (0, [], {})

    removed = 0
    errors: List[str] = []
    still_delivered: Dict[str, Optional[str]] = {}
    for k in to_remove:
        try:
            unassign_tag(spark, object_type, object_name, k)
            removed += 1
            report_cert(k)
        except Exception as e:
            if is_missing_object_error(e, column_alter=object_type == "COLUMN"):
                raise UcObjectMissing(object_type, object_name) from None
            msg = (system_tag_error(CERT_ERROR_REMOVE, object_type, object_name, k, e)
                   if k in SYSTEM_TAG_KEYS else
                   f"Failed to remove tag {k} from {object_type} {object_name}: {e}")
            print(f"[WARN] {msg}")
            errors.append(msg)
            still_delivered[k] = delivered[k]
    return (removed, errors, still_delivered)


@dataclass
class SyncResult:
    updated: int = 0
    removed: int = 0
    errors: List[str] = field(default_factory=list)
    delivered: DeliveryState = field(
        default_factory=lambda: {t: {} for t in DELIVERY_OBJECT_TYPES}
    )
    # Objects not tagged on purpose, with the reason. They don't fail the run.
    skipped: List[str] = field(default_factory=list)
    # Linked objects the run tried to tag, and those of them UC reported as not found.
    # When every one is missing, the run fails (see all_linked_objects_missing).
    linked_attempted: int = 0
    linked_missing: List[str] = field(default_factory=list)
    # Not-found counts to store (see MissingRuns), for the records kept this run.
    missing_runs: MissingRuns = field(
        default_factory=lambda: {t: {} for t in DELIVERY_OBJECT_TYPES}
    )
    # Objects ("TYPE fqn") that had at least one tag error this run.
    failed_objects: List[str] = field(default_factory=list)
    # Things worth a look that did not stop a tag from being written.
    warnings: List[str] = field(default_factory=list)
    # System tag certification status: what the run sets, changes and removes (the same
    # lines in a dry run), and the values set outside Ontos that were left alone.
    cert_report: List[str] = field(default_factory=list)
    cert_drift: List[str] = field(default_factory=list)


def certification_summary(result: SyncResult, dry_run: bool, partial: bool) -> List[str]:
    """The run output's certification status section: changes, failed writes, drift."""
    heading = "would be" if dry_run else "were"
    lines = [f"Certification status: {len(result.cert_report)} change(s) {heading} made"]
    lines += [f"  - {item}" for item in result.cert_report]
    failed = [e for e in result.errors if e.startswith(CERT_ERROR_PREFIX)]
    if failed:
        lines.append(f"Certification status: {len(failed)} write(s) failed (not made)")
        lines += [f"  - {item}" for item in failed]
    if result.cert_drift:
        lines.append(f"Certification status drift: {len(result.cert_drift)} object(s) have a "
                     f"different value in Unity Catalog (left as is)")
        lines += [f"  - {item}" for item in result.cert_drift]
    if partial:
        # A --limit run passes no delivery record to the reconcile (nothing is removed),
        # so a value the job set earlier looks like one set outside it.
        lines.append("  Note: --limit is set, so the job's earlier writes aren't known this "
                     "run: a value it set before is listed as drift. Run without --limit "
                     "for an exact report.")
    return lines


def all_linked_objects_missing(result: SyncResult) -> bool:
    """True when the run tried linked objects and UC reported every one as not found.

    That is what a renamed or deleted catalog (or a link set pointing at the wrong
    workspace) looks like: nothing is synced, so the run must not end green. Unlinked
    objects with a record don't count: those are often just dropped tables.
    """
    return result.linked_attempted > 0 and (
        len(result.linked_missing) == result.linked_attempted
    )


# Unity Catalog documents no column tag DDL for a metric view's dimensions and measures:
# ALTER VIEW has no ALTER COLUMN clause, and neither ALTER TABLE ... ALTER COLUMN nor
# SET TAG ON COLUMN names metric views. Their fields are left untagged until the job
# writes metric view tags with a documented statement.
METRIC_VIEW_TABLE_TYPE = "METRIC_VIEW"
MISSING_OBJECT_SKIP_REASON = "not found in Unity Catalog"
METRIC_VIEW_FIELD_SKIP_REASON = (
    "metric view field; Unity Catalog documents no column tag DDL for metric views"
)


def _table_type(ws: WorkspaceClient, table_fqn: str) -> Optional[str]:
    """Unity Catalog table type of ``table_fqn``, or None when it can't be read."""
    try:
        table_type = ws.tables.get(full_name=table_fqn).table_type
    except Exception as e:
        print(f"[WARN] Could not read the table type of {table_fqn}: {e}")
        return None
    value = getattr(table_type, "value", table_type)
    return value if isinstance(value, str) else None


def read_cleanup_legacy_status(engine: Engine) -> Dict[str, Any]:
    """Read legacy cleanup status from app_settings."""
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT value FROM app_settings WHERE key = "
                    "'uc_tag_sync_cleanup_legacy_status'"
                )
            ).first()
            if row and row[0]:
                return json.loads(row[0])
    except Exception:
        pass
    return {}


def mark_cleanup_legacy_checked(engine: Engine, dry_run: bool = False) -> None:
    """Mark that we've checked for legacy tags (first-run log done)."""
    if dry_run:
        return
    try:
        status = read_cleanup_legacy_status(engine)
        status["checked_first_run"] = True
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app_settings (key, value, updated_at) "
                    "VALUES (:key, :value, CURRENT_TIMESTAMP) "
                    "ON CONFLICT (key) DO UPDATE "
                    "SET value = EXCLUDED.value, updated_at = "
                    "CURRENT_TIMESTAMP"
                ),
                {
                    "key": "uc_tag_sync_cleanup_legacy_status",
                    "value": json.dumps(status),
                },
            )
    except Exception:
        pass


def mark_cleanup_legacy_done(engine: Engine) -> None:
    """Mark that legacy cleanup has been performed (one-time)."""
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app_settings (key, value, updated_at) "
                    "VALUES (:key, :value, CURRENT_TIMESTAMP) "
                    "ON CONFLICT (key) DO UPDATE "
                    "SET value = EXCLUDED.value, updated_at = "
                    "CURRENT_TIMESTAMP"
                ),
                {
                    "key": "uc_tag_sync_cleanup_legacy_status",
                    "value": json.dumps({"cleanup_done": True}),
                },
            )
    except Exception:
        pass


def _build_desired_set(
    datasets: List[DatasetTagInfo],
    direct: "DirectLinkInfos",
    current: Optional[DeliveryState] = None,
) -> Dict[Tuple[str, str], bool]:
    """Build set of (object_type, fqn) pairs that currently have desired tags.

    Returns dict mapping (object_type, fqn) -> True for quick lookup.
    """
    desired: Dict[Tuple[str, str], bool] = {}

    # Tables from datasets
    for d in datasets:
        desired[(("TABLE", d.fqn.lower()))] = True

    # Tables from direct links
    for d in direct.tables:
        desired[("TABLE", d.fqn.lower())] = True

    # Schemas from direct links
    for schema_fqn in direct.schemas.keys():
        desired[("SCHEMA", schema_fqn.lower())] = True

    # Catalogs from direct links
    for catalog_fqn in direct.catalogs.keys():
        desired[("CATALOG", catalog_fqn.lower())] = True

    # Columns from direct links
    for col in direct.columns:
        desired[("COLUMN", col.fqn.lower())] = True

    # Everything this run delivered: inherited schema/catalog tags, contract columns
    for object_type, objects in (current or {}).items():
        for fqn in objects:
            desired[(object_type, fqn.lower())] = True

    return desired


def _missing_or_raise(error: Exception) -> None:
    """Swallow a not-found error (the catalog is gone: no tags), raise any other."""
    if not is_missing_object_error(error):
        raise error


def _bulk_read_prefixed_tags_per_catalog(
    spark: SparkSession,
    catalog: str,
    prefix: str,
) -> Dict[Tuple[str, str], Dict[str, Optional[str]]]:
    """Bulk read prefixed tags at all four levels for a catalog.

    Returns dict mapping (object_type, fqn) -> {tag_key: tag_value, ...}
    for all objects in this catalog with the given prefix. A catalog that doesn't exist
    has no tags; any other read error is raised, so the caller doesn't take a failed
    scan for a clean one.
    """
    result: Dict[Tuple[str, str], Dict[str, Optional[str]]] = {}

    # Read CATALOG tags
    try:
        catalog_tags = get_existing_prefixed_tags(spark, "CATALOG", catalog, prefix)
        if catalog_tags:
            result[("CATALOG", catalog.lower())] = catalog_tags
    except Exception as e:
        _missing_or_raise(e)

    # Read SCHEMA tags - need to query information_schema
    try:
        q = (
            f"SELECT schema_name, tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.schema_tags "
            f"WHERE catalog_name = '{catalog}'"
        )
        rows = spark.sql(q).collect()
        schemas_by_tag: Dict[str, Dict[str, Dict[str, Optional[str]]]] = {}
        for r in rows:
            schema_name = str(r["schema_name"]).lower()
            tag_name = str(r["tag_name"])
            if tag_name.startswith(prefix):
                tag_value = r["tag_value"]
                schema_fqn = f"{catalog.lower()}.{schema_name}"
                if (("SCHEMA", schema_fqn)) not in result:
                    result[("SCHEMA", schema_fqn)] = {}
                result[("SCHEMA", schema_fqn)][tag_name] = tag_value
    except Exception as e:
        _missing_or_raise(e)

    # Read TABLE tags
    try:
        q = (
            f"SELECT schema_name, table_name, tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.table_tags "
            f"WHERE catalog_name = '{catalog}'"
        )
        rows = spark.sql(q).collect()
        for r in rows:
            schema_name = str(r["schema_name"]).lower()
            table_name = str(r["table_name"]).lower()
            tag_name = str(r["tag_name"])
            if tag_name.startswith(prefix):
                tag_value = r["tag_value"]
                table_fqn = f"{catalog.lower()}.{schema_name}.{table_name}"
                if (("TABLE", table_fqn)) not in result:
                    result[("TABLE", table_fqn)] = {}
                result[("TABLE", table_fqn)][tag_name] = tag_value
    except Exception as e:
        _missing_or_raise(e)

    # Read COLUMN tags
    try:
        q = (
            f"SELECT schema_name, table_name, column_name, tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.column_tags "
            f"WHERE catalog_name = '{catalog}'"
        )
        rows = spark.sql(q).collect()
        for r in rows:
            schema_name = str(r["schema_name"]).lower()
            table_name = str(r["table_name"]).lower()
            column_name = str(r["column_name"]).lower()
            tag_name = str(r["tag_name"])
            if tag_name.startswith(prefix):
                tag_value = r["tag_value"]
                column_fqn = (
                    f"{catalog.lower()}.{schema_name}."
                    f"{table_name}.{column_name}"
                )
                if (("COLUMN", column_fqn)) not in result:
                    result[("COLUMN", column_fqn)] = {}
                result[("COLUMN", column_fqn)][tag_name] = tag_value
    except Exception as e:
        _missing_or_raise(e)

    return result


def handle_legacy_tag_cleanup(
    spark: SparkSession,
    engine: Engine,
    datasets: List[DatasetTagInfo],
    direct: "DirectLinkInfos",
    prefix: str,
    previous: Optional[DeliveryState],
    cleanup_enabled: bool,
    is_partial_read: bool,
    dry_run: bool = False,
    current: Optional[DeliveryState] = None,
) -> Tuple[int, List[str]]:
    """Handle optional cleanup of legacy tags (delivered before this feature).

    ``current`` is what this run delivered: every object in it keeps its tags,
    including schemas and catalogs that inherit tags from their tables.

    When cleanup_enabled is False and this is first full run, log candidates
    for operator review and mark "checked" so we don't repeat.
    When cleanup_enabled is True, remove legacy tags from unlinked objects
    (only default prefix, only in catalogs this instance links, only when not
    already done, only on full run).

    Returns (removed_count, errors).
    Errors mean cleanup did not complete; caller should not mark done.
    """
    default_prefix = "x_ontos_"

    # Only works with default prefix
    if cleanup_enabled and prefix != default_prefix:
        msg = f"[WARN] --cleanup_legacy_tags only works with default prefix "
        msg += f"'{default_prefix}', not '{prefix}'. Refusing cleanup."
        print(msg)
        return (0, [msg])

    # Collect linked catalogs
    linked_catalogs = set()
    for d in datasets:
        linked_catalogs.add(d.catalog.lower())

    if not linked_catalogs:
        return (0, [])

    removed_count = 0
    errors: List[str] = []

    cleanup_status = read_cleanup_legacy_status(engine)

    # Only proceed if: cleanup_enabled && full run && not already done && previous is readable
    if cleanup_enabled:
        if is_partial_read:
            print("[INFO] --limit is set: legacy tag cleanup skipped on partial runs")
            return (0, [])
        if previous is None:
            print("[INFO] Previous delivery state unavailable: legacy cleanup skipped")
            return (0, [])
        if cleanup_status.get("cleanup_done"):
            print("[INFO] Legacy cleanup already completed; skipping")
            return (0, [])

        # Build current desired set
        desired = _build_desired_set(datasets, direct, current)

        print(f"[INFO] Cleaning up legacy tags with prefix '{default_prefix}'...")

        # For each catalog, find and remove candidates
        for cat in linked_catalogs:
            try:
                # Bulk read all prefixed tags at all levels
                existing_tags = _bulk_read_prefixed_tags_per_catalog(
                    spark, cat, default_prefix
                )

                # Find candidates: objects with prefix tags but NO current link
                # and tags NOT already recorded in delivery state
                for (obj_type, fqn), tags_dict in existing_tags.items():
                    for tag_key in tags_dict.keys():
                        # Skip if object has current link (is in desired set)
                        if (obj_type, fqn) in desired:
                            continue

                        # Skip if tag already recorded in delivery state
                        # (those are handled by normal cleanup)
                        if (
                            obj_type in previous
                            and fqn in previous[obj_type]
                            and tag_key in previous[obj_type][fqn]
                        ):
                            continue

                        # This is a candidate for removal
                        try:
                            if dry_run:
                                print(
                                    f"[DRY-RUN] {obj_type} {fqn} remove="
                                    f"['{tag_key}']"
                                )
                            else:
                                unassign_tag(spark, obj_type, fqn, tag_key)
                                removed_count += 1
                                print(
                                    f"[INFO] Removed legacy tag '{tag_key}' "
                                    f"from {obj_type} {fqn}"
                                )
                        except Exception as e:
                            if not dry_run:
                                msg = (
                                    f"Failed to remove legacy tag '{tag_key}' from "
                                    f"{obj_type} {fqn}: {e}"
                                )
                                print(f"[WARN] {msg}")
                                errors.append(msg)

            except Exception as e:
                # Catalog might not exist, log but continue
                msg = f"Error reading tags for catalog {cat}: {e}"
                print(f"[WARN] {msg}")
                errors.append(msg)

        # Mark done only if no errors
        if not dry_run and not errors:
            mark_cleanup_legacy_done(engine)
            print(
                f"[INFO] Legacy cleanup complete: {removed_count} tags removed"
            )
        elif errors:
            print(
                f"[WARN] Legacy cleanup had {len(errors)} error(s); will retry "
                f"next run"
            )

    # Flag off: log candidates on first full run and mark "checked"
    elif not cleanup_enabled and not is_partial_read and previous is not None:
        if not cleanup_status.get("checked_first_run"):
            # First full run without cleanup: scan and log candidates
            desired = _build_desired_set(datasets, direct, current)
            candidates_found = 0
            candidate_samples: List[str] = []
            scan_failed = False

            for cat in linked_catalogs:
                try:
                    existing_tags = _bulk_read_prefixed_tags_per_catalog(
                        spark, cat, default_prefix
                    )

                    for (obj_type, fqn), tags_dict in existing_tags.items():
                        for tag_key in tags_dict.keys():
                            # Skip if in desired set or already in delivery state
                            if (obj_type, fqn) in desired:
                                continue
                            if (
                                obj_type in previous
                                and fqn in previous[obj_type]
                                and tag_key in previous[obj_type][fqn]
                            ):
                                continue

                            candidates_found += 1
                            if len(candidate_samples) < 5:
                                candidate_samples.append(
                                    f"{obj_type} {fqn}: {tag_key}"
                                )

                except Exception as e:
                    # Not marked checked: the next full run scans again.
                    msg = f"Legacy tag scan of catalog {cat} failed: {e}"
                    print(f"[WARN] {msg}")
                    errors.append(msg)
                    scan_failed = True

            if candidates_found > 0:
                sample_str = ", ".join(candidate_samples[:5])
                print(
                    f"[INFO] Found {candidates_found} legacy tags with prefix "
                    f"'{default_prefix}'"
                )
                print(f"[INFO]   Samples: {sample_str}")
                print(
                    f"[INFO] Run with --cleanup_legacy_tags=true to remove them"
                )

            # Mark "checked" so we don't repeat this scan
            if not dry_run and not scan_failed:
                mark_cleanup_legacy_checked(engine, dry_run=dry_run)

    return (removed_count, errors)


def sync_tags(
    ws: WorkspaceClient,
    spark: SparkSession,
    datasets: List[DatasetTagInfo],
    direct: "DirectLinkInfos",
    tag_sync_configs: List[Dict[str, Any]],
    ownership: Union[str, TagOwnership],
    previous: Optional[DeliveryState],
    dry_run: bool = False,
    verbose: bool = False,
    partial: bool = False,
    result: Optional[SyncResult] = None,
    object_done: Optional[Callable[[SyncResult], None]] = None,
    missing_runs: Optional[MissingRuns] = None,
    cert_source_of_truth: bool = False,
) -> SyncResult:
    """Reconcile UC tags for every linked object, then clean up lost links.

    ownership is the keys the configs produce by name (see TagOwnership); it only
    reports the customer's tags under those keys, nothing is removed by name. previous
    is what the last run delivered (None when it can't be read).

    A full run removes what previous says was delivered to an object (with the value
    still the delivered one), and cleans up the objects that lost their links. A partial
    run (``partial``, a --limit read) removes nothing and skips that cleanup, but keeps
    every record previous holds so the state is not lost.

    ``result`` is filled as the run goes, so a caller that passes it can still save what
    was delivered when the run stops part way (see with_unvisited_records). An error on
    one object is counted and the run goes on; that object keeps its previous record.
    ``object_done`` is called after each object (see DeliveryStateWriter.object_done).
    ``missing_runs`` holds the not-found counts the last full run stored: a full run
    with a readable state counts on, and drops a record once it reaches
    MISSING_RUNS_BEFORE_DROP.
    """
    if result is None:
        result = SyncResult()
    # Only a full run that read the state counts runs in a row an object is missing.
    counting = not partial and previous is not None and not isinstance(
        previous, CorruptDeliveryState)

    def skip_missing(object_type: str, fqn: str,
                     written: Optional[Dict[str, Optional[str]]] = None,
                     linked: bool = False) -> None:
        # Only the object type and name are logged: the SDK error text can carry paths.
        print(f"[WARN] Skipped {object_type} {fqn}: {MISSING_OBJECT_SKIP_REASON}")
        result.skipped.append(f"{object_type} {fqn}: {MISSING_OBJECT_SKIP_REASON}")
        if linked:
            result.linked_missing.append(f"{object_type} {fqn}")
        # UC can't tell a dropped object from one the job can't see (e.g. a catalog
        # not bound to the workspace). Keep what an earlier run delivered there, and
        # what this run wrote before the object went missing (``written``), so the
        # tags are still removed once the object is reachable again.
        recorded = (previous or {}).get(object_type, {}).get(fqn, {})
        if recorded and not written and counting:
            runs = (missing_runs or {}).get(object_type, {}).get(fqn, 0) + 1
            if runs >= MISSING_RUNS_BEFORE_DROP:
                print(f"[INFO] Dropped the delivery record of {object_type} {fqn}: not "
                      f"found in {runs} runs in a row. Tags it recorded there, if the "
                      f"object comes back, are left as they are.")
                return
            result.missing_runs[object_type][fqn] = runs
        kept = {**recorded, **(written or {})}
        if kept:
            result.delivered[object_type][fqn] = kept

    def apply(
        object_type: str, fqn: str, desired: Dict[str, Optional[str]]
    ) -> Tuple[int, int]:
        result.linked_attempted += 1
        recorded = (previous or {}).get(object_type, {}).get(fqn, {})
        # A partial read may miss a table's contract or domain rows: its desired tags
        # are then incomplete, so nothing is removed (no record is passed). A state that
        # couldn't be read, or didn't parse, is unknown (None): nothing is removed, and a
        # tag that already has the desired value is not recorded (it may be the
        # customer's).
        unknown = previous is None or isinstance(previous, CorruptDeliveryState)
        delivered_before: Optional[Dict[str, Optional[str]]] = (
            None if unknown else {} if partial else recorded
        )
        ours: Dict[str, Optional[str]] = {}
        try:
            u, r, errs = reconcile_tags(ws, spark, object_type, fqn, desired, ownership,
                                        dry_run=dry_run,
                                        previously_delivered=delivered_before,
                                        delivered=ours,
                                        warnings=result.warnings,
                                        cert_source_of_truth=cert_source_of_truth,
                                        cert_report=result.cert_report,
                                        cert_drift=result.cert_drift)
        except UcObjectMissing:
            skip_missing(object_type, fqn, ours, linked=True)
            return 0, 0
        except Exception as e:
            # E.g. its information_schema can't be read: the rest of the run goes on,
            # and the object keeps the record of the previous run plus what this run
            # wrote before the error.
            msg = f"Failed to sync tags of {object_type} {fqn}: {e}"
            print(f"[WARN] {msg}")
            result.errors.append(msg)
            result.failed_objects.append(f"{object_type} {fqn}")
            result.delivered[object_type][fqn] = {**recorded, **ours}
            return 0, 0
        except BaseException:
            # Cancelled or killed part way (KeyboardInterrupt, SystemExit): what was
            # written is recorded before the caller saves the state.
            result.delivered[object_type][fqn] = {**recorded, **ours}
            raise
        result.updated += u
        result.removed += r
        result.errors.extend(errs)
        if errs:
            result.failed_objects.append(f"{object_type} {fqn}")
        # Only the tags the job holds on the object: a failed assignment isn't recorded.
        result.delivered[object_type].setdefault(fqn, {}).update(ours)
        if partial:
            # Nothing was removed on this partial read: the records the state holds for
            # this object stay as they are.
            for key, value in recorded.items():
                result.delivered[object_type][fqn].setdefault(key, value)
        return u, r

    def done() -> None:
        if object_done is not None:
            object_done(result)

    # Dataset-level
    for d in datasets:
        desired = build_desired_for_dataset(d, tag_sync_configs)
        if not desired:
            continue
        u, r = apply("TABLE", d.fqn, desired)
        done()
        if verbose:
            print(f"Dataset {d.fqn}: updated={u} removed={r}")

    # Aggregate parent desired values
    schema_desired, catalog_desired = aggregate_parent_desired(
        datasets,
        tag_sync_configs,
        direct_schema_desired={
            f: build_desired_for_links(l, tag_sync_configs)
            for f, l in direct.schemas.items()
        },
        direct_catalog_desired={
            f: build_desired_for_links(l, tag_sync_configs)
            for f, l in direct.catalogs.items()
        },
    )

    # Column-level (concepts linked directly to a UC column)
    table_types: Dict[str, Optional[str]] = {}
    for col in direct.columns:
        desired = build_desired_for_links(col.semantic_links, tag_sync_configs)
        if not desired:
            continue
        if col.table_fqn not in table_types:
            table_types[col.table_fqn] = _table_type(ws, col.table_fqn)
        if table_types[col.table_fqn] == METRIC_VIEW_TABLE_TYPE:
            result.skipped.append(f"COLUMN {col.fqn}: {METRIC_VIEW_FIELD_SKIP_REASON}")
            print(f"[INFO] Skipped COLUMN {col.fqn}: {METRIC_VIEW_FIELD_SKIP_REASON}")
            # Keep what an earlier run recorded there; the field is still linked.
            kept = (previous or {}).get("COLUMN", {}).get(col.fqn)
            if kept:
                result.delivered["COLUMN"][col.fqn] = dict(kept)
            continue
        u, r = apply("COLUMN", col.fqn, desired)
        done()
        if verbose:
            print(f"Column {col.fqn}: updated={u} removed={r}")

    # Schema-level
    for schema_fqn, desired in schema_desired.items():
        if desired:
            apply("SCHEMA", schema_fqn, desired)
            done()

    # Catalog-level
    for catalog_name, desired in catalog_desired.items():
        if desired:
            apply("CATALOG", catalog_name, desired)
            done()

    # Objects that had tags delivered last run but have no link now: nothing
    # above reconciles them, so remove what this job delivered there.
    if previous is None or partial:
        return result
    for object_type in DELIVERY_OBJECT_TYPES:
        for fqn, tags in previous.get(object_type, {}).items():
            if fqn in result.delivered[object_type]:
                continue
            try:
                r, errs, still_delivered = remove_delivered_tags(
                    spark, object_type, fqn, tags, dry_run=dry_run,
                    **({"cert_report": result.cert_report}
                       if any(k in SYSTEM_TAG_KEYS for k in tags) else {}),
                )
            except UcObjectMissing:
                skip_missing(object_type, fqn)
                continue
            except Exception as e:
                msg = f"Failed to clean up tags of {object_type} {fqn}: {e}"
                print(f"[WARN] {msg}")
                result.errors.append(msg)
                result.failed_objects.append(f"{object_type} {fqn}")
                result.delivered[object_type][fqn] = dict(tags)
                continue
            result.removed += r
            result.errors.extend(errs)
            if errs:
                result.failed_objects.append(f"{object_type} {fqn}")
            if still_delivered:
                result.delivered[object_type][fqn] = still_delivered
            if verbose:
                print(f"{object_type} {fqn} (no link left): removed={r}")
            done()
    return result


def aggregate_parent_desired(
    dataset_items: List[DatasetTagInfo],
    tag_sync_configs: List[Dict[str, Any]],
    direct_schema_desired: Optional[Dict[str, Dict[str, Optional[str]]]] = None,
    direct_catalog_desired: Optional[Dict[str, Dict[str, Optional[str]]]] = None,
) -> Tuple[Dict[str, Dict[str, Optional[str]]], Dict[str, Dict[str, Optional[str]]]]:
    """Aggregate tags for parent schema and catalog levels.

    For now, we aggregate all dataset tags to their parent levels.
    This could be made more sophisticated in the future.

    Args:
        dataset_items: List of dataset tag infos
        tag_sync_configs: Tag sync configuration
        direct_schema_desired: Optional tags from concepts linked directly to schemas
            (schema FQN -> tag dict); merged with the aggregated values
        direct_catalog_desired: Same, for catalogs (catalog name -> tag dict)

    Returns:
        Tuple of (schema_tags, catalog_tags) where each is a dict mapping FQN to tag dict
    """
    schema_to_tags: Dict[str, Dict[str, set]] = {}
    catalog_to_tags: Dict[str, Dict[str, set]] = {}
    # Maturity is a table tag: a schema or catalog doesn't get its tables' levels.
    # Nor is a domain presence tag: a schema's UC domain is assigned to the schema itself.
    # Certification status is a table tag too (a schema or catalog keeps its own status).
    parent_configs = [
        c for c in tag_sync_configs
        if not uses_asset_maturity(c) and not is_uc_domain_presence(c)
        and c.get("entity_type") != CERT_ENTITY_TYPE
    ]

    for d in dataset_items:
        schema_fqn = f"{d.catalog}.{d.schema}"

        # Build desired tags for this dataset
        desired = build_desired_for_dataset(d, parent_configs)

        # Aggregate to parent levels
        for tag_key, tag_value in desired.items():
            if tag_value:
                # Add to schema level
                schema_vals = schema_to_tags.setdefault(schema_fqn, {})
                schema_vals.setdefault(tag_key, set()).add(tag_value)

                # Add to catalog level
                catalog_vals = catalog_to_tags.setdefault(d.catalog, {})
                catalog_vals.setdefault(tag_key, set()).add(tag_value)

    # Fold in tags from concepts linked directly to a schema/catalog. They share the
    # aggregated tag keys, so values are unioned and the comma-joined result stays stable.
    for fqn, tags in (direct_schema_desired or {}).items():
        for tag_key, tag_value in tags.items():
            if tag_value:
                schema_to_tags.setdefault(fqn, {}).setdefault(tag_key, set()).add(tag_value)
    for fqn, tags in (direct_catalog_desired or {}).items():
        for tag_key, tag_value in tags.items():
            if tag_value:
                catalog_to_tags.setdefault(fqn, {}).setdefault(tag_key, set()).add(tag_value)

    # Collapse sets to comma-separated strings
    def collapse(map_in: Dict[str, Dict[str, set]]) -> Dict[str, Dict[str, Optional[str]]]:
        out: Dict[str, Dict[str, Optional[str]]] = {}
        for res, vals in map_in.items():
            m: Dict[str, Optional[str]] = {}
            for k, v in vals.items():
                if isinstance(v, set):
                    m[k] = ",".join(sorted(v)) if v else None
            out[res] = m
        return out

    return collapse(schema_to_tags), collapse(catalog_to_tags)


def build_desired_for_dataset(d: DatasetTagInfo, tag_sync_configs: List[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    """Build desired tags for a dataset based on configuration.

    Args:
        d: Dataset tag info
        tag_sync_configs: List of tag sync configuration dictionaries

    Returns:
        Dictionary of tag key -> value mappings
    """
    desired: Dict[str, Optional[str]] = {}

    for config in tag_sync_configs:
        entity_type = config.get("entity_type")

        if not entry_enabled(config):
            continue

        if is_uc_domain_presence(config):
            # One presence tag (no value) per UC-linked domain, keyed by its exact name.
            for key in uc_domain_tag_keys(d):
                desired[key] = None
            continue

        tag_key_format = config.get("tag_key_format", "")
        tag_value_format = config.get("tag_value_format", "")

        if entity_type == "semantic_assignment":
            # Create one tag per semantic link
            for link in d.semantic_links:
                variables = build_variables_for_dataset(d, link=link)
                tag_key = format_tag_string(tag_key_format, variables)
                tag_value = format_tag_string(tag_value_format, variables)

                if tag_key and tag_value:
                    # Sanitize key for UC constraints
                    tag_key = sanitize_tag_key(tag_key)
                    desired[tag_key] = tag_value

        elif entity_type == "data_domain":
            if d.domain_name:
                variables = build_variables_for_dataset(d)
                tag_key = format_tag_string(tag_key_format, variables)
                tag_value = format_tag_string(tag_value_format, variables)

                if tag_key and tag_value:
                    tag_key = sanitize_tag_key(tag_key)
                    desired[tag_key] = tag_value

                    # Additional (non-primary) domains are emitted as separate UC
                    # tags, one per assignment (PRD story 26). A UC securable holds
                    # one value per tag key, so each additional domain gets its own
                    # numbered key derived from the primary key (``data_domain_1``,
                    # ``data_domain_2``, ...) written after the primary. Names are
                    # sorted for deterministic key assignment. The running index skips
                    # any key already present in ``desired`` (e.g. one produced by
                    # another tag-sync config) so a numbered key never silently
                    # clobbers an unrelated tag.
                    idx = 1
                    for name in sorted(d.additional_domain_names):
                        additional_key = sanitize_tag_key(f"{tag_key}_{idx}")
                        while additional_key in desired:
                            idx += 1
                            additional_key = sanitize_tag_key(f"{tag_key}_{idx}")
                        desired[additional_key] = name
                        idx += 1

        elif entity_type == "data_contract":
            if d.contract_name:
                variables = build_variables_for_dataset(d)
                tag_key = format_tag_string(tag_key_format, variables)
                tag_value = format_tag_string(tag_value_format, variables)

                if tag_key and tag_value:
                    tag_key = sanitize_tag_key(tag_key)
                    desired[tag_key] = tag_value

        elif entity_type == "data_product":
            if d.product_name:
                variables = build_variables_for_dataset(d)
                tag_key = format_tag_string(tag_key_format, variables)
                tag_value = format_tag_string(tag_value_format, variables)

                if tag_key and tag_value:
                    tag_key = sanitize_tag_key(tag_key)
                    desired[tag_key] = tag_value

        elif entity_type == CERT_ENTITY_TYPE:
            # A table with no status gets no tag (the value variable is None).
            variables = build_variables_for_dataset(d)
            tag_key = format_tag_string(tag_key_format, variables)
            tag_value = format_tag_string(tag_value_format, variables)
            if tag_key and tag_value:
                desired[sanitize_tag_key(tag_key, system_ok=True)] = tag_value

        elif entity_type == "asset":
            if d.asset_type_name:
                variables = build_variables_for_dataset(d)
                order = variables["ASSET.MATURITY_ORDER"]
                # Asset types without levels (e.g. metric views): no threshold tag, so
                # the "not rated" case is not published as "false" and a tag written
                # before is removed by reconcile_tags like any tag no longer desired.
                applies = d.asset_type_name in MATURITY_ASSET_TYPES
                key_fmt = resolve_maturity_at_least(tag_key_format, order, applies)
                value_fmt = resolve_maturity_at_least(tag_value_format, order, applies)
                tag_key = format_tag_string(key_fmt, variables) if key_fmt else None
                tag_value = format_tag_string(value_fmt, variables) if value_fmt else None

                if tag_key and tag_value:
                    tag_key = sanitize_tag_key(tag_key)
                    desired[tag_key] = tag_value

    return desired


def with_unvisited_records(
    result: SyncResult, previous: Optional[DeliveryState]
) -> DeliveryState:
    """What the run delivered so far, plus the record of every object it didn't reach.

    An object it had already cleaned up gets its old record back, which is harmless:
    the next run finds nothing to remove.
    """
    state: DeliveryState = {
        object_type: dict(result.delivered.get(object_type, {}))
        for object_type in DELIVERY_OBJECT_TYPES
    }
    for object_type in DELIVERY_OBJECT_TYPES:
        for fqn, tags in (previous or {}).get(object_type, {}).items():
            state[object_type].setdefault(fqn, dict(tags))
    return state


# A full run saves the delivery state every CHECKPOINT_EVERY objects, so a run that is
# killed (no chance to save at the end) loses at most that many objects' records.
CHECKPOINT_EVERY = 50


class DeliveryStateWriter:
    """Saves the run's delivery state: at checkpoints during the run, and at the end.

    A full run that read the previous state replaces the record; otherwise the run's
    objects are merged into it. A stored state that didn't parse is backed up once,
    before the first save, and kept as it is when the backup fails.
    """

    def __init__(self, engine: Engine, previous: Optional[DeliveryState],
                 ownership: TagOwnership, is_partial_read: bool,
                 missing_runs: Optional[MissingRuns] = None):
        self.engine = engine
        self.previous = previous
        self.missing_runs_before: MissingRuns = missing_runs or {}
        self.ownership = ownership
        self.replace = previous is not None and not is_partial_read
        self.backed_up = False
        self.objects = 0

    def save(self, state: DeliveryState,
             missing_runs: Optional[MissingRuns] = None) -> Optional[str]:
        """Store ``state``. Returns an error message on failure."""
        if (self.replace and isinstance(self.previous, CorruptDeliveryState)
                and not self.backed_up):
            backup_error = backup_delivery_state(self.engine, self.previous.raw)
            if backup_error:
                return backup_error
            self.backed_up = True
        return save_delivery_state(self.engine, state, self.ownership.describe(),
                                   replace=self.replace, missing_runs=missing_runs)

    def save_part_way(self, result: SyncResult) -> Optional[str]:
        """Save mid-run: the objects not reached yet keep their previous record and
        not-found count."""
        state = with_unvisited_records(result, self.previous)
        counts: MissingRuns = {}
        for object_type, entries in state.items():
            before = self.missing_runs_before.get(object_type, {})
            now = result.missing_runs.get(object_type, {})
            visited = result.delivered.get(object_type, {})
            kept = {fqn: now.get(fqn) if fqn in visited else before.get(fqn)
                    for fqn in entries}
            counts[object_type] = {fqn: n for fqn, n in kept.items() if n}
        return self.save(state, counts)

    def save_at_end(self, result: SyncResult) -> Optional[str]:
        return self.save(result.delivered, result.missing_runs)

    def object_done(self, result: SyncResult) -> None:
        self.objects += 1
        if self.objects % CHECKPOINT_EVERY == 0:
            # A failed checkpoint is not fatal: the save at the end is tried again.
            self.save_part_way(result)


def _exit_on_sigterm(signum: int, _frame: Any) -> None:
    # A raised SystemExit runs the except / finally blocks, so the state is saved.
    raise SystemExit(128 + signum)


def main() -> None:
    # A certification that expires during the run still counts until the next run.
    run_started = datetime.now(timezone.utc)
    parser = argparse.ArgumentParser(description="Sync Ontos metadata to UC governed tags")
    parser.add_argument("--tag_sync_configs", type=str, default="[]")
    parser.add_argument("--prefix", type=str, default="x_ontos_")
    parser.add_argument("--dry_run", type=str, default="false")
    parser.add_argument("--default_catalog", type=str, default="")
    parser.add_argument("--default_schema", type=str, default="")
    parser.add_argument("--limit", type=str, default="")
    parser.add_argument("--verbose", type=str, default="false")
    parser.add_argument("--cleanup_legacy_tags", type=str, default="false")
    parser.add_argument("--lakebase_instance_name", type=str, required=True)
    parser.add_argument("--postgres_host", type=str, required=True)
    parser.add_argument("--postgres_db", type=str, required=True)
    parser.add_argument("--postgres_port", type=str, default="5432")
    parser.add_argument("--postgres_schema", type=str, default="public")
    # Telemetry parameters (passed from app)
    parser.add_argument("--product_name", type=str, default="ontos")
    parser.add_argument("--product_version", type=str, default="0.0.0")
    args, _ = parser.parse_known_args()

    # Parse tag sync configs
    tag_sync_configs = json.loads(args.tag_sync_configs) if args.tag_sync_configs else []

    # The tags this job manages: the keys its enabled configs produce. Each config owns
    # its own key, so keys with different spellings (ontos_domain, agent_readable) work.
    ownership = TagOwnership.from_configs(tag_sync_configs)
    for key, entity_types in sorted(duplicate_tag_keys(tag_sync_configs).items()):
        print(f"[WARN] Tag key {key} is produced by several configs "
              f"({', '.join(entity_types)}): on an object they both tag, the last one "
              f"listed wins. Give each config its own key.")

    dry_run: bool = args.dry_run.lower() in ("true", "1", "yes")
    default_catalog = args.default_catalog if args.default_catalog else None
    default_schema = args.default_schema if args.default_schema else None
    limit = int(args.limit) if args.limit and args.limit.isdigit() else None
    verbose = args.verbose.lower() in ("true", "1", "yes")
    cleanup_legacy = args.cleanup_legacy_tags.lower() in ("true", "1", "yes")

    print("=" * 80)
    print("UC Tag Sync workflow started")
    print("=" * 80)
    print(f"\nJob Parameters:")
    print(f"  Tag sync configs: {len(tag_sync_configs)} entity types")
    print(f"  Managed tag keys: {ownership.describe()}")
    print(f"  Dry run: {dry_run}")
    print(f"  Default catalog: {default_catalog}")
    print(f"  Default schema: {default_schema}")
    print(f"  Limit: {limit}")
    print(f"  Verbose: {verbose}")
    print(f"  Cleanup legacy tags: {cleanup_legacy}")
    print(f"  Lakebase instance name: {args.lakebase_instance_name}")

    # Initialize Workspace Client (needed for OAuth authentication)
    print("\nInitializing Databricks Workspace Client...")
    ws = WorkspaceClient(product=args.product_name,
                         product_version=args.product_version)
    print("✓ Workspace client initialized")

    # Connect to database using OAuth
    print("\nConnecting to database...")
    engine = create_engine_from_params(
        ws_client=ws,
        host=args.postgres_host,
        db=args.postgres_db,
        port=args.postgres_port,
        schema=args.postgres_schema,
        instance_name=args.lakebase_instance_name
    )
    print("✓ Database connection established successfully")

    # Initialize Spark
    print("\nInitializing Spark Session...")
    spark = SparkSession.builder.appName("UC-Tag-Sync").getOrCreate()
    print("✓ Spark session initialized")

    # Read from both data sources: contracts and assets
    print("\nReading contract-based metadata...")
    contract_rows = read_contracts_and_links(engine, limit=limit)
    contract_datasets = build_dataset_tag_infos(contract_rows, default_catalog,
                                                default_schema, now=run_started)
    print(f"  Found {len(contract_datasets)} datasets from contracts")

    print("Reading output ports without a contract...")
    port_rows = read_output_ports_without_contract(engine, limit=limit)
    port_datasets = build_output_port_tag_infos(port_rows, default_catalog, default_schema,
                                                now=run_started)
    print(f"  Found {len(port_datasets)} datasets from output ports without a contract")

    print("Reading asset-based metadata...")
    asset_rows = read_assets_and_links(engine, limit=limit)
    asset_datasets = build_asset_tag_infos(asset_rows, default_catalog,
                                           default_schema, now=run_started)
    print(f"  Found {len(asset_datasets)} datasets from assets")
    maturity_skipped: Dict[str, List[str]] = {}
    if maturity_configured(tag_sync_configs):
        print("Reading asset maturity levels...")
        maturity = read_asset_maturity(engine)
        maturity_skipped = attach_asset_maturity(asset_rows, asset_datasets, maturity)
        tagged = sum(1 for d in asset_datasets if d.asset_maturity_name)
        report_maturity_skips(maturity_skipped, tagged, verbose=verbose)

    cert_entry = certification_config(tag_sync_configs)
    cert_mapping = CertificationMapping.from_config(cert_entry)

    print("Reading direct UC links (catalog/schema/table/column)...")
    direct_rows = read_direct_uc_links(engine, limit=limit)
    direct = build_direct_link_infos(direct_rows, default_catalog, default_schema)
    print(
        f"  Found {len(direct.tables)} tables, {len(direct.columns)} columns, "
        f"{len(direct.schemas)} schemas, {len(direct.catalogs)} catalogs from "
        f"direct links"
    )

    datasets = merge_dataset_tag_infos(contract_datasets + port_datasets, asset_datasets,
                                       direct.tables)

    if uc_domain_presence_configured(tag_sync_configs):
        print("Reading the domains linked to Unity Catalog domains...")
        linked_domains = read_uc_linked_domain_names(engine)
        mark_uc_linked_domains(datasets, linked_domains)
        print(f"  {len(linked_domains)} linked domain(s)")
        for name in invalid_uc_domain_keys(datasets):
            print(f"[WARN] Domain {name!r} is linked to a UC domain but its name can't be "
                  f"a UC tag key: it gets no domain tag. Rename the domain.")

    if cert_entry is not None:
        counts = apply_certification_status(datasets, cert_mapping)
        print(f"Certification status: {counts[CERT_CERTIFIED]} certified, "
              f"{counts[CERT_DEPRECATED]} deprecated, {counts['unset']} unset "
              f"(min level {cert_mapping.min_level}, deprecated statuses "
              f"{sorted(cert_mapping.deprecated_statuses)}, Ontos is the source of truth: "
              f"{cert_mapping.source_of_truth})")

    print("\nReading the previous UC tag delivery state...")
    previous = read_delivery_state(engine)
    is_partial_read = limit is not None
    if previous is None:
        msg = "  Unavailable: tags on objects that lost their last link are not"
        print(f"{msg} removed this run")
    elif is_partial_read:
        print("  --limit is set: objects without a link are not cleaned up")
    else:
        count = sum(len(o) for o in previous.values())
        print(f"  {count} object(s) had tags delivered last run")

    print(f"\nProcessing {len(datasets)} datasets (merged)...")
    result = SyncResult()
    missing_runs = read_missing_runs(engine) if previous is not None else {}
    writer = DeliveryStateWriter(engine, previous, ownership, is_partial_read,
                                 missing_runs=missing_runs)
    sigterm_handled = True
    try:
        # A SIGTERM to the process is turned into SystemExit, so the state is saved.
        previous_sigterm = signal.signal(signal.SIGTERM, _exit_on_sigterm)
    except ValueError:
        sigterm_handled = False  # not on the main thread: no signal handler here
    try:
        sync_tags(
            ws,
            spark,
            datasets,
            direct,
            tag_sync_configs,
            ownership,
            previous=previous,
            dry_run=dry_run,
            verbose=verbose,
            partial=is_partial_read,
            result=result,
            object_done=None if dry_run else writer.object_done,
            missing_runs=missing_runs,
            cert_source_of_truth=cert_mapping.source_of_truth,
        )
    except BaseException:
        # Also a cancel, timeout or SIGTERM: the tags written so far must not be lost
        # from the state, or they are orphaned once their objects lose the link. Save
        # them with every record not reached.
        if not dry_run:
            writer.save_part_way(result)
        raise
    finally:
        if sigterm_handled:
            # None: the previous handler wasn't set from Python; restore the default.
            signal.signal(signal.SIGTERM,
                          signal.SIG_DFL if previous_sigterm is None else previous_sigterm)
    updated_total, removed_total = result.updated, result.removed
    all_errors: List[str] = list(result.errors)

    if not dry_run:
        save_error = writer.save_at_end(result)
        if save_error:
            all_errors.append(save_error)

    # Handle optional cleanup of legacy tags (from before delivery state tracking)
    print("\nHandling legacy tag cleanup...")
    legacy_removed, legacy_errors = handle_legacy_tag_cleanup(
        spark,
        engine,
        datasets,
        direct,
        legacy_cleanup_gate_prefix(tag_sync_configs, args.prefix),
        previous=None if is_partial_read or isinstance(previous, CorruptDeliveryState)
        else previous,
        cleanup_enabled=cleanup_legacy,
        is_partial_read=is_partial_read,
        dry_run=dry_run,
        current=result.delivered,
    )
    removed_total += legacy_removed
    all_errors.extend(legacy_errors)

    print("\n" + "=" * 80)
    msg = f"Summary: updated={updated_total} removed={removed_total} errors="
    print(f"{msg}{len(all_errors)} skipped={len(result.skipped)} "
          f"missing={len(result.linked_missing)}/{result.linked_attempted} "
          f"failed_objects={len(result.failed_objects)} "
          f"warnings={len(result.warnings)}")
    if maturity_skipped:
        skipped_assets = sum(len(items) for items in maturity_skipped.values())
        print(f"Asset maturity: skipped={skipped_assets} (see 'Asset maturity' above)")
    all_missing = all_linked_objects_missing(result)
    if all_missing:
        print("!" * 80)
        print(f"[ERROR] None of the {result.linked_attempted} linked UC object(s) was "
              f"found in Unity Catalog, so nothing was synced. Check that the linked "
              f"catalogs still exist under these names and are bound to this "
              f"workspace.")
        print("!" * 80)

    if cert_entry is not None:
        print("")
        for line in certification_summary(result, dry_run=dry_run, partial=is_partial_read):
            print(line)

    if result.skipped:
        print(f"\n{len(result.skipped)} object(s) skipped (not errors):")
        for item in result.skipped:
            print(f"  - {item}")

    if result.warnings:
        print(f"\n{len(result.warnings)} warning(s) (tags written):")
        for item in result.warnings:
            print(f"  - {item}")

    if all_errors:
        print(f"\n{len(all_errors)} error(s) occurred during tag sync:")
        for err in all_errors:
            print(f"  - {err}")
        print("=" * 80)
        sys.exit(1)

    if all_missing:
        print("=" * 80)
        sys.exit(1)

    print("✓ UC Tag Sync workflow completed successfully!")
    print("=" * 80)


if __name__ == "__main__":
    main()


