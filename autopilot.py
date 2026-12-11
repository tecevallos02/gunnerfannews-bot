"""
Step 5: AUTOPILOT - the bot runs and posts by itself, no approval.

Two jobs (Windows Task Scheduler runs them):
  python autopilot.py daily   - morning roundup: research -> write + edit -> post
  python autopilot.py watch   - every 5 min: check feeds + X -> anything worth posting -> write + edit -> post
                                (big stories get web research on Opus; the rest use the fast lane on Sonnet)

Add --dry-run to do everything except actually posting.

SAFETY RAILS (because no human checks the posts any more):
  - PAUSE file:   create a file called PAUSE in this folder and the bot does nothing.
  - Daily caps:   at most MAX_POSTS_PER_DAY posts and MAX_SPEND_PER_DAY of Claude usage.
  - The Editor:   still rejects anything it can't back up from the research.
  - Lock file:    two runs can't overlap.
  - Log:          everything goes to bot_log.txt, so you can see what it did and why.
"""

import os
import sys
import time
import traceback
from datetime import date, datetime

import matchday
import x_reader
from memory import load_history
from poster import autopost
from researcher import run_researcher, spent_today
from watcher import article_text, new_headlines, triage
from writer import write_and_edit

MAX_POSTS_PER_DAY = 30        # a busy news account; matchdays bring lots of quotes, ratings, reaction
MAX_SPEND_PER_DAY = 4.00      # USD, estimated Claude + X cost
MAX_POSTS_PER_RUN = 4         # news posts per 5-minute run
DAILY_POSTS = 3
COST_OF_RESEARCH = 0.70       # rough estimate used to check we stay under the spend cap
COST_OF_QUICK = 0.08          # fast-lane post: Sonnet writer + editor, no web search
QUICK_MODEL = "claude-sonnet-5-5"
QUICK_BRIEF = """FAST NEWS POST about the single item in the digest (a feed headline, usually with the
article's text). Write exactly 1 post - or 0 if <already_posted> already covers it with nothing new.
- Interviews / press conferences: lead with the most striking quote, copied WORD FOR WORD from the
  article text, and say who said it and when (e.g. "Arteta after the Real Madrid defeat:").
- Player ratings: name the outlet, the best- and worst-rated players and their scores.
- Injury / team news: who, what, and how long if stated.
- X posts from the club or a reporter: report what the post says and credit the account by name.
Use the feed item's own link as the post's one link."""

LOG_FILE = "bot_log.txt"
LOCK_FILE = "autopilot.lock"
PAUSE_FILE = "PAUSE"


# ---------- Logging: print to the console (if any) AND bot_log.txt ----------

class Tee:
    def __init__(self, *streams):
        self.streams = [s for s in streams if s is not None]

    def write(self, text):
        for s in self.streams:
            s.write(text)
            s.flush()

    def flush(self):
        for s in self.streams:
            s.flush()


MAX_LOG_LINES = 3000


def setup_logging():
    # Keep the log from growing forever (it's committed to the repo in the cloud).
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > MAX_LOG_LINES:
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.writelines(lines[-MAX_LOG_LINES:])
    log = open(LOG_FILE, "a", encoding="utf-8")
    console = sys.stdout
    if console is not None and hasattr(console, "reconfigure"):
        console.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr = Tee(console, log)  # console is None when run by pythonw (scheduler)


# ---------- Safety checks ----------

def posts_today() -> int:
    today = date.today().isoformat()
    return sum(1 for p in load_history(days=1) if p.get("date") == today)


def budget_left(needed: float) -> bool:
    spent = spent_today()
    if spent + needed > MAX_SPEND_PER_DAY:
        print(f"[safety] spend cap: ${spent:.2f} spent today, cap ${MAX_SPEND_PER_DAY:.2f}. Skipping.")
        return False
    return True


def posts_left() -> int:
    return max(0, MAX_POSTS_PER_DAY - posts_today())


def acquire_lock() -> bool:
    if os.path.exists(LOCK_FILE) and time.time() - os.path.getmtime(LOCK_FILE) < 30 * 60:
        print("[safety] another run is in progress - exiting.")
        return False
    with open(LOCK_FILE, "w") as f:
        f.write(str(os.getpid()))
    return True


# ---------- Jobs ----------

DAILY_DONE_FILE = "daily_done.txt"  # date of the last roundup, so two triggers can't run it twice


DAILY_HOUR_ET = 8                   # the roundup goes out at/after 8 AM US Eastern
DAILY_LATEST_ET = 14                # ...but never later than this (a stale "morning" roundup)


def daily_due() -> bool:
    """True if it's roundup time in US Eastern and today's roundup hasn't run yet."""
    now = datetime.now(matchday.ET)
    done = os.path.exists(DAILY_DONE_FILE) and open(DAILY_DONE_FILE).read().strip() == now.date().isoformat()
    return not done and DAILY_HOUR_ET <= now.hour < DAILY_LATEST_ET


def daily(dry_run: bool, forced: bool = False):
    # Dates in US Eastern, not the cloud server's UTC clock.
    today = datetime.now(matchday.ET).date().isoformat()
    if os.path.exists(DAILY_DONE_FILE) and open(DAILY_DONE_FILE).read().strip() == today:
        print("[daily] roundup already done today - skipping.")
        return
    if not forced and not daily_due():
        print("[daily] not roundup time (8 AM-2 PM Eastern) - skipping.")
        return
    if not dry_run:
        with open(DAILY_DONE_FILE, "w") as f:
            f.write(today)
    n = min(DAILY_POSTS, posts_left())
    if n == 0:
        print("[safety] daily post cap reached.")
        return
    if not budget_left(COST_OF_RESEARCH):
        return
    digest = run_researcher()
    match = matchday.match_today()
    brief = (f"Today is matchday ({match}). That match gets its own preview, line-up and result posts, "
             "so do NOT write about today's match - cover other news only.") if match else ""
    drafts = write_and_edit(digest, max_posts=n, brief=brief)
    autopost(drafts, dry_run=dry_run)


def watch(dry_run: bool):
    # The morning roundup is triggered from here (GitHub's own scheduler fires hours late).
    if daily_due() and not dry_run:  # (dry runs would repeat it every 5 min)
        daily(dry_run)
    # Matchday jobs first (preview / starting XI / post-match), if a match is near.
    if posts_left() > 0 and budget_left(COST_OF_RESEARCH):
        matchday.run(dry_run=dry_run)

    # Out of budget: don't even read the feeds, so new items stay unseen and get posted later
    # instead of being marked "seen" and lost.
    if not budget_left(0.05):
        return
    fresh = new_headlines()
    # X: the club account + top reporters (fastest source, e.g. warm-up injuries).
    try:
        x_posts = x_reader.new_source_posts()
        print(f"[x_reader] {len(x_posts)} new source post(s) on X")
        fresh += x_posts
    except SystemExit as e:
        print(f"[x_reader] skipped: {e}")
    except Exception as e:  # X down / rate limited / out of credits: RSS still works
        print(f"[x_reader] skipped: {e}")
    print(f"[watcher] {len(fresh)} new headline(s)")
    if not fresh:
        return  # the common case: costs nothing
    if not budget_left(0.05):
        return
    breaking = triage(fresh)
    if not breaking:
        print("[watcher] nothing big enough for a breaking post.")
        return

    imminent = matchday.match_imminent()
    for story in breaking[:MAX_POSTS_PER_RUN]:
        if posts_left() == 0:
            print("[safety] daily post cap reached.")
            return
        print(f"\n[news] {story['importance']}/5 {story['story']}")
        feed = (f"- [{story['outlet']}] {story['title']}: {story['summary']} {story['id']}")
        feed_section = "## Feed headlines (as published by the outlet)\n" + feed

        # Big story, no match on, budget allows: the full research pipeline (Opus + web search).
        if story["importance"] >= 4 and not imminent and spent_today() + COST_OF_RESEARCH <= MAX_SPEND_PER_DAY:
            digest = run_researcher(focus=feed, max_searches=4) + "\n\n" + feed_section
            drafts = write_and_edit(digest, max_posts=1)
        # Everything else: the fast lane - write straight from the article itself (~1 min, ~5 cents).
        else:
            if not budget_left(COST_OF_QUICK):
                return
            body = article_text(story["id"])
            digest = feed_section + (f"\n\n## Article text\n{body}" if body else "")
            drafts = write_and_edit(digest, max_posts=1, brief=QUICK_BRIEF, model=QUICK_MODEL)
        autopost(drafts, dry_run=dry_run)


def main():
    setup_logging()
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    dry_run = "--dry-run" in sys.argv
    print(f"\n===== {datetime.now():%Y-%m-%d %H:%M} autopilot {mode}{' (dry run)' if dry_run else ''} =====")

    if mode == "check-x":  # health check: force a token refresh, confirm the X login works, post nothing
        from x_tokens import get_client, refresh
        refresh()
        me = get_client().get_me(user_auth=False).data
        print(f"[check-x] X login OK: @{me.username}")
        return
    if mode == "check-sources":  # confirm the X accounts we follow exist
        x_reader.check_sources()
        return
    if mode not in ("daily", "watch"):
        print("Usage: python autopilot.py daily|watch|check-x|check-sources [--dry-run]")
        return
    if os.path.exists(PAUSE_FILE):
        print("[safety] PAUSE file present - doing nothing.")
        return
    if not acquire_lock():
        return
    try:
        daily(dry_run, forced=True) if mode == "daily" else watch(dry_run)
    except SystemExit as e:  # our own clear error messages (e.g. X login problems)
        print(f"[error] {e}")
    except Exception:
        print("[error] run crashed:\n" + traceback.format_exc())
    finally:
        os.remove(LOCK_FILE)
        print(f"[done] posts today: {posts_today()}/{MAX_POSTS_PER_DAY}, "
              f"Claude spend today: ~${spent_today():.2f}/{MAX_SPEND_PER_DAY:.2f}")


if __name__ == "__main__":
    main()
