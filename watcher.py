"""
Step 5a: the breaking-news Watcher.

Two stages, cheapest first:
  1. FREE: read Arsenal RSS feeds (plain web requests, no AI) and find headlines we haven't seen.
  2. ~$0.01: if there are new headlines, ONE small Claude call rates how big each one is (1-5)
     and whether we've already posted about it.

Anything worth a post (importance >= POST_THRESHOLD) is passed on to the Writer and Editor.
This is a common agent pattern: a cheap filter in front of an expensive pipeline.
"""

import json
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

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
POST_THRESHOLD = 3       # 3+ gets its own post (quotes, ratings, injury news...); 4-5 also gets deep research
TRIAGE_MODEL = "claude-haiku-5-5"  # cheap model for the frequent filter
UA = {"User-Agent": "Mozilla/5.0 (GunnerFanNews RSS reader)"}


# ---------- Stage 1: feeds (free) ----------

def fetch_headlines() -> list[dict]:
    items = []
    for outlet, url in FEEDS.items():
        try:
            r = requests.get(url, timeout=20, headers=UA)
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


class _Paragraphs(HTMLParser):
    """Collects the text of every paragraph and sub-heading on a page - good enough to get an
    article's body. (Sub-headings matter: player-ratings pages put each player's name in one.)"""
    TAGS = {"p": 6, "h2": 3, "h3": 3, "h4": 3}  # tag -> minimum length worth keeping

    def __init__(self):
        super().__init__()
        self.depth, self.buf, self.parts = 0, [], []

    def handle_starttag(self, tag, attrs):
        if tag in self.TAGS:
            self.depth += 1

    def handle_endtag(self, tag):
        if tag in self.TAGS and self.depth:
            self.depth -= 1
            text = " ".join("".join(self.buf).split())
            if len(text) > self.TAGS[tag]:  # skip captions, buttons, "Advertisement"
                self.parts.append(("### " if tag != "p" else "") + text)  # not "## ": that marks digest sections
            self.buf = []

    def handle_data(self, data):
        if self.depth:
            self.buf.append(data)


JUNK = ("cookie", "privacy", "allow and continue", "consent", "emailed about", "sign up", "newsletter",
        "(image:", "getty images", "advertisement", "read more", "most read")


def article_text(url: str, limit: int = 9000) -> str:
    """The article's paragraphs (free, no AI), so the Writer can use real quotes and ratings."""
    if "x.com/" in url:
        return ""  # an X post's text is already in the item
    try:
        r = requests.get(url, timeout=20, headers=UA)
        r.raise_for_status()
        p = _Paragraphs()
        p.feed(r.text)
        keep = [t for t in p.parts if not any(j in t.lower() for j in JUNK)]
        return "\n".join(keep)[:limit]
    except Exception as e:
        print(f"[watcher] couldn't read article {url}: {e}")
        return ""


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
The account posts ALL worthwhile Arsenal news as it happens, like a busy news account - not just
huge stories. Rate each new item for whether it deserves its own post right now.

5 = huge: signing/sale officially confirmed, manager news, serious injury to a key player, major club
    announcement. On matchday: a warm-up injury, a player withdrawn, a late change to the starting XI,
    or a serious injury / red card DURING an Arsenal match.
4 = big: significant injury update, new contract, a transfer exclusive from a top-tier reporter,
    major disciplinary news.
3 = worth a post: post-match interviews and press-conference quotes from Arteta or players that say
    something notable; player ratings; injury and fitness updates; team news; notable stats or
    records; official club news; credible transfer reports; notable comments about Arsenal from
    big names (managers, legends, pundits).
2 = filler: match reports or live blogs that only repeat the score (the account posts its own
    line-up and result posts), predicted line-ups, generic previews, opinion columns with no new facts.
1 = clickbait, listicles, recycled rumours, banter, other clubs, not really about Arsenal.

Some items are posts on X. A post from the OFFICIAL club account is confirmed news (rate on the same
scale - club marketing, merchandise, ticket and content posts are 1). Reporter posts are reports:
rate by how big the story is and how reliable the reporter is.

Several items about the SAME story: rate the one with the most detail and give the others 1.
Different angles are different stories: e.g. after a match, Arteta's press conference, the player
ratings and an injury update are three separate posts. But one interview or press conference
reported by several outlets is ONE story - and if <already_posted> already has a post from that
press conference, a new item about it counts only if it's on a clearly different topic.
Same for ratings: one ratings post per match. Mark already_covered=true only if
<already_posted> already covers this specific story and the item adds nothing genuinely new.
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
            if r.importance >= POST_THRESHOLD and not r.already_covered:
                breaking.append({**h, "importance": r.importance, "story": r.story})
    return sorted(breaking, key=lambda h: -h["importance"])
