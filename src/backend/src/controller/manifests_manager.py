"""Signed Data Product Manifests: seal, chain, keys, read and verify (PRD #997, slice S2).

Rules live in ``docs/decisions/manifest-canonicalization-hashing-signing.md``:

- one hash chain per ``version_family_id``; a seal of unchanged content returns the
  existing manifest (dedupe, Decision 5);
- the private key comes from a ``SigningKeyProvider`` and is never stored; the app keeps
  the public keys only, as append-only events (Decision 7);
- the signed key list and the chain checkpoint are issued when read (Decisions 7, 9).

Sealing here is manual and fail-closed: errors propagate (``CanonicalizationError`` ->
422, ``KeyProviderError`` -> 503, ``ManifestError`` by code). The lifecycle hooks and the
seal state they leave behind come with the seal-on-publish slice.
"""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.common import manifest_envelope as env
from src.common.api_errors import CodedValueError
from src.common.config import Settings
from src.common.logging import get_logger
from src.common.manifest_assets import UnityCatalogAssetDigester, compare_assets
from src.common.manifest_builder import (
    ManifestBuilder,
    ManifestDefinition,
    ManifestEvidence,
)
from src.common.manifest_canonicalization import CanonicalizationError
from src.common.manifest_signing import (
    DatabricksSecretKeyProvider,
    KeyProviderError,
    LocalDevKeyProvider,
    SigningKey,
    SigningKeyProvider,
    is_local_env,
)
from src.db_models.manifests import DataProductManifestDb
from src.repositories.manifests_repository import ManifestsRepository, manifests_repo

logger = get_logger(__name__)

PRODUCT_ENTITY_TYPE = 'data_product'
STATUS_RANK = {'active': 0, 'retired': 1, 'revoked': 2}
_APPEND_RETRIES = 2


class ManifestError(CodedValueError):
    """A manifest request that can't be served; ``code`` says why."""

    code = 'manifest_error'

    def __init__(self, code: str, message: str, **params: Any):
        super().__init__(message, **params)
        self.code = code


class SigningKeyRevokedError(KeyProviderError):
    """The key the provider returns was revoked: sealing stops until a new one is set."""

    code = 'signing_key_revoked'


class SigningKeyRetiredError(KeyProviderError):
    """The key the provider returns was retired (an older secret restored): it isn't
    reactivated, sealing stops until a new key is set."""

    code = 'signing_key_retired'


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _now() -> str:
    return _iso(datetime.now(timezone.utc))


def _score(percent: Any) -> str:
    """A quality score as a two-decimal fraction string ("0.95"), never a float."""
    return str((Decimal(str(percent)) / 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def _is_sequence(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _signed_link(row: DataProductManifestDb) -> tuple:
    """``(sequence, previous_manifest_hash, manifest_hash)`` as the envelope signs them."""
    envelope = row.envelope or {}
    chain = envelope.get('chain') or {}
    return chain.get('sequence'), chain.get('previous_manifest_hash'), envelope.get(
        'manifest_hash')


def _signed_head(chain: List[DataProductManifestDb]) -> Optional[DataProductManifestDb]:
    """The manifest with the highest signed sequence (None for an empty chain)."""
    signed = [m for m in chain if _is_sequence(_signed_link(m)[0])]
    return max(signed, key=lambda m: _signed_link(m)[0]) if signed else None


def _columns_match_envelope(row: DataProductManifestDb) -> bool:
    """The row's lookup and chain columns equal what its envelope signs: a row edited in
    place (re-sequenced, re-linked, re-keyed) is not what was sealed."""
    envelope = row.envelope or {}
    sequence, previous, manifest_hash = _signed_link(row)
    return (
        row.manifest_hash == manifest_hash
        and row.sequence == sequence
        and row.previous_manifest_hash == previous
        and row.key_id == (envelope.get('signature') or {}).get('key_id')
        and row.content_hash == envelope.get('content_hash'))


class ManifestsManager:
    """Builds, signs, stores and verifies the manifests of Data Products."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        data_products_manager: Any,
        data_contracts_manager: Any,
        workspace_client_factory: Any = None,
        key_provider: Optional[SigningKeyProvider] = None,
        repo: ManifestsRepository = manifests_repo,
        asset_digester: Optional[UnityCatalogAssetDigester] = None,
    ):
        self._db = db
        self._settings = settings
        self._products = data_products_manager
        self._contracts = data_contracts_manager
        self._ws_factory = workspace_client_factory
        self._provider = key_provider
        self._repo = repo
        self._digester = asset_digester or UnityCatalogAssetDigester(workspace_client_factory)

    # -------------------------------------------------------------- guards

    def require_enabled(self) -> None:
        if not self._settings.MANIFEST_SIGNING_ENABLED:
            raise ManifestError(
                'signing_disabled', 'Manifest signing is disabled (MANIFEST_SIGNING_ENABLED).')

    def _key_provider(self) -> SigningKeyProvider:
        if self._provider is not None:
            return self._provider
        kind = (self._settings.MANIFEST_KEY_PROVIDER or '').strip().lower()
        if not kind:
            kind = 'local' if is_local_env(self._settings) else 'databricks_secrets'
        if kind == 'local':
            self._provider = LocalDevKeyProvider(self._settings)
        elif kind == 'databricks_secrets':
            if self._ws_factory is None:
                raise KeyProviderError(
                    'No workspace client for the Databricks Secrets key provider',
                    provider='databricks_secrets')
            try:
                workspace_client = self._ws_factory()
            except Exception as e:
                # Reported like a provider failure: the key list is still served unsigned
                raise KeyProviderError(
                    'No workspace client for the Databricks Secrets key provider',
                    provider='databricks_secrets') from e
            self._provider = DatabricksSecretKeyProvider(workspace_client, self._settings)
        else:
            raise KeyProviderError(
                f'Unknown MANIFEST_KEY_PROVIDER {kind!r}', provider=kind)
        return self._provider

    # ---------------------------------------------------------------- keys

    def _key_states(self) -> Dict[str, Dict[str, Any]]:
        """The current state of every known key: the highest-ranked event wins."""
        keys: Dict[str, Dict[str, Any]] = {}
        for event in self._repo.list_key_events(self._db):
            state = keys.setdefault(event.key_id, {
                'key_id': event.key_id, 'public_key': event.public_key, 'status': 'active',
                'created_at': None, 'retired_at': None, 'revoked_at': None, 'reason': None,
            })
            if event.status == 'active':
                state['created_at'] = _iso(event.created_at)
            elif event.status == 'retired':
                state['retired_at'] = _iso(event.created_at)
            elif event.status == 'revoked':
                state['revoked_at'] = _iso(event.created_at)
                state['reason'] = event.reason
            if STATUS_RANK[event.status] >= STATUS_RANK[state['status']]:
                state['status'] = event.status
        return keys

    def _append_key_event(self, **kwargs: Any) -> None:
        try:
            self._repo.add_key_event(self._db, **kwargs)
        except IntegrityError:
            # A concurrent writer recorded the same event first
            logger.debug('Key event %s/%s already recorded', kwargs['key_id'], kwargs['status'])

    def _signing_key(self) -> SigningKey:
        """The provider's key, registered as active (older active keys retire on rotation).
        A revoked or retired key is refused: a retired one is never reactivated."""
        key = self._key_provider().get_signing_key()
        public_key = env.b64url(key.public_key_bytes)
        states = self._key_states()
        if key.key_id not in states:
            self._append_key_event(key_id=key.key_id, public_key=public_key, status='active')
            for other in states.values():
                if other['status'] == 'active':
                    self._append_key_event(
                        key_id=other['key_id'], public_key=other['public_key'],
                        status='retired', reason='rotated')
        elif states[key.key_id]['status'] == 'revoked':
            raise SigningKeyRevokedError(
                f'Signing key {key.key_id} was revoked', provider=type(self._provider).__name__,
                key_id=key.key_id)
        elif states[key.key_id]['status'] == 'retired':
            raise SigningKeyRetiredError(
                f'Signing key {key.key_id} was retired', provider=type(self._provider).__name__,
                key_id=key.key_id)
        return key

    def _publisher(self, key: SigningKey) -> Dict[str, Any]:
        return {
            'instance': self._settings.DATABRICKS_APP_NAME,
            'workspace_id': self._settings.DATABRICKS_WORKSPACE_ID,
            'key_id': key.key_id,
        }

    def get_key_list(self) -> Dict[str, Any]:
        """The key list (Decision 7), signed with the current key, which it registers.

        When no key can sign (the provider's key was revoked, or the provider is down) the
        list is still served, unsigned, with ``signature_error`` naming why: it is where a
        verifier learns that a key was revoked, so it must not disappear with the key.
        """
        self.require_enabled()
        try:
            key = self._signing_key()
            self._db.commit()
        except KeyProviderError as e:
            logger.warning('Key list not signed: %s', e.code)
            key, error = None, e.code
        keys = sorted(self._key_states().values(), key=lambda k: k['key_id'])
        doc = {'keylist_version': env.KEYLIST_VERSION, 'keys': keys, 'issued_at': _now()}
        if key is None:
            return {**doc, 'signature': None, 'signature_error': error}
        return env.sign_document(doc, env.PREFIX_KEYLIST, key)

    def revoke_key(self, key_id: str, reason: str, revoked_by: Optional[str]) -> Dict[str, Any]:
        """Append a ``revoked`` event for a known key; revoking twice is refused."""
        self.require_enabled()
        state = self._key_states().get(key_id)
        if state is None:
            raise ManifestError('key_not_found', f'Unknown signing key {key_id}', key_id=key_id)
        if state['status'] == 'revoked':
            raise ManifestError(
                'key_already_revoked', f'Signing key {key_id} is already revoked', key_id=key_id)
        try:
            self._repo.add_key_event(
                self._db, key_id=key_id, public_key=state['public_key'], status='revoked',
                reason=reason, changed_by=revoked_by)
        except IntegrityError as e:
            # A concurrent revoke of the same key recorded it first
            raise ManifestError(
                'key_already_revoked', f'Signing key {key_id} is already revoked',
                key_id=key_id) from e
        self._db.commit()
        return self._key_states()[key_id]

    def _public_key_of(self, key_id: str) -> Optional[bytes]:
        state = self._key_states().get(key_id)
        return env.b64url_decode(state['public_key']) if state else None

    # ---------------------------------------------------------- definition

    def collect_content(self, product_id: str) -> Dict[str, Any]:
        """The ``(content, digests, subject)`` of the product's current state, from strict
        exports (a partial export is never sealed) with full read access to the product's
        compliance template values. Raises ``CanonicalizationError`` on a
        float or other value the ADR rejects."""
        from src.repositories.data_products_repository import data_product_repo
        from src.repositories.entity_domain_association_repository import entity_domain_repo
        from src.repositories.semantic_links_repository import entity_semantic_links_repo
        from src.repositories.data_contracts_repository import data_contract_repo
        from src.repositories.quality_repository import quality_items_repo

        row = data_product_repo.get(self._db, id=product_id)
        if row is None:
            raise ManifestError(
                'product_not_found', f'Data product {product_id} not found',
                product_id=product_id)
        from src.controller.compliance_template_exchange import ValuesReadAccess

        product = self._products.get_product(product_id)
        # A system serializer (as the product's Git file): the seal carries the compliance
        # template values whoever seals, so a change to them is content drift
        odps = self._products.build_odps_export(
            product_id, self._db, compliance_read=ValuesReadAccess(values=True), strict=True)

        odcs: Dict[str, Any] = {}
        for port in odps.get('outputPorts') or []:
            contract_id = port.get('contractId')
            if not contract_id or contract_id in odcs:
                continue
            contract = data_contract_repo.get_with_all(self._db, id=contract_id)
            if contract is None:
                raise ManifestError(
                    'contract_not_found',
                    f'Contract {contract_id} of an output port was not found',
                    contract_id=contract_id)
            odcs[contract_id] = self._contracts.build_odcs_from_db(
                contract, self._db, for_export=True)

        links = [
            {k: v for k, v in (('iri', l.iri), ('label', l.label)) if v}
            for l in entity_semantic_links_repo.list_for_entity(
                self._db, product_id, PRODUCT_ENTITY_TYPE)
        ]
        tags = [t.fully_qualified_name if t.assigned_value is None
                else f'{t.fully_qualified_name}={t.assigned_value}'
                for t in (product.tags or [])]
        domains = [
            {'id': d.domain_id, 'name': d.domain_name, 'primary': bool(d.is_primary)}
            for d in entity_domain_repo.get_domains_for_entity(
                self._db, entity_type=PRODUCT_ENTITY_TYPE, entity_id=product_id)
        ]
        team = odps.get('team') or {}
        definition = ManifestDefinition(
            product_id=row.id, version_family_id=row.version_family_id, version=row.version,
            parent_product_id=row.parent_product_id, name=row.name or '', odps=odps, odcs=odcs,
            semantic_links=links,
            owners={'members': team.get('members', [])} if team else {},
            tags=tags, domains=domains)

        _, _, by_dimension, _, _ = quality_items_repo.summarize_for_entity(
            self._db, entity_type=PRODUCT_ENTITY_TYPE, entity_id=product_id)
        evidence = ManifestEvidence(
            assets=self._asset_evidence(product),
            quality={dim: _score(score) for dim, score in by_dimension.items()})

        content, digests = ManifestBuilder.build_manifest_content(definition, evidence)
        return {
            'content': content, 'digests': digests.to_dict(),
            'subject': {'product_id': row.id, 'version_family_id': row.version_family_id,
                        'version': row.version},
        }

    def _asset_evidence(self, product: Any) -> List[Dict[str, Any]]:
        """One entry per output port: a Unity Catalog digest, or the port by reference."""
        return self._digester.digest_ports(product.outputPorts)

    # ---------------------------------------------------------------- seal

    def seal(
        self, product_id: str, sealed_by: Optional[str], seal_reason: str = 'manual'
    ) -> Dict[str, Any]:
        """Seal the product's current definition. Returns ``{manifest, created}``; ``created``
        is False when the latest manifest of the product already has this content and its
        key isn't revoked (after a revocation unchanged content is sealed again)."""
        self.require_enabled()
        if seal_reason not in env.SEAL_REASONS:
            raise ManifestError(
                'invalid_seal_reason', f'Unknown seal reason {seal_reason}', reason=seal_reason)
        collected = self.collect_content(product_id)
        key = self._signing_key()
        content_hash = env.hash_object(collected['content'])

        for attempt in range(_APPEND_RETRIES):
            latest = self._repo.get_latest_for_product(self._db, product_id)
            # A manifest signed by a revoked key never verifies again: seal afresh
            if (latest is not None and latest.content_hash == content_hash
                    and self._key_states().get(latest.key_id, {}).get('status') != 'revoked'):
                self._db.commit()
                return {'manifest': latest, 'created': False}
            head = self._repo.get_family_head(
                self._db, collected['subject']['version_family_id'])
            unsigned = env.build_manifest_envelope(
                subject=collected['subject'], content=collected['content'],
                digests=collected['digests'],
                sequence=0 if head is None else head.sequence + 1,
                previous_manifest_hash=None if head is None else head.manifest_hash,
                publisher=self._publisher(key), sealed_at=_now(), sealed_by=sealed_by,
                seal_reason=seal_reason)
            envelope = env.seal_manifest(unsigned, key)
            try:
                row = self._repo.add_manifest(self._db, envelope=envelope)
            except IntegrityError:
                # Lost the race for this chain position: retry once against the new head
                logger.info('Manifest chain race for product %s, attempt %d', product_id, attempt)
                continue
            self._db.commit()
            return {'manifest': row, 'created': True}
        raise ManifestError(
            'chain_conflict', 'The manifest chain changed while sealing; try again.',
            product_id=product_id)

    # -------------------------------------------------------- attestations

    def attest(
        self, product_id: str, attestation_type: str, manifest_hash: str,
        attested_by: Optional[str],
    ) -> Any:
        """Append a signed lifecycle attestation that references a stored manifest."""
        self.require_enabled()
        if attestation_type not in env.ATTESTATION_TYPES:
            raise ManifestError(
                'invalid_attestation_type', f'Unknown attestation type {attestation_type}',
                attestation_type=attestation_type)
        manifest = self._repo.get_manifest(self._db, manifest_hash)
        if manifest is None or manifest.product_id != product_id:
            # A manifest of another product is not this product's to attest
            raise ManifestError(
                'manifest_not_found', 'Manifest not found', manifest_hash=manifest_hash)
        key = self._signing_key()
        for attempt in range(_APPEND_RETRIES):
            head = self._repo.get_attestation_head(self._db, product_id)
            envelope = env.seal_attestation(
                attestation_type=attestation_type,
                subject={'product_id': product_id,
                         'version_family_id': manifest.version_family_id,
                         'version': manifest.version},
                manifest_hash=manifest_hash,
                sequence=0 if head is None else head.sequence + 1,
                previous_attestation_hash=None if head is None else head.attestation_hash,
                publisher=self._publisher(key), attested_at=_now(), attested_by=attested_by,
                key=key)
            try:
                row = self._repo.add_attestation(self._db, envelope=envelope)
            except IntegrityError:
                continue
            self._db.commit()
            return row
        raise ManifestError(
            'chain_conflict', 'The attestation chain changed; try again.', product_id=product_id)

    # ---------------------------------------------------------------- read

    def get_manifest(self, manifest_hash: str) -> DataProductManifestDb:
        self.require_enabled()
        row = self._repo.get_manifest(self._db, manifest_hash)
        if row is None:
            raise ManifestError(
                'manifest_not_found', 'Manifest not found', manifest_hash=manifest_hash)
        return row

    def list_attestations(self, manifest_hash: str) -> List[Any]:
        self.get_manifest(manifest_hash)
        return self._repo.list_attestations_for_manifest(self._db, manifest_hash)

    def get_chain(self, product_id: str) -> Dict[str, Any]:
        """The family chain of the product with its signed head checkpoint."""
        self.require_enabled()
        from src.repositories.data_products_repository import data_product_repo
        row = data_product_repo.get(self._db, id=product_id)
        if row is None:
            manifest = self._repo.get_latest_for_product(self._db, product_id)
            if manifest is None:
                raise ManifestError(
                    'product_not_found', f'Data product {product_id} not found',
                    product_id=product_id)
            family_id = manifest.version_family_id
        else:
            family_id = row.version_family_id
        chain = self._repo.list_family_chain(self._db, family_id)
        attestations = self._repo.list_attestations_for_product(self._db, product_id)
        return {
            'product_id': product_id,
            'version_family_id': family_id,
            'manifests': chain,
            'attestations': attestations,
            **self._checkpoint_or_error(family_id, chain),
        }

    def _checkpoint_or_error(
        self, family_id: str, chain: List[DataProductManifestDb]
    ) -> Dict[str, Any]:
        """The signed checkpoint, or ``checkpoint_error`` (a code) when no key can sign it:
        reading the chain doesn't depend on the key provider."""
        if _signed_head(chain) is None:
            return {'checkpoint': None, 'checkpoint_error': None}
        try:
            return {'checkpoint': self._checkpoint(family_id, chain), 'checkpoint_error': None}
        except KeyProviderError as e:
            logger.warning('Chain checkpoint not signed: %s', e.code)
            return {'checkpoint': None, 'checkpoint_error': e.code}

    def _checkpoint(self, family_id: str, chain: List[DataProductManifestDb]) -> Dict[str, Any]:
        """Signs the head's signed values (its envelope), not its row columns."""
        head_sequence, _, head_hash = _signed_link(_signed_head(chain))
        heads: Dict[str, Any] = {}
        for product_id in sorted({m.product_id for m in chain}):
            att = self._repo.get_attestation_head(self._db, product_id)
            if att is not None:
                heads[product_id] = {
                    'sequence': att.sequence, 'attestation_hash': att.attestation_hash}
        key = self._signing_key()
        self._db.commit()
        return env.sign_document({
            'checkpoint_version': env.CHECKPOINT_VERSION,
            'version_family_id': family_id,
            'sequence': head_sequence,
            'head_manifest_hash': head_hash,
            'attestation_heads': heads,
            'issued_at': _now(),
        }, env.PREFIX_CHECKPOINT, key)

    # -------------------------------------------------------------- verify

    def verify(self, manifest_hash: str, live: bool = False) -> Dict[str, Any]:
        """Independent flags (ADR Decision 9) for a stored manifest.

        The key comes from this instance's key list, so ``trust_anchor`` is ``instance``:
        same-instance authenticity only. ``verified`` is about the stored evidence (signature,
        hashes, chain, key not revoked). ``live`` re-reads the product and Unity Catalog and
        reports, beside it, ``content_drift`` (sections of the definition that differ),
        ``data_drift`` (table recreated, new Delta version) and ``schema_drift``.

        The chain checks run on the signed envelopes. ``chain_complete`` is ``complete`` when
        the stored family chain runs unbroken from sequence 0 to its signed head; a removed
        head can't be seen from the store itself (that is what the checkpoint is for)."""
        row = self.get_manifest(manifest_hash)
        envelope = row.envelope
        key_id = (envelope.get('signature') or {}).get('key_id', '')
        state = self._key_states().get(key_id)
        checks = env.check_manifest(
            envelope, env.b64url_decode(state['public_key']) if state else None)
        chain = self._repo.list_family_chain(self._db, row.version_family_id)
        head = _signed_head(chain)
        result: Dict[str, Any] = {
            'manifest_hash': manifest_hash,
            'product_id': row.product_id,
            'signature_valid': bool(checks['signature_valid']),
            'trust_anchor': 'instance' if state else 'none',
            'key_status': state['status'] if state else 'unknown',
            'manifest_hash_valid': checks['manifest_hash_valid'],
            'content_hash_valid': checks['content_hash_valid'],
            'columns_match_envelope': _columns_match_envelope(row),
            'chain_valid': self._chain_valid(chain, row),
            'chain_complete': (
                'complete' if head is not None and self._chain_valid(chain, head)
                else 'incomplete'),
            'is_head': head is not None and _signed_link(head)[2] == manifest_hash,
            'live': live,
            'content_drift': None,
            'data_drift': None,
            'schema_drift': None,
            'unavailable_assets': [],
        }
        if live:
            result['content_drift'] = self._content_drift(row)
            drift = compare_assets(
                row.envelope['content']['evidence']['assets'],
                lambda was: self._digester.digest(
                    was['port'], was['asset_type'], was['asset_identifier']))
            result['data_drift'] = drift['data_drift']
            result['schema_drift'] = drift['schema_drift']
            result['unavailable_assets'] = drift['unavailable']
        # Whether the stored evidence is sound; the drift flags are reported beside it
        result['verified'] = (
            result['signature_valid'] and result['manifest_hash_valid']
            and result['content_hash_valid'] and result['columns_match_envelope']
            and result['chain_valid']
            and result['key_status'] != 'revoked')
        return result

    @staticmethod
    def _chain_valid(chain: List[DataProductManifestDb], row: DataProductManifestDb) -> bool:
        """Up to ``row``, on the signed values of each envelope (never the row columns,
        which aren't signed): starts at sequence 0, consecutive, each link names its
        predecessor's ``manifest_hash``."""
        target_sequence, _, target_hash = _signed_link(row)
        if not _is_sequence(target_sequence):
            return False
        expected, previous_hash = 0, None
        links = sorted(
            (link for link in map(_signed_link, chain) if _is_sequence(link[0])),
            key=lambda link: link[0])
        for sequence, previous, manifest_hash in links:
            if sequence > target_sequence:
                break
            if sequence != expected or previous != previous_hash:
                return False
            expected, previous_hash = sequence + 1, manifest_hash
        return expected == target_sequence + 1 and previous_hash == target_hash

    def _content_drift(self, row: DataProductManifestDb) -> Dict[str, Any]:
        """Sections of the current definition that differ from the sealed digests."""
        try:
            current = self.collect_content(row.product_id)
        except (ManifestError, CanonicalizationError) as e:
            # The product can't be sealed as it is now (gone, or a float): not comparable
            return {'modified': None, 'sections': [], 'reason': e.code}
        except Exception:
            # A strict export that failed (dataset hierarchy): reported, not a 500
            logger.exception('Live content drift of %s not computed', row.product_id)
            return {'modified': None, 'sections': [], 'reason': 'export_failed'}
        sealed = row.envelope['digests']
        now = current['digests']
        sections = [s for s in ('odps', 'semantic_links', 'owners', 'tags') if sealed[s] != now[s]]
        # Domains have no section digest: compared on the sealed definition itself
        sealed_domains = row.envelope['content']['definition'].get('domains')
        if sealed_domains != current['content']['definition'].get('domains'):
            sections.append('domains')
        changed_odcs = sorted(
            cid for cid in set(sealed['odcs']) | set(now['odcs'])
            if sealed['odcs'].get(cid) != now['odcs'].get(cid))
        if changed_odcs:
            sections.append('odcs')
        modified = sealed['definition'] != now['definition']
        return {'modified': modified, 'sections': sections, 'contracts': changed_odcs}
