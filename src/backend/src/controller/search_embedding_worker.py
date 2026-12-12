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
that still fails is skipped: marked with its attempt count and the error class
name (never the endpoint's response or the text), and not retried until its
content changes. A 4xx is an input rejection: set aside at once, no retry. A
vector size that doesn't match the column fails the cycle without retry; the
work waits for the next run. If ``OUTAGE_STREAK`` rows in a row fail with no
answer in between, the endpoint is treated as down: that streak is not marked
and the cycle stops.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from src.common.logging import get_logger
from src.common.search_embeddings import (
    Embedder,
    EmbeddingSchemaMismatch,
    embedding_text,
    is_input_rejection,
    text_hash,
)

logger = get_logger(__name__)

MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (1.0, 4.0)  # slept before attempts 2 and 3
# Deviation from the pure per-row rule (kept by decision, #1096 review): three rows
# in a row that each fail with no answer in between usually mean the endpoint is down,
# not the rows. Without this, an outage would mark the whole backlog skipped in one
# cycle. The streak is left pending and the cycle pauses until the next run.
OUTAGE_STREAK = 3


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

        with self._session_factory() as db:  # committed: the lease, not a lock, holds the rows
            rows = repo.claim_pending_embeddings(db, self._batch_size, self._lease)
        if not rows:
            return 0
        outage: str | None = None
        try:
            model = getattr(self._embedder, "endpoint", "") or ""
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
                elif not texts[r["id"]].strip():
                    results.append({**res, "rejected": True})  # nothing to embed
                else:
                    todo.append(res)
            if todo:
                try:
                    vectors = self._call([texts[res["id"]] for res in todo])
                except EmbeddingSchemaMismatch:
                    raise
                except Exception:
                    # One call failed: find out row by row which text(s) it is.
                    alone, outage = self._embed_alone(todo, texts)
                    results.extend(alone)
                else:
                    results.extend(
                        {**res, "vector": vec} for res, vec in zip(todo, vectors, strict=True)
                    )
            with self._session_factory() as db:
                repo.store_embeddings(db, results, self._engine)
        finally:
            with self._session_factory() as db:
                repo.release_embedding_claims(db, [r["id"] for r in rows])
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
        """Each row on its own. Returns ``(results, outage_message)``. A row that
        exhausts its attempts is skipped, unless ``OUTAGE_STREAK`` skips come in a
        row with no answer between: then the endpoint is down, not the rows. That
        streak is dropped (left pending) and the rest of the batch isn't processed."""
        out: list[dict[str, Any]] = []
        streak: list[dict[str, Any]] = []
        for res in todo:
            done = self._embed_row(res, texts[res["id"]])
            if done.get("skipped"):
                streak.append(done)
                if len(streak) >= OUTAGE_STREAK:
                    return out, (
                        f"embedding endpoint unavailable: {OUTAGE_STREAK} documents failed in a row "
                        f"({done['reason']}); the rest stay pending for the next run"
                    )
            else:
                out.extend(streak)
                streak = []
                out.append(done)
        out.extend(streak)
        return out, None

    def _embed_row(self, res: dict[str, Any], text: str) -> dict[str, Any]:
        """One row: up to ``MAX_ATTEMPTS`` tries. A 4xx sets the row aside at once."""
        reason = "Error"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                (vector,) = self._call([text])
            except EmbeddingSchemaMismatch:
                raise
            except Exception as e:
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
            f"Search embedding: skipping a document after {MAX_ATTEMPTS} failed attempts ({reason})"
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
            time.sleep(self._debounce)  # coalesce a burst of upserts into one pass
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
