"""Durable job execution; confirmation and live authorization precede remote writes.

The job identity performs transport, while an exact active SCIM user reconstructed
from the server-confirmed actor supplies current Ontos/source authorization. No
browser payload, token or persisted permission boolean is accepted as authority.
"""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
import hashlib
from pathlib import Path
import threading
from types import SimpleNamespace
from weakref import WeakValueDictionary

from sqlalchemy import text
from starlette.requests import Request

from src.common.config import get_settings
from src.common.knowledge_composer import canonical_hash, compose
from src.common.knowledge_policy import PublicationPolicy
from src.common.knowledge_remote import KnowledgeRemote
from src.models.knowledge_publications import PublicationConfig
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo

_mutexes = WeakValueDictionary()
_mutex_guard = threading.Lock()
MAX_ATTEMPTS = 3


class ExecutionRefused(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@contextmanager
def _publication_lock(db, publication_id):
    """A session lock on a dedicated connection survives application commits."""
    bind = db.get_bind()
    if bind.dialect.name == 'sqlite':
        key = (str(bind.url), publication_id)
        with _mutex_guard:
            lock = _mutexes.setdefault(key, threading.Lock())
        acquired = lock.acquire(blocking=False)
        try:
            yield (lambda: None) if acquired else None
        finally:
            if acquired:
                lock.release()
        return
    if bind.dialect.name != 'postgresql':
        raise ExecutionRefused('publication_lock_unavailable')
    engine = getattr(bind, 'engine', bind)
    key = int.from_bytes(hashlib.sha256(('knowledge-publication:' + publication_id).encode()).digest()[:8],
                         'big', signed=True)
    connection = engine.connect().execution_options(isolation_level='AUTOCOMMIT')
    acquired = False
    try:
        acquired = bool(connection.execute(text('SELECT pg_try_advisory_lock(:key)'), {'key': key}).scalar())
        def heartbeat():
            if connection.closed or connection.invalidated:
                raise ExecutionRefused('publication_lock_lost')
            connection.execute(text('SELECT 1'))
        yield heartbeat if acquired else None
    finally:
        try:
            if acquired and not connection.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': key}).scalar():
                connection.invalidate()
        except Exception:
            connection.invalidate()
            raise
        finally:
            connection.close()


def _live_sources(db, client, actor, config):
    """No cached user lookup or permissive implicit-group fallback in a job."""
    from src.common.asset_access import user_has_feature
    from src.common.features import FeatureAccessLevel
    from src.common.knowledge_sources import load_source
    from src.controller.authorization_manager import AuthorizationManager
    from src.controller.settings_manager import SettingsManager
    from src.models.users import UserInfo

    if not actor or any(c in actor for c in '\\"\r\n'):
        raise ExecutionRefused('actor_identity_unavailable')
    matches = list(client.users.list(filter=f'userName eq "{actor}"',
                                   attributes='id,userName,displayName,emails,groups,active'))
    if len(matches) != 1 or not matches[0].id:
        raise ExecutionRefused('actor_identity_unavailable')
    principal = client.users.get(matches[0].id)
    if (principal.active is not True or principal.user_name != actor or principal.groups is None
            or any(not group.display for group in principal.groups)):
        raise ExecutionRefused('actor_identity_unavailable')
    user = UserInfo(email=actor, username=actor, user=principal.display_name,
                    ip=None, groups=[group.display for group in principal.groups])
    settings_manager = SettingsManager(db, get_settings(), client)
    state = SimpleNamespace(settings_manager=settings_manager,
                            authorization_manager=AuthorizationManager(settings_manager))
    kinds = {ref.entity_type for ref in config.sources}
    if kinds & {'asset', 'data_product'}:
        from src.controller.data_products_manager import DataProductsManager
        state.data_products_manager = DataProductsManager(db, client)
    if 'asset' in kinds:
        from src.controller.assets_manager import AssetsManager
        state.assets_manager = AssetsManager()
    if 'data_contract' in kinds:
        from src.controller.data_contracts_manager import DataContractsManager
        state.data_contracts_manager = DataContractsManager(Path(__file__).resolve().parents[1] / 'data')
    if 'ontology_concept' in kinds:
        from src.controller.semantic_models_manager import SemanticModelsManager
        state.semantic_models_manager = SemanticModelsManager(db)
    request = Request({'type': 'http', 'headers': [], 'app': SimpleNamespace(state=state)})
    if not user_has_feature(request, user, 'knowledge-publisher', FeatureAccessLevel.READ_WRITE):
        raise ExecutionRefused('actor_permission_denied')

    async def collect():
        return [await load_source(request, db, user, ref) for ref in config.sources]
    return asyncio.run(collect())


def _validate(db, row, revision, client):
    settings = get_settings()
    config = PublicationConfig.model_validate(revision.config)
    if (not settings.KNOWLEDGE_PUBLISHING_ENABLED or not settings.KNOWLEDGE_ACCOUNT_ID
            or config.destination.account_id != settings.KNOWLEDGE_ACCOUNT_ID
            or row.account_id != config.destination.account_id or row.domain != config.destination.domain):
        raise ExecutionRefused('destination_unavailable')
    if (not revision.confirmed_at or revision.confirmed_by != row.created_by
            or not revision.confirmed_by or revision.confirmed_hash != revision.plan_hash):
        raise ExecutionRefused('confirmation_required')
    stored = revision.plan
    if (stored.get('plan_hash') != revision.plan_hash
            or canonical_hash({k: v for k, v in stored.items() if k != 'plan_hash'}) != revision.plan_hash):
        raise ExecutionRefused('publication_plan_corrupt')
    fresh = compose(config, _live_sources(db, client, revision.confirmed_by, config))
    if fresh != stored:
        raise ExecutionRefused('publication_sources_changed')
    if any(issue['blocking'] for issue in fresh['issues']):
        raise ExecutionRefused('publication_invalid')
    # Use the same action binding as the confirming manager, including retries
    # whose create checkpoint has since populated remote_name.
    action = 'adopt' if config.operation == 'adopt' else (
        'create' if not row.remote_name or (revision.checkpoint or {}).get('page') else 'update')
    policy = PublicationPolicy(db)
    if revision.policy_fingerprint != policy.fingerprint(action, row.domain):
        raise ExecutionRefused('policy_changed')
    policy.ensure_approved(action, row.id, row.domain,
                           {**stored, 'requester': revision.confirmed_by}, revision.workflow_execution_ids)
    if config.delivery_modes != ['direct']:
        raise ExecutionRefused('delivery_mode_unavailable')
    if config.operation != 'create_or_update':
        raise ExecutionRefused('operation_unavailable')
    if row.remote_name and not (revision.checkpoint or {}).get('page'):
        raise ExecutionRefused('conditional_update_unavailable')
    if len(stored['links']) > 100:
        raise ExecutionRefused('link_batch_limit')
    return config


def _record(row, revision):
    return {'id': row.id, 'revision': revision.revision, 'status': revision.status,
            'remote_name': row.remote_name, 'error_code': revision.error_code,
            'checkpoint': deepcopy(revision.checkpoint or {})}


def execute_queued(db, publication_id, client):
    """Execute a confirmed durable ID. Commit each returned remote identity.

    All writers of running revisions must honor the publication lock/state guard.
    A database outage after remote success propagates; recovery retries the same
    account+caller-scoped request ID. No automatic remote rollback or deletion.
    """
    with _publication_lock(db, publication_id) as acquired:
        if not acquired:
            return {'id': publication_id, 'status': 'running', 'error_code': 'publication_busy'}
        db.expire_all()
        row = repo.get(db, publication_id, lock=True)
        if row is None:
            raise ExecutionRefused('publication_not_found')
        revision = repo.revision(db, row)
        if row.status == revision.status == 'succeeded':
            return _record(row, revision)
        if row.status not in {'queued', 'running', 'failed', 'partial'} or revision.status != row.status:
            raise ExecutionRefused('publication_not_queued')
        number, revision_id = row.current_revision, revision.id
        if revision.attempt >= MAX_ATTEMPTS:
            row.status = revision.status = 'partial' if row.remote_name or revision.checkpoint else 'failed'
            revision.error_code = 'attempt_limit'
            repo.event(db, row, 'execution_exhausted', revision.confirmed_by or row.created_by,
                       code='attempt_limit')
            db.commit()
            return _record(row, revision)

        def current():
            acquired()
            db.expire_all()
            latest = repo.get(db, publication_id, lock=True)
            rev = repo.revision(db, latest) if latest else None
            if (latest is None or latest.current_revision != number or rev.id != revision_id
                    or latest.status != 'running' or rev.status != 'running'):
                raise ExecutionRefused('publication_superseded')
            return latest, rev

        row.status = revision.status = 'running'
        revision.attempt += 1
        revision.error_code = None
        db.commit()
        remote = KnowledgeRemote(client)
        remote_started = False
        try:
            row, revision = current()
            config = _validate(db, row, revision, client)
            # Preflight every link before creating a Page; unknown types/scopes
            # must not leave avoidable remote partial state.
            types = {'external_url': 'ASSET_TYPE_EXTERNAL_URL', 'page': 'ASSET_TYPE_ACCOUNT_PAGE',
                     'table': 'ASSET_TYPE_UC_TABLE', 'dashboard': 'ASSET_TYPE_WORKSPACE_DASHBOARD',
                     'genie_space': 'ASSET_TYPE_WORKSPACE_GENIE_AGENT', 'notebook': 'ASSET_TYPE_WORKSPACE_NOTEBOOK',
                     'app': 'ASSET_TYPE_WORKSPACE_APP', 'query': 'ASSET_TYPE_WORKSPACE_DBSQL_QUERY'}
            links = []
            for link in revision.plan['links']:
                if link['target_type'] != 'external_url' or not link.get('asset_scope_id'):
                    raise ExecutionRefused('link_target_unavailable')
                # Linked native targets need separate live actor visibility
                # evidence; job-SP access alone must not expose private assets.
                if link['asset_scope_id'] != config.destination.account_id:
                    raise ExecutionRefused('link_scope_mismatch')
                target = link['target']
                if link['target_type'] == 'page':
                    target = target.removeprefix('pages/')
                links.append((link['category'], {'asset_type': types[link['target_type']],
                              'asset_scope_id': link['asset_scope_id'], 'asset_id': target}))

            def checkpoint(event):
                latest, rev = current()
                progress = deepcopy(rev.checkpoint or {})
                if event['operation'] == 'create_page':
                    page = event['page']
                    if latest.remote_name and latest.remote_name != page['name']:
                        raise ExecutionRefused('remote_identity_changed')
                    latest.remote_name = page['name']
                    latest.baseline = {key: page.get(key) for key in rev.plan['update_mask']}
                    progress['page'] = deepcopy(event)
                elif event['operation'] == 'create_link':
                    existing = list(latest.owned_links or [])
                    if not any(item.get('name') == event['link']['name'] for item in existing):
                        latest.owned_links = existing + [{**event['link'], 'ownership': 'unknown'}]
                    progress.setdefault('links', {})[link_key] = deepcopy(event)
                rev.checkpoint = progress
                repo.event(db, latest, 'remote_checkpoint', rev.confirmed_by,
                           operation=event['operation'])
                db.commit()

            if not row.remote_name:
                remote_started = True
                remote.create_page(revision.plan['page'], revision.request_id, checkpoint=checkpoint)
            row, revision = current()
            # A retry token returns current content, not necessarily the original
            # payload; do not silently overwrite drift or claim a changed Page.
            observed = remote.get_page(row.remote_name)
            if any(observed.get(key) != value for key, value in revision.plan['page'].items()):
                raise ExecutionRefused('remote_content_unverified')
            for category, target in links:
                row, revision = current()
                _validate(db, row, revision, client)
                link_key = canonical_hash({'category': category, **target})
                if link_key in (revision.checkpoint or {}).get('links', {}):
                    continue
                remote_started = True
                remote.create_link(row.remote_name + '/asset-link-categories/' + category,
                                   target, checkpoint=checkpoint)
            row, revision = current()
            row.status = revision.status = 'succeeded'
            revision.error_code = None
            repo.event(db, row, 'execution_succeeded', revision.confirmed_by,
                       remote_state=observed.get('state'), observation='observed')
            db.commit()
            return _record(row, revision)
        except Exception as exc:
            db.rollback()
            # Do not clobber a superseding revision or cancellation after a
            # persistence failure. Failure to persist propagates to the job.
            db.expire_all()
            row = repo.get(db, publication_id, lock=True)
            if row is None or row.current_revision != number:
                raise
            revision = repo.revision(db, row)
            if revision.id != revision_id or row.status != 'running':
                raise
            has_remote = bool(row.remote_name or revision.checkpoint or remote_started)
            row.status = revision.status = 'partial' if has_remote else 'failed'
            revision.error_code = getattr(exc, 'code', None) or 'publication_execution_failed'
            repo.event(db, row, 'execution_failed', revision.confirmed_by or row.created_by,
                       code=revision.error_code, remote_outcome='unknown' if remote_started else 'not_started')
            db.commit()
            return _record(row, revision)
