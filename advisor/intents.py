"""Words that mean 'send me an update now'. Standard library only: the GitHub poller imports this before any package is installed."""
from __future__ import annotations
import re

SEND_WORDS = {
    "hi", "hii", "hello", "hey", "send", "today", "todays", "now", "update", "brief", "briefing", "plan", "morning", "refresh",
    "send today", "send todays", "send now", "send update", "send plan", "send it", "send me", "send me today", "send me todays",
    "give me today", "give me todays", "give update", "ideas", "picks",
}


COMMAND_VERBS = {"bought", "buy", "sold", "sell", "pool", "daily", "monthly", "import", "guide", "positions", "position", "holdings",
                 "help", "commands", "steps", "howto", "start"}
TRIGGER_WORDS = {"hi", "hii", "hello", "hey", "send", "today", "todays", "update", "report", "brief", "briefing", "plan", "ideas", "picks",
                 "morning", "now", "refresh", "status", "recommendation", "recommendations", "suggestion", "suggestions"}


def _norm(text: str) -> str:
    t = re.sub(r"[\u2019'`]", "", (text or "").lower())      # today's -> todays
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def is_send_intent(text: str) -> bool:
    """True for 'hi', 'send today', "send today's", '/today', 'hi bot', 'send me todays report', 'what are todays picks'...

    Short, number-free messages that contain a trigger word and do not start with a command word (bought, sold, pool, import...).
    """
    t = _norm(text)
    if not t or len(t) > 40:
        return False
    if t in SEND_WORDS:
        return True
    words = t.split()
    if len(words) > 6 or any(w.isdigit() for w in words) or words[0] in COMMAND_VERBS:
        return False
    return any(w in TRIGGER_WORDS for w in words)


PC_COMMAND_WORDS = {"import", "bought", "buy", "sold", "sell"}


def is_pc_command(text: str) -> bool:
    """'import', 'bought X 2 at 10', 'sold X': things only your PC can do (it holds your Downloads folder and your records)."""
    t = _norm(text)
    return bool(t) and len(t) <= 60 and t.split()[0] in PC_COMMAND_WORDS
