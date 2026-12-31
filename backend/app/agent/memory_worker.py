"""Asynchronous background memory consolidation worker (non-blocking post-turn task).

Distills durable sailing preferences from conversations (e.g. boat class, comfort with
wind-over-tide chop, favourite UK spots), scrubs all PII via ``PIIRedactor``, computes
a normalized semantic embedding vector, and persists to ``users/{uid}/memories`` in
Cloud Firestore without blocking the user-facing response stream.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from datetime import UTC, datetime

from app.config import Settings, get_settings
from app.observability.logging import get_logger
from app.observability.pii_redactor import get_pii_redactor
from app.storage.firestore_repo import (
    SailingMemoryRecord,
    SailingRepository,
    get_repository,
    new_id,
)

# Keywords indicating a durable sailor preference worth persisting in long-term memory
_MEMORY_SIGNAL_RE = re.compile(
    r"\b(prefer|hate|love|avoid|dinghy|yacht|laser|ilca|catamaran|skiff|chop|swell|gust|cold|tide|beginner|racing|cruising|cowes|solent|poole|plymouth|rutland|grafham|windermere)\b",
    re.IGNORECASE,
)


def compute_local_embedding(text: str, dims: int = 768) -> list[float]:
    """Compute a deterministic L2-normalized bag-of-trigrams embedding for offline/local vector search."""
    vec = [0.0] * dims
    normalized = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    tokens = normalized.split()
    if not tokens:
        return vec
    features: list[str] = list(tokens)
    for tok in tokens:
        if len(tok) >= 3:
            features.extend(tok[i : i + 3] for i in range(len(tok) - 2))
    for feat in features:
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:2], "big") % dims
        sign = 1.0 if (digest[2] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        return [round(v / norm, 6) for v in vec]
    return vec


class AsyncMemoryConsolidator:
    """Schedules and executes non-blocking memory consolidation tasks."""

    def __init__(
        self,
        repo: SailingRepository | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._repo = repo or get_repository(self._settings)
        self._redactor = get_pii_redactor(self._settings)
        self._logger = get_logger("agent.memory_worker")
        self._background_tasks: set[asyncio.Task[SailingMemoryRecord | None]] = set()

    def schedule_consolidation(self, uid: str, user_message: str, assistant_reply: str) -> bool:
        """Fire-and-forget async memory task if the turn contains durable sailing signals."""
        if not uid or not _MEMORY_SIGNAL_RE.search(user_message):
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        task = loop.create_task(
            self.consolidate_turn(uid=uid, user_message=user_message, assistant_reply=assistant_reply)
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return True

    async def consolidate_turn(self, uid: str, user_message: str, assistant_reply: str) -> SailingMemoryRecord | None:
        """Scrub PII, summarize sailing preference signal, embed, and persist to Firestore."""
        scrubbed_user = self._redactor.redact_text(user_message).strip()
        if not scrubbed_user or len(scrubbed_user) < 8:
            return None

        tags = sorted({m.group(1).lower() for m in _MEMORY_SIGNAL_RE.finditer(scrubbed_user)})
        summary = f"Sailor preference note: {scrubbed_user[:280]}"
        embedding = compute_local_embedding(summary, dims=768)

        record = SailingMemoryRecord(
            memory_id=f"mem_{new_id()}",
            uid=uid,
            summary=summary,
            tags=tags[:8],
            embedding=embedding,
            created_at=datetime.now(UTC),
        )
        saved = await self._repo.save_memory(record)
        self._logger.info(
            "async_memory_consolidated",
            event_type="agent.memory.consolidated",
            user_id=uid,
            memory_id=saved.memory_id,
            tag_count=len(saved.tags),
        )
        return saved

    async def drain(self) -> None:
        """Await any pending background tasks (useful for graceful shutdown and tests)."""
        if self._background_tasks:
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)
