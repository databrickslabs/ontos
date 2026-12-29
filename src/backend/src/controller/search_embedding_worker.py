"""Background embedding of search documents (#1060).

Off the request path: upserts only bump ``updated_at`` (and wake the worker);
the worker leases rows whose embedding is missing or older than their content,
calls the endpoint with no transaction open, re-embeds only rows whose text
hash changed (others are just marked current), and stores the vectors if the
row wasn't edited meanwhile. Backfill of an existing catalog is the same loop,
so it resumes naturally after a restart; replicas skip each other's leases.
Endpoint errors leave rows pending and back off; search keeps answering
lexically meanwhile.

Per-row isolation (#1096): when a batch call fails, each row is retried alone,
up to ``MAX_ATTEMPTS`` tries with ``RETRY_BACKOFF_SECONDS`` between them. A row
that still fails is skipped (marked with its attempt count and the error class
name, never the endpoint's response or the text, and not retried until its
content changes), but only once the endpoint has answered after that failure:
the next row in the batch, or a one-word probe. Until then a failure may be an
outage, so it isn't held against the row. A 4xx is an input rejection: set
aside at once, no retry. 401/403/404/408/429 say nothing about the text: the
batch is deferred at once (left pending, the cycle backs off), with no per-row
tries. A vector size that doesn't match the column fails the cycle without
retry; the work waits for the next run.

Rows are pending per embedding model (``embedding_model``): switching
``SEARCH_EMBEDDING_ENDPOINT``, or bumping ``SEARCH_EMBEDDING_MODEL_VERSION``,
re-embeds every row, even at the same size.
"""
from __future__ import annotations

import math
import threading
from collections.abc import Callable
from typing import Any

from src.common.logging import get_logger
from src.common.search_embeddings import (
    Embedder,
    EmbeddingSchemaMismatch,
    embedding_text,
    is_endpoint_unavailable,
    is_input_rejection,
    text_hash,
)

logger = get_logger(__name__)

MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (1.0, 4.0)  # slept before attempts 2 and 3
# Deviation from the pure per-row rule (kept by decision, #1096 review): failing rows
# are only skipped once the endpoint answers after them. After ``OUTAGE_STREAK``
# failures in a row (or at the end of the batch) the worker probes the endpoint
# with ``PROBE_TEXT``; no answer means it is down, not the rows: the failures stay
# pending and the cycle pauses until the next run. Without this, an outage would
# mark the backlog skipped, and a one-row batch (one edit) would be skipped at once.
OUTAGE_STREAK = 3
PROBE_TEXT = "search"


class EmbeddingWorker:
    def __init__(
        self,
        session_factory: Callable,
        engine: Any,
        embedder: Embedder,
        *,
        batch_size: int = 32,
        poll_seconds: float = 60.0,
        debounce_seconds: float = 2.0,
        max_backoff_seconds: float = 300.0,
        lease_seconds: float = 300.0,
        sleep: Callable[[float], Any] | None = None,
    ):
        self._session_factory = session_factory
        self._engine = engine
        self._embedder = embedder
        self._batch_size = max(1, int(batch_size))
        self._poll = poll_seconds
        self._debounce = debounce_seconds
        self._max_backoff = max_backoff_seconds
        self._lease = lease_seconds
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._sleep_fn = sleep  # tests inject a recorder; default waits so stop() interrupts
        self.embedded = 0
        self.unchanged = 0
        self.rejected = 0
        self.skipped = 0
        self.failed_batches = 0
        self.last_error: str | None = None

    # --- lifecycle -------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="search-embeddings", daemon=True)
        self._thread.start()
        self._wake.set()  # backfill whatever is pending at startup
        logger.info("Search embedding worker started.")

    def stop(self, timeout: float | None = None) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def serves(self, engine: Any, embedder: Any) -> bool:
        """Whether this worker writes with ``engine`` and ``embedder`` (else replace it)."""
        keys = ("name", "embedding_dim", "vector_index_method")
        return self._embedder is embedder and all(
            getattr(self._engine, k, None) == getattr(engine, k, None) for k in keys
        )

    @property
    def model(self) -> str:
        """The model rows are embedded with; keys the pending queue. The endpoint name,
        plus SEARCH_EMBEDDING_MODEL_VERSION when set (``DatabricksEmbedder.model_key``)."""
        return (getattr(self._embedder, "model_key", None)
                or getattr(self._embedder, "endpoint", "") or "")

    def notify(self) -> None:
        """Documents changed: embed them soon (debounced)."""
        self._wake.set()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            out = {
                "embedded": self.embedded, "unchanged": self.unchanged, "rejected": self.rejected,
                "skipped": self.skipped, "failed_batches": self.failed_batches,
                "last_error": self.last_error,
            }
        out["endpoint"] = self._embedder.stats.snapshot()
        return out

    # --- work ------------------------------------------------------------
    def run_batch(self) -> int:
        """Process one batch; returns the number of rows handled (0 = nothing pending)."""
        from src.repositories import search_repository as repo

        model = self.model
        with self._session_factory() as db:  # committed: the lease, not a lock, holds the rows
            rows = repo.claim_pending_embeddings(db, self._batch_size, self._lease, model=model)
        if not rows:
            return 0
        outage: str | None = None
        try:
            texts = {
                r["id"]: embedding_text(r["title"], r["description"], r["aux_text"])
                for r in rows
            }
            hashes = {i: text_hash(t, model) for i, t in texts.items()}
            results, todo = [], []
            for r in rows:
                res = {"id": r["id"], "updated_at": r["updated_at"], "hash": hashes[r["id"]]}
                if r["has_embedding"] and r["embedding_hash"] == res["hash"]:
                    results.append(res)                    # unchanged: mark current
                elif r["embedding_hash"] == repo.REJECTED_HASH_PREFIX + res["hash"]:
                    results.append({**res, "rejected": True})  # same text, same model: still out
                elif r.get("embedding_error") and r["embedding_hash"] == res["hash"]:
                    # Skipped before for this text and model; only another column changed.
                    results.append({**res, "skipped": True, "reason": r["embedding_error"],
                                    "attempts": r.get("embedding_attempts") or MAX_ATTEMPTS})
                elif not texts[r["id"]].strip():
                    results.append({**res, "rejected": True})  # nothing to embed
                else:
                    todo.append(res)
            if todo:
                try:
                    vectors = self._call([texts[res["id"]] for res in todo])
                except EmbeddingSchemaMismatch:
                    raise
                except Exception as e:
                    if is_endpoint_unavailable(e):
                        outage = _unavailable(e)           # nothing to do with the texts
                    else:
                        # One call failed: find out row by row which text(s) it is.
                        alone, outage = self._embed_alone(todo, texts)
                        results.extend(alone)
                else:
                    results.extend(
                        {**res, "vector": vec} for res, vec in zip(todo, vectors, strict=True)
                    )
            with self._session_factory() as db:
                repo.store_embeddings(db, results, self._engine, model=model)
        finally:
            try:
                with self._session_factory() as db:
                    repo.release_embedding_claims(db, [r["id"] for r in rows])
            except Exception as e:
                # Don't mask the error that got here; the lease expires on its own.
                logger.warning(f"Search embedding: could not release claims ({type(e).__name__})")
        with self._lock:
            self.embedded += sum(1 for r in results if r.get("vector") is not None)
            self.rejected += sum(1 for r in results if r.get("rejected"))
            self.skipped += sum(1 for r in results if r.get("skipped"))
            self.unchanged += sum(
                1 for r in results
                if r.get("vector") is None and not r.get("rejected") and not r.get("skipped")
            )
        if outage:
            raise RuntimeError(outage)  # _loop counts it and backs off
        return len(rows)

    def _call(self, texts: list[str]) -> list[list[float]]:
        """One endpoint call. Raises ``EmbeddingSchemaMismatch`` when the vectors
        don't fit the stored column: retrying the same call can't fix that."""
        vectors = self._embedder.embed(texts)
        if any(not math.isfinite(x) for v in vectors for x in v):
            # pgvector refuses NaN/inf; storing it would fail the whole batch every cycle.
            raise RuntimeError("embedding endpoint returned a non-finite vector component")
        # zip() in run_batch would silently leave the missing rows pending
        # at the head of the queue.
        if len(vectors) != len(texts):
            raise RuntimeError(
                f"embedding endpoint returned {len(vectors)} vectors for {len(texts)} texts"
            )
        dim = int(getattr(self._engine, "embedding_dim", 0) or 0)
        if dim and any(len(v) != dim for v in vectors):
            raise EmbeddingSchemaMismatch(
                f"embedding endpoint returned {len(vectors[0])}-dim vectors but "
                f"search_documents.embedding is {dim}-dim; the embedding cycle stops and the "
                "documents stay pending until the model (SEARCH_EMBEDDING_ENDPOINT / "
                "SEARCH_EMBEDDING_DIM) and the column agree"
            )
        return vectors

    def _embed_alone(
        self, todo: list[dict[str, Any]], texts: dict[str, str],
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Each row on its own. Returns ``(results, outage_message)``.

        A row that exhausts its attempts is held back until the endpoint answers
        after it (the next row, or ``PROBE_TEXT`` after ``OUTAGE_STREAK`` failures
        or at the end of the batch); then it is skipped. If the probe gets no
        answer, the endpoint is down: the held rows stay pending and the rest of
        the batch isn't processed. 401/403/404/408/429 stop at once the same way."""
        out: list[dict[str, Any]] = []
        held: list[dict[str, Any]] = []
        for res in todo:
            done = self._embed_row(res, texts[res["id"]])
            if done.get("unavailable"):
                return out, done["reason"]
            if not done.get("skipped"):
                out.extend(held)        # the endpoint answered after them: their own failures
                held = []
                out.append(done)
                continue
            held.append(done)
            if len(held) >= OUTAGE_STREAK:
                down = self._probe(len(held))
                if down:
                    return out, down
                out.extend(held)
                held = []
        if held:
            down = self._probe(len(held))
            if down:
                return out, down
            out.extend(held)
        return out, None

    def _probe(self, failed: int) -> str | None:
        """None when the endpoint answers a trivial text, else the outage message."""
        try:
            self._call([PROBE_TEXT])
        except EmbeddingSchemaMismatch:
            raise
        except Exception as e:
            return (
                f"embedding endpoint unavailable ({type(e).__name__}): {failed} document(s) "
                "failed and a probe got no answer; they stay pending for the next run"
            )
        return None

    def _embed_row(self, res: dict[str, Any], text: str) -> dict[str, Any]:
        """One row: up to ``MAX_ATTEMPTS`` tries. A 4xx sets the row aside at once;
        401/403/404/408/429 return ``unavailable`` at once (not the row's fault)."""
        reason = "Error"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if attempt > 1 and self._stop.is_set():
                # Shutting down: the backoff no longer waits, so further tries would burn
                # the attempts at once. Leave the row pending instead.
                return {**res, "unavailable": True,
                        "reason": "embedding worker stopping; the batch stays pending"}
            try:
                (vector,) = self._call([text])
            except EmbeddingSchemaMismatch:
                raise
            except Exception as e:
                if is_endpoint_unavailable(e):
                    return {**res, "unavailable": True, "reason": _unavailable(e)}
                if is_input_rejection(e):
                    logger.warning(f"Search embedding: endpoint rejected a document, skipping it: {e}")
                    return {**res, "rejected": True}
                reason = type(e).__name__
                logger.warning(
                    f"Search embedding: attempt {attempt}/{MAX_ATTEMPTS} failed ({reason})"
                )
                if attempt < MAX_ATTEMPTS:
                    self._pause(RETRY_BACKOFF_SECONDS[attempt - 1])
            else:
                return {**res, "vector": vector}
        logger.warning(
            f"Search embedding: a document failed {MAX_ATTEMPTS} attempts ({reason}); "
            "skipping it once the endpoint answers"
        )
        return {**res, "skipped": True, "reason": reason, "attempts": MAX_ATTEMPTS}

    def _pause(self, seconds: float) -> None:
        if self._sleep_fn is not None:
            self._sleep_fn(seconds)
        else:
            self._stop.wait(seconds)

    def run_until_idle(self, max_batches: int | None = None) -> dict[str, Any]:
        """Drain pending rows synchronously (tests, admin backfill). Raises on endpoint errors."""
        n = 0
        while max_batches is None or n < max_batches:
            if not self.run_batch():
                break
            n += 1
        return {**self.stats(), "batches": n}

    def _loop(self) -> None:
        backoff = 0.0
        while not self._stop.is_set():
            self._wake.wait(timeout=self._poll)
            self._wake.clear()
            if self._stop.is_set():
                break
            if self._stop.wait(self._debounce):  # coalesce a burst of upserts into one pass
                break
            try:
                handled = 0
                while not self._stop.is_set():
                    n = self.run_batch()
                    if not n:
                        break
                    handled += n
                if handled:
                    logger.info(f"Search embeddings: {handled} documents processed; {self.stats()}")
                backoff = 0.0
            except Exception as e:
                with self._lock:
                    self.failed_batches += 1
                    self.last_error = str(e)
                backoff = min(self._max_backoff, max(5.0, backoff * 2))
                logger.warning(f"Search embedding batch failed (retrying in {backoff:.0f}s): {e}")
                self._stop.wait(backoff)
                self._wake.set()


def _unavailable(error: BaseException) -> str:
    return (
        f"embedding endpoint unavailable (HTTP {getattr(error, 'status_code', '?')}, "
        f"{type(error).__name__}); the batch stays pending for the next run"
    )
