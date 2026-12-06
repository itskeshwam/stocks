"""Words that mean 'send me an update now'. Standard library only: the GitHub poller imports this before any package is installed."""
from __future__ import annotations
import re

SEND_WORDS = {
    "hi", "hii", "hello", "hey", "send", "today", "todays", "now", "update", "brief", "briefing", "plan", "morning", "refresh",
    "send today", "send todays", "send now", "send update", "send plan", "send it", "send me", "send me today", "send me todays",
    "give me today", "give me todays", "give update", "ideas", "picks",
}


def _norm(text: str) -> str:
    t = re.sub(r"[’'`]", "", (text or "").lower())      # today's -> todays
    t = re.sub(r"[^a-z ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def is_send_intent(text: str) -> bool:
    """True for 'hi', 'send today', "send today's", '/today', 'update'... (short messages only, never a 'bought ...' command)."""
    t = _norm(text)
    return 0 < len(t) <= 30 and t in SEND_WORDS
