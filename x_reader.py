"""
Reading X: the fastest source for Arsenal news, and the real voice of the fans.

1. SOURCES (breaking news): new posts from the official club account and top Arsenal reporters,
   filtered to newsy words. They're fed into the same triage as the RSS headlines, so the cheap
   filter still decides what's big enough to post. Clubs announce warm-up injuries here first.

2. FAN REACTION (post-match): a sample of the most relevant fan posts about the match.
   Used ONLY to summarise the overall mood. Never stored, never quoted, no usernames kept.

Cost (X pay-per-use): $0.005 per post read, $0.010 per account lookup, each billed once per
24h. Every read is added to spend_log.json, so it counts toward the daily spend cap.
"""

import json
from datetime import datetime, timedelta, timezone

import tweepy

from researcher import _record_spend
from x_tokens import get_client

PRICE_POST_READ = 0.005
PRICE_USER_READ = 0.010
STATE_FILE = "x_state.json"

# Accounts whose posts can trigger breaking news. Verify with:  python autopilot.py check-sources
OFFICIAL = ["Arsenal"]
REPORTERS = ["FabrizioRomano", "David_Ornstein", "charles_watts", "SamiMokbel_BBC"]
NEWS_WORDS = ('injury OR injured OR "team news" OR "line-up" OR lineup OR "starting XI" OR change OR '
              'withdrawn OR signs OR signed OR signing OR contract OR statement OR confirmed OR '
              'update OR "here we go" OR exclusive OR medical OR agreement OR fee OR loan')


def _query() -> str:
    official = " OR ".join(f"from:{a}" for a in OFFICIAL)
    reporters = " OR ".join(f"from:{a}" for a in REPORTERS)
    # Official account: newsy posts only. Reporters: only posts that mention Arsenal.
    # Outer brackets matter: on X, AND binds tighter than OR, so the filters must apply to both halves.
    return f"((({official}) ({NEWS_WORDS})) OR (({reporters}) Arsenal)) -is:retweet -is:reply"


def _load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def _charge(posts: int, users: int = 0) -> None:
    cost = posts * PRICE_POST_READ + users * PRICE_USER_READ
    if cost:
        _record_spend(cost)
        print(f"[x_reader] read {posts} post(s), {users} account(s) -> ${cost:.3f}")


def new_source_posts() -> list[dict]:
    """New posts from the official account + reporters, shaped like RSS headlines for the triage.
    First run only records where we are (no flood of old posts)."""
    state = _load_state()
    client = get_client()
    first_run = "since_id" not in state
    resp = client.search_recent_tweets(
        query=_query(),
        since_id=state.get("since_id"),
        max_results=10 if first_run else 50,
        tweet_fields=["created_at", "author_id"],
        expansions=["author_id"],
        user_fields=["username"],
        user_auth=False,
    )
    tweets = resp.data or []
    users = {u.id: u.username for u in (resp.includes or {}).get("users", [])}
    _charge(len(tweets), len(users))
    newest = (resp.meta or {}).get("newest_id")
    if newest:
        state["since_id"] = newest
    _save_state(state)
    if first_run:
        print(f"[x_reader] first run: starting from now ({len(tweets)} recent posts skipped)")
        return []

    items = []
    for t in tweets:
        handle = users.get(t.author_id, "unknown")
        official = handle.lower() in {a.lower() for a in OFFICIAL}
        items.append({
            "id": f"https://x.com/{handle}/status/{t.id}",
            "outlet": f"@{handle} on X ({'OFFICIAL club account' if official else 'reporter'})",
            "title": t.text[:200].replace("\n", " "),
            "summary": t.text.replace("\n", " "),
            "published": str(t.created_at),
        })
    return items


def fan_reaction_sample(kickoff: datetime, max_posts: int = 100) -> str:
    """Anonymised sample of fan posts about the match, as plain text for the Writer.
    Usernames are never fetched; posts are not stored anywhere."""
    client = get_client()
    start = max(kickoff, datetime.now(timezone.utc) - timedelta(days=6))
    resp = client.search_recent_tweets(
        query="(Arsenal OR #Arsenal OR #COYG OR Gunners) lang:en -is:retweet -is:reply -from:Arsenal",
        start_time=start,
        sort_order="relevancy",
        max_results=max_posts,
        tweet_fields=["public_metrics"],
        user_auth=False,
    )
    tweets = resp.data or []
    _charge(len(tweets))
    lines = []
    for t in tweets:
        likes = (t.public_metrics or {}).get("like_count", 0)
        lines.append(f"- ({likes} likes) {t.text.replace(chr(10), ' ')[:280]}")
    return "\n".join(lines)


def check_sources() -> None:
    """Confirm each source handle exists (prints them). ~$0.01 per account."""
    client = get_client()
    resp = client.get_users(usernames=OFFICIAL + REPORTERS, user_fields=["name", "verified"], user_auth=False)
    _charge(0, len(resp.data or []))
    found = {u.username.lower(): u for u in (resp.data or [])}
    for h in OFFICIAL + REPORTERS:
        u = found.get(h.lower())
        print(f"[check-sources] @{h}: " + (f"OK - {u.name}" if u else "NOT FOUND"))
