"""
Step 3: Memory - what the account has already posted.

Agents don't remember anything between runs: each run starts fresh.
So we give the agent memory ourselves: a file of past posts that we load and
show to the Writer and Editor on every run.

posted_history.json looks like:
  [{"date": "2026-12-09", "story": "Rice new contract", "kind": "confirmed", "text": "..."}, ...]

Posts are added here when they are actually published (step 4).
"""

import json
from datetime import date, timedelta

HISTORY_FILE = "posted_history.json"
LOOKBACK_DAYS = 7  # how far back the agent "remembers"


def load_history(days: int = LOOKBACK_DAYS, path: str = HISTORY_FILE) -> list[dict]:
    """Posts from the last `days` days (oldest first). Empty list if nothing posted yet."""
    try:
        with open(path, encoding="utf-8") as f:
            history = json.load(f)
    except FileNotFoundError:
        return []
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    return [p for p in history if p.get("date", "") >= cutoff]


def record_posted(posts: list[dict], path: str = HISTORY_FILE) -> None:
    """Append published posts to the history file."""
    try:
        with open(path, encoding="utf-8") as f:
            history = json.load(f)
    except FileNotFoundError:
        history = []
    for p in posts:
        history.append({
            "date": p.get("date", date.today().isoformat()),
            "story": p["story"],
            "kind": p["kind"],
            "text": p["text"],
            **({"post_id": p["post_id"]} if p.get("post_id") else {}),
        })
    with open(path, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)


def format_history(history: list[dict]) -> str:
    """Turn history into text for a prompt."""
    if not history:
        return "(nothing posted in the last week)"
    return "\n".join(f"- {p['date']} [{p['kind']}] {p['story']}: {p['text']}" for p in history)


def normalize(text: str) -> str:
    """Lowercase letters/digits only - for spotting exact repeats in code."""
    return "".join(ch for ch in text.lower() if ch.isalnum())
