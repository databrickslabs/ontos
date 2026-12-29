"""
Open Data Fabric (ODF) metadata chain: parsing, hash validation, projection.

EXPERIMENTAL and read-only. A dataset's metadata chain is an append-only list of
blocks, each naming its predecessor by hash. The block hash is a SHA3-256
multihash (multibase base16, ``f1620<64 hex>``) of the stored block object. This
module walks a chain from a head hash, recomputes every block hash over the raw
bytes it was given, checks the structural rules, and projects the events Ontos
maps (Seed, SetInfo, SetLicense, ExecuteTransform inputs) into a summary.

What is and is not covered:
- The hash check is over the raw bytes of the stored object, exactly what a
  FlatBuffers-encoded object needs. The decoder shipped here reads the JSON view
  of a block (``kamu log -o json`` shape); a FlatBuffers decoder is a separate
  ``BlockDecoder``. Hashes of a JSON view are NOT the ODF block hashes, so only
  raw stored objects validate against a real dataset.
- Validation proves integrity of the chain against a head hash obtained from a
  trusted source. ODF blocks carry no signature, so it does not prove authorship.
- Not checked yet: watermark monotonicity, data and checkpoint hashes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.common.manifest_hashing import MultihashError, decode_multihash, verify_multihash

# Events that only make sense for one dataset kind (ODF metadata-chain spec)
_ROOT_ONLY = frozenset({"AddData"})
_DERIVATIVE_ONLY = frozenset({"SetTransform", "ExecuteTransform"})
_DATASET_KINDS = frozenset({"Root", "Derivative"})

DEFAULT_MAX_BLOCKS = 5000


class OdfChainError(ValueError):
    """A chain that cannot be read or does not validate. ``code`` is stable and
    safe to return to a client; ``params`` never carry block content."""

    def __init__(self, code: str, **params: Any) -> None:
        self.code = code
        self.params = params
        super().__init__(code)


@dataclass(frozen=True)
class OdfBlock:
    hash: str
    prev_hash: Optional[str]
    sequence_number: int
    system_time: str
    event: Dict[str, Any]

    @property
    def kind(self) -> str:
        return self.event["kind"]


# raw stored object -> block fields (prevBlockHash, sequenceNumber, systemTime, event)
BlockDecoder = Callable[[bytes], Dict[str, Any]]
# block hash -> raw stored object
BlockFetcher = Callable[[str], bytes]


def decode_json_block(raw: bytes) -> Dict[str, Any]:
    """Decode the JSON view of a block. The event is ``{"kind": "<Name>", ...}``."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise OdfChainError("odf_block_undecodable") from exc
    if not isinstance(data, dict):
        raise OdfChainError("odf_block_undecodable")
    return data


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_block(block_hash: str, raw: bytes, decoder: BlockDecoder) -> OdfBlock:
    """Check the raw object against its hash, then decode it."""
    try:
        algorithm, _ = decode_multihash(block_hash)
        if algorithm != "sha3-256":
            raise OdfChainError("odf_hash_algorithm_unsupported", algorithm=algorithm)
        if not verify_multihash(raw, block_hash):
            raise OdfChainError("odf_block_hash_mismatch", block=block_hash)
    except MultihashError as exc:
        raise OdfChainError("odf_block_hash_invalid", block=str(block_hash)[:80]) from exc

    data = decoder(raw)
    event = data.get("event")
    prev = data.get("prevBlockHash")
    seq = data.get("sequenceNumber")
    time = data.get("systemTime")
    if (
        not isinstance(event, dict)
        or not isinstance(event.get("kind"), str)
        or not _is_int(seq)
        or seq < 0
        or not isinstance(time, str)
        or not (prev is None or isinstance(prev, str))
    ):
        raise OdfChainError("odf_block_malformed", block=block_hash)
    return OdfBlock(block_hash, prev, seq, time, event)


@dataclass(frozen=True)
class ValidatedChain:
    """Blocks oldest first (Seed at index 0) and the head hash they were checked from."""

    head: str
    blocks: Tuple[OdfBlock, ...]

    @property
    def head_block(self) -> OdfBlock:
        return self.blocks[-1]


def validate_chain(
    head: str,
    fetch: BlockFetcher,
    decoder: BlockDecoder = decode_json_block,
    max_blocks: int = DEFAULT_MAX_BLOCKS,
) -> ValidatedChain:
    """
    Walk the chain from ``head`` to the Seed, validating every block.

    Rules: each block's hash matches its bytes; the link and sequence numbers
    are consistent (each block's number is its successor's minus one, the first
    is 0); exactly one Seed, as block 0; the dataset kind is Root or Derivative
    and events only appear in the kind that allows them.
    """
    if max_blocks < 1:
        raise OdfChainError("odf_chain_limit_invalid")
    newest_first: List[OdfBlock] = []
    current: Optional[str] = head
    seen = set()
    while current is not None:
        if current in seen:
            raise OdfChainError("odf_chain_cycle")
        if len(newest_first) >= max_blocks:
            raise OdfChainError("odf_chain_too_long", limit=max_blocks)
        seen.add(current)
        block = parse_block(current, fetch(current), decoder)
        if newest_first:
            expected = newest_first[-1].sequence_number - 1
            if block.sequence_number != expected:
                raise OdfChainError("odf_sequence_mismatch", block=block.hash)
        newest_first.append(block)
        current = block.prev_hash

    blocks = tuple(reversed(newest_first))
    first = blocks[0]
    if first.sequence_number != 0 or first.kind != "Seed":
        raise OdfChainError("odf_seed_missing")
    if any(b.kind == "Seed" for b in blocks[1:]):
        raise OdfChainError("odf_seed_repeated")
    kind = first.event.get("datasetKind")
    if kind not in _DATASET_KINDS:
        raise OdfChainError("odf_dataset_kind_invalid")
    forbidden = _DERIVATIVE_ONLY if kind == "Root" else _ROOT_ONLY
    for b in blocks:
        if b.kind in forbidden:
            raise OdfChainError("odf_event_kind_mismatch", block=b.hash, event=b.kind)
    if not _dataset_did(first.event):
        raise OdfChainError("odf_seed_missing_id")
    return ValidatedChain(head=head, blocks=blocks)


def _dataset_did(obj: Dict[str, Any]) -> Optional[str]:
    """Kamu 0.274 renamed ``datasetId`` to ``datasetDid`` in generated types."""
    for key in ("datasetDid", "datasetId"):
        value = obj.get(key)
        if isinstance(value, str) and value.startswith("did:odf:"):
            return value
    return None


@dataclass(frozen=True)
class OdfDatasetSummary:
    """The ODF facts Ontos maps onto an asset. ``upstream_dataset_ids`` is
    parsed here and consumed by the lineage slice."""

    dataset_id: str
    kind: str
    head: str
    head_sequence_number: int
    block_count: int
    created_at: str
    last_updated_at: str
    description: Optional[str] = None
    keywords: Tuple[str, ...] = ()
    license: Optional[Dict[str, str]] = None
    upstream_dataset_ids: Tuple[str, ...] = ()
    watermark: Optional[str] = None


_LICENSE_FIELDS = ("shortName", "name", "spdxId", "websiteUrl")


def summarize(chain: ValidatedChain) -> OdfDatasetSummary:
    """Project a validated chain: the latest SetInfo / SetLicense win, upstream
    inputs are the datasets seen in ExecuteTransform ``queryInputs``."""
    seed = chain.blocks[0].event
    description: Optional[str] = None
    keywords: Tuple[str, ...] = ()
    license_: Optional[Dict[str, str]] = None
    upstream: Dict[str, None] = {}
    watermark: Optional[str] = None

    for block in chain.blocks[1:]:
        event = block.event
        if block.kind == "SetInfo":
            desc = event.get("description")
            description = desc if isinstance(desc, str) and desc else None
            kws = event.get("keywords")
            keywords = tuple(k for k in kws if isinstance(k, str)) if isinstance(kws, list) else ()
        elif block.kind == "SetLicense":
            license_ = {
                f: event[f] for f in _LICENSE_FIELDS if isinstance(event.get(f), str)
            }
        elif block.kind in ("ExecuteTransform", "AddData"):
            if block.kind == "ExecuteTransform":
                for item in event.get("queryInputs") or []:
                    did = _dataset_did(item) if isinstance(item, dict) else None
                    if did:
                        upstream[did] = None
            wm = event.get("newWatermark")
            if isinstance(wm, str):
                watermark = wm

    head = chain.head_block
    return OdfDatasetSummary(
        dataset_id=_dataset_did(seed) or "",
        kind=seed["datasetKind"],
        head=chain.head,
        head_sequence_number=head.sequence_number,
        block_count=len(chain.blocks),
        created_at=chain.blocks[0].system_time,
        last_updated_at=head.system_time,
        description=description,
        keywords=keywords,
        license=license_,
        upstream_dataset_ids=tuple(upstream),
        watermark=watermark,
    )
