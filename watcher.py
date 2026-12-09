"""
Step 5a: the breaking-news Watcher.

Two stages, cheapest first:
  1. FREE: read Arsenal RSS feeds (plain web requests, no AI) and find headlines we haven't seen.
  2. ~$0.01: if there are new headlines, ONE small Claude call rates how big each one is (1-5)
     and whether we've already posted about it.

Only big stories (importance >= BREAKING_THRESHOLD) get passed on to the expensive agents.
This is a common agent pattern: a cheap filter in front of an expensive pipeline.
"""

import json
import xml.etree.ElementTree as ET

import anthropic
import requests
from pydantic import BaseModel

from memory import format_history, load_history
from researcher import print_cost
from writer import ask, now_text

# Arsenal-specific feeds. (These outlets block Claude's web search, but their RSS feeds
# are public, so the watcher can still see their headlines.)
FEEDS = {
    "BBC Sport": "https://feeds.bbci.co.uk/sport/football/teams/arsenal/rss.xml",
    "Sky Sports": "https://www.skysports.com/rss/11670",
    "Evening Standard": "https://www.standard.co.uk/sport/football/arsenal/rss",
    "football.london": "https://www.football.london/arsenal-fc/?service=rss",
}
SEEN_FILE = "seen_headlines.json"
BREAKING_THRESHOLD = 4
TRIAGE_MODEL = "claude-haiku-5-5"  # cheap model for the frequent filter; the real work stays on Opus


# ---------- Stage 1: feeds (free) ----------

def fetch_headlines() -> list[dict]:
    items = []
    for outlet, url in FEEDS.items():
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 (GunnerFanNews RSS reader)"})
            r.raise_for_status()
            for it in ET.fromstring(r.content).findall(".//item"):
                link = (it.findtext("link") or "").strip()
                title = (it.findtext("title") or "").strip()
                if link and title:
                    items.append({
                        "id": link,
                        "outlet": outlet,
                        "title": title,
                        "summary": (it.findtext("description") or "").strip()[:400],
                        "published": (it.findtext("pubDate") or "").strip(),
                    })
        except Exception as e:  # one broken feed shouldn't stop the others
            print(f"[watcher] feed failed: {outlet}: {e}")
    return items


def load_seen() -> set[str] | None:
    """None means 'first run ever'."""
    try:
        with open(SEEN_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except FileNotFoundError:
        return None


def save_seen(seen: set[str]) -> None:
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(seen)[-3000:], f, indent=1)  # cap the file size


def new_headlines() -> list[dict]:
    """Headlines not seen before. On the very first run, everything is marked seen (no backlog flood)."""
    items = fetch_headlines()
    seen = load_seen()
    if seen is None:
        save_seen({i["id"] for i in items})
        print(f"[watcher] first run: marked {len(items)} existing headlines as seen")
        return []
    fresh = [i for i in items if i["id"] not in seen]
    save_seen(seen | {i["id"] for i in items})
    return fresh


# ---------- Stage 2: triage (one cheap Claude call) ----------

class Rating(BaseModel):
    number: int              # matches the numbered headline
    importance: int          # 1-5
    story: str               # short label
    already_covered: bool    # True if <already_posted> already has this story with nothing new
    reason: str


class Triage(BaseModel):
    ratings: list[Rating]


TRIAGE_PROMPT = """You are the news desk for @GunnerFanNews, an unofficial Arsenal (men's first team) fan account.
Rate each new headline for whether it deserves an IMMEDIATE breaking post.

Importance scale:
5 = huge: signing/sale officially confirmed, manager news, serious injury to a key player,
    major club announcement.
4 = big: significant injury update, new contract confirmed,
    a transfer "exclusive" from a top-tier reporter, major disciplinary news.

Arsenal matches have their OWN preview, starting line-up and result posts. So match previews,
confirmed line-ups/team news, live blogs, results and match reports are at most 2 here.
EXCEPTION - always 5: LATE matchday news after the line-up is out: a player injured in the
warm-up, withdrawn from the squad, or a late change to the starting XI; also a serious injury or
red card DURING an Arsenal match.
3 = normal news - fine for the daily roundup, not breaking.
2 = previews, predicted line-ups, ratings, analysis, pundit opinions, press-conference filler.
1 = clickbait, listicles, recycled rumours, other clubs, not really about Arsenal.

Some items are posts on X. A post from the OFFICIAL club account is confirmed news (rate on the same
scale - club marketing, merchandise, ticket and content posts are 1). Reporter posts are reports:
rate by how big the story is and how reliable the reporter is.

Be strict: most headlines are 1-3. If several headlines are the same story, rate the best one
and give the others importance 1. Mark already_covered=true if <already_posted> covers the story
and the headline adds nothing genuinely new.
"""


def triage(headlines: list[dict]) -> list[dict]:
    """Return the breaking headlines (each with its rating), most important first."""
    client = anthropic.Anthropic()
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "searches": 0}
    numbered = "\n".join(
        f"{n}. [{h['outlet']}] {h['title']} - {h['summary'][:200]}" for n, h in enumerate(headlines, 1)
    )
    history = format_history(load_history(days=2))
    result = ask(
        client, TRIAGE_PROMPT,
        f"Now: {now_text()}\n\n<already_posted>\n{history}\n</already_posted>\n\n<new_headlines>\n{numbered}\n</new_headlines>",
        Triage, totals, effort="low", model=TRIAGE_MODEL,
    )
    print_cost(totals, requests=1)

    breaking = []
    for r in result.ratings:
        if 1 <= r.number <= len(headlines):
            h = headlines[r.number - 1]
            print(f"[triage] {r.importance}/5 {'(covered) ' if r.already_covered else ''}{h['title']}  - {r.reason}")
            if r.importance >= BREAKING_THRESHOLD and not r.already_covered:
                breaking.append({**h, "importance": r.importance, "story": r.story})
    return sorted(breaking, key=lambda h: -h["importance"])
