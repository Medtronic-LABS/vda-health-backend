"""Recent conversation for multi-turn context. Ported from src/conversations/services/conversation-history.service.ts.

Only turns whose conversation-retention consent was granted contribute; their text is PII-sanitized again.
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ConversationTurn
from app.modules.safety.pii import sanitize_text


def _utf16_tail(text: str, n: int) -> str:
    """combined.slice(-n) in UTF-16 code units."""
    units = text.encode("utf-16-le")
    return units[-n * 2 :].decode("utf-16-le", errors="surrogatepass") if len(units) > n * 2 else text


async def get_recent_turn_history(db: AsyncSession, session_id: str, max_turns: int = 3, max_chars: int = 1000) -> str:
    turns = list(
        (
            await db.execute(
                select(ConversationTurn)
                .where(ConversationTurn.session_id == uuid.UUID(session_id))
                .order_by(ConversationTurn.turn_number.desc())
                .limit(max_turns + 1)
            )
        ).scalars()
    )
    if len(turns) <= 1:
        return ""
    blocks: list[str] = []
    for turn in reversed(turns[1:]):  # skip the current turn, oldest first
        if not turn.conversation_retention_granted or not turn.input_text:
            continue
        output = turn.output_text or ""
        try:
            parsed = json.loads(output)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("hi"), str):
                    output = parsed["hi"]
                elif isinstance(parsed.get("en"), str):
                    output = parsed["en"]
        except ValueError:
            pass
        clean_in = sanitize_text(turn.input_text).sanitized_text
        clean_out = sanitize_text(output).sanitized_text
        blocks.append(f"[TURN {turn.turn_number}]\nPatient: {clean_in}\nAssistant: {clean_out}")
    combined = "\n\n".join(blocks)
    if len(combined.encode("utf-16-le")) // 2 > max_chars:
        combined = _utf16_tail(combined, max_chars)
    return combined
