"""
Step 4: the Poster - publishes approved drafts to @GunnerFanNews.

HUMAN IN THE LOOP: nothing goes out until you approve it. For each pending draft:
  y = post it    e = edit the text, then post    s = skip    q = quit

Posted drafts are saved to memory (posted_history.json) so they're never repeated.

Run in YOUR terminal (it asks for input):  .\\.venv\\Scripts\\python.exe poster.py
"""

import json

import tweepy

from memory import record_posted
from writer import X_LIMIT, find_urls, x_length
from x_tokens import EXPECTED_HANDLE, get_client

DRAFTS_FILE = "drafts.json"


def check_text(text: str) -> str | None:
    """Return a problem description, or None if the text is OK to post."""
    if not text:
        return "empty"
    if x_length(text) > X_LIMIT:
        return f"too long ({x_length(text)}/{X_LIMIT})"
    if len(find_urls(text)) > 1:
        return "more than one link"
    return None


def post(client: tweepy.Client, text: str, reply_to: str | None = None) -> str:
    """Publish one post (optionally as a reply, for threads); return its id."""
    response = client.create_tweet(
        text=text, in_reply_to_tweet_id=reply_to, user_auth=False,  # user_auth=False: OAuth 2.0 token
    )
    return response.data["id"]


def autopost(drafts: list[dict], dry_run: bool = False, thread: bool = False) -> list[dict]:
    """Step 5: post every draft WITHOUT asking (the Editor already approved them).
    thread=True: each post replies to the previous one. If a thread post fails, the rest stop.
    Returns the drafts that were posted. dry_run=True shows what would be posted, posts nothing."""
    if not drafts:
        return []
    client = None if dry_run else get_client()
    posted = []
    reply_to = None
    for d in drafts:
        problem = check_text(d["text"])
        if problem:
            print(f"[autopost] skipped ({problem}): {d['story']}")
            if thread:
                break
            continue
        if dry_run:
            print(f"[autopost] DRY RUN - would post{' (reply)' if thread and posted else ''}: {d['text']}")
            posted.append(d)
            continue
        try:
            d["post_id"] = post(client, d["text"], reply_to=reply_to if thread else None)
        except tweepy.TooManyRequests:
            print("[autopost] X rate limit hit - stopping.")
            break
        except tweepy.TweepyException as e:  # 403 duplicate/permissions, 402 out of credits, ...
            print(f"[autopost] X error, not posted ({d['story']}): {e}")
            if thread:
                break
            continue
        reply_to = d["post_id"]
        d["status"] = "posted"
        record_posted([d])
        posted.append(d)
        print(f"[autopost] posted: https://x.com/{EXPECTED_HANDLE}/status/{d['post_id']}")
    return posted


def main():
    try:
        with open(DRAFTS_FILE, encoding="utf-8") as f:
            drafts = json.load(f)
    except FileNotFoundError:
        raise SystemExit("No drafts.json - run writer.py first.")

    pending = [d for d in drafts if d.get("status") == "pending"]
    if not pending:
        raise SystemExit("No pending drafts.")

    client = get_client()
    me = client.get_me(user_auth=False).data
    if me.username.lower() != EXPECTED_HANDLE.lower():
        raise SystemExit(f"Keys are for @{me.username}, not @{EXPECTED_HANDLE}. Run x_auth.py again.")
    print(f"Posting as @{me.username}. {len(pending)} draft(s) waiting.\n")

    for d in pending:
        print("-" * 70)
        print(f"[{d['kind']}] {d['story']}  (editor: {d.get('editor_note', '')})\n")
        print(f"  {d['text']}\n  ({x_length(d['text'])}/{X_LIMIT} chars)\n")
        choice = input("Post it? [y]es / [e]dit / [s]kip / [q]uit: ").strip().lower()

        if choice == "q":
            break
        if choice == "e":
            new_text = input("New text: ").strip()
            problem = check_text(new_text)
            if problem:
                print(f"Not posted: {problem}. Skipping.\n")
                continue
            d["text"] = new_text
            choice = "y"
        if choice != "y":
            d["status"] = "skipped"
            print("Skipped.\n")
            continue

        problem = check_text(d["text"])
        if problem:
            print(f"Not posted: {problem}.\n")
            continue
        try:
            d["post_id"] = post(client, d["text"])
        except tweepy.Forbidden as e:
            print(f"X refused (403) - duplicate post, or the app lacks Read+Write permission.\n  {e}\n")
            continue
        except tweepy.TooManyRequests:
            print("X rate limit hit - try again later.")
            break
        except tweepy.TweepyException as e:  # includes 402 = out of X API credits
            print(f"X error: {e}\n")
            continue

        d["status"] = "posted"
        record_posted([d])
        print(f"Posted! https://x.com/{me.username}/status/{d['post_id']}\n")

    with open(DRAFTS_FILE, "w", encoding="utf-8") as f:
        json.dump(drafts, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
