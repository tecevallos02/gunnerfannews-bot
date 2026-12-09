"""
Step 2: the Writer and the Editor.

Reads digest.md (made by researcher.py) and produces posts ready for your approval.

Two "agents", each just a Claude call with its own role (system prompt):
  1. Writer - turns the digest into up to 3 draft posts.
  2. Editor - checks every draft against the digest: facts, rumour labels,
     time words ("tonight"), tone. Approves, fixes, or rejects each one.

New idea in this step: STRUCTURED OUTPUT. Instead of free text, each call must
return data that matches a Python class (Draft, EditorReport). That makes the
results easy for code to use - no parsing of messy text.

Another idea: CODE CHECKS WHAT CODE CAN CHECK. The 280-character limit is
verified in Python, not trusted to the model.

Run:  python writer.py
Output: drafts.json - the approved posts, waiting for you (step 4 will post them)
"""

import json
import re
from datetime import date, datetime
from typing import Literal

import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel

from memory import format_history, load_history, normalize
from researcher import add_usage, print_cost

load_dotenv()

MODEL = "claude-opus-5-5"
MAX_POSTS = 3
X_LIMIT = 280


def now_text() -> str:
    """Current local date and time, e.g. 'Wednesday 09 December 2026, 14:30 (UTC-05:00)'.
    Posts go out right after review, so the Editor checks 'tonight'/'tomorrow' against this."""
    now = datetime.now().astimezone()
    offset = now.strftime("%z")
    return now.strftime("%A %d %B %Y, %H:%M") + f" (UTC{offset[:3]}:{offset[3:]})"


# ---------- The shapes we want back from Claude ----------

class Draft(BaseModel):
    text: str                                          # the post itself
    story: str                                         # short label, e.g. "Rice new contract"
    kind: Literal["confirmed", "rumour", "fixture", "reaction"]
    source: str                                        # outlet(s) the facts come from


class Drafts(BaseModel):
    drafts: list[Draft]


class Review(BaseModel):
    draft_number: int                                  # 1-based, matches the Writer's order
    verdict: Literal["approve", "fix", "reject"]
    reason: str                                        # why - you'll read this when approving
    final_text: str                                    # the post to use ("" if rejected)


class EditorReport(BaseModel):
    reviews: list[Review]


# ---------- Role prompts ----------

WRITER_PROMPT = f"""You write posts for @GunnerFanNews, an UNOFFICIAL Arsenal fan account on X.

Write up to {MAX_POSTS} posts from today's news digest. Pick the most interesting, distinct stories.
Aim for a mix: the biggest confirmed story first; a fixture/match post if there's a game soon;
at most ONE rumour, and only if it's from a medium-or-better source.

Layout - ORGANISED, never one long paragraph. Use line breaks like this:

🚨 Headline line: the key fact in a few words

Detail line (or short "•" bullets / a quote on its own line)
Second detail line if needed

(via Outlet) https://link
#Arsenal

So: a punchy first line, a blank line, 1-3 short lines of detail, a blank line, then source + link,
then hashtags. A quote goes on its own line in quote marks. Lists (ratings, stats, line-ups) use
one item per line.

Style:
- Excited fan energy, but facts first. Short, punchy, easy to read on a phone.
- Max {X_LIMIT} characters including spaces and line breaks; aim for about 240 to be safe.
  A link always counts as 23 characters, however long it is.
- End with the source credit and ONE link to the article the main fact comes from, e.g.
  "(via Sky Sports) https://www.skysports.com/...". Copy the URL exactly from the digest - never
  invent or shorten one. Prefer arsenal.com for official club news. If the digest has no URL for
  that story, credit the source by name with no link.
- Rumours must start with "RUMOUR:" and say who reported it.
- 0-1 emoji, 1-2 hashtags max (e.g. #Arsenal #COYG).
- Never write as if you are the club ("we've signed"); you're a fan reporting news.
- Only use facts that are in the digest. Don't add scores, dates, quotes or numbers that aren't there.

Memory - you'll see what the account already posted this week in <already_posted>:
- Don't repeat a story that was already posted.
- Exception: a genuinely NEW development (a preview -> the result; a rumour -> an official signing;
  new quotes or injury news). Then write only about what's new.
- Fewer posts is fine. On a quiet day, write 0-1 posts rather than filler or repeats.
"""

EDITOR_PROMPT = f"""You are the editor for @GunnerFanNews, an unofficial Arsenal fan account on X.
You protect the account's credibility. A wrong fact is far worse than a dull post.

Check each draft against the news digest (your ONLY source of truth) and the current date/time.
Posts go out right after your review. UK kick-off times are GMT (UTC+00:00) in winter, BST (UTC+01:00) in summer.

For each draft check:
1. Every fact, number, date, name and quote appears in the digest. Quotes must match exactly.
2. Rumours start with "RUMOUR:" and name the outlet. Confirmed items aren't overstated.
3. Time words are right for when it's posted ("tonight" only if the event is today, etc.).
4. Source is credited by name. At most one link, copied exactly from the digest, pointing to an
   article that actually supports the post's main claim (wrong article -> fix it or remove the link).
5. It doesn't sound like the official club account.
6. It isn't a duplicate of another draft.
7. It's under {X_LIMIT} characters (line breaks count 1; links count 23).
8. Layout: organised with line breaks - a short headline line, a blank line, short detail lines,
   then the source + link and hashtags on their own lines. If it's one dense paragraph, fix the
   layout (same words, add line breaks). Keep the line breaks in final_text.
9. If <already_posted> is given: it doesn't repeat a story already posted, unless it is clearly
   about a genuinely new development. A repeat with nothing new -> reject.

Verdicts:
- approve: good as is. final_text = the draft unchanged.
- fix: small problems you can correct without adding new facts. final_text = corrected post.
- reject: the core claim isn't supported, or it can't be fixed. final_text = "".
Explain your reason in one short sentence.
"""


# ---------- Helpers ----------

URL_RE = re.compile(r"https?://[^\s)<>\]]+")
# Sections of the digest that the CODE wrote from real search results / feeds (not the model).
VERIFIED_SECTIONS = ("## Sources cited", "## Pages the agent read", "## Feed headlines")


def find_urls(text: str) -> list[str]:
    return [u.rstrip(".,;:!?'\"") for u in URL_RE.findall(text)]


def verified_urls(digest: str) -> set[str]:
    """URLs the agent really saw. A link in a post must be one of these (no made-up URLs)."""
    urls, in_verified = set(), False
    for line in digest.splitlines():
        if line.startswith("## "):
            in_verified = line.startswith(VERIFIED_SECTIONS)
        elif in_verified:
            urls.update(find_urls(line))
    return urls


def x_length(text: str) -> int:
    """Approximate X's character count: links count 23, emoji/CJK count 2, other text 1."""
    n = 23 * len(find_urls(text))
    text = URL_RE.sub("", text)
    for ch in text:
        cp = ord(ch)
        light = cp <= 0x10FF or 0x2000 <= cp <= 0x200D or 0x2010 <= cp <= 0x201F or 0x2032 <= cp <= 0x2037
        n += 1 if light else 2
    return n


def ask(client, system: str, user: str, schema, totals: dict, effort: str = "medium", model: str = MODEL):
    """One Claude call that must return data matching `schema`."""
    # Automatic refusal fallback exists for Opus, not Haiku.
    fallback = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"} if "opus" in model else {}
    response = client.beta.messages.parse(
        model=model,
        max_tokens=16000,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_format=schema,
        output_config={"effort": effort},
        **fallback,
    )
    totals["model"] = model
    add_usage(totals, response.usage)
    if response.stop_reason == "refusal":
        raise RuntimeError(f"Request was declined: {response.stop_details}")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Output was cut off (max_tokens). Try again.")
    return response.parsed_output


def tidy(text: str) -> str:
    """Clean up spacing but KEEP the line breaks (the post's layout)."""
    lines = [" ".join(line.split()) for line in text.strip().splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class Shortened(BaseModel):
    text: str


def shorten(client, text: str, totals: dict, model: str) -> str:
    over = x_length(text) - X_LIMIT
    result = ask(
        client,
        "You shorten X posts. Cut words, never change facts, quotes, names or numbers, and never add "
        "anything. Keep the link exactly as it is, keep the line-break layout.",
        f"This post is {over} characters too long (limit {X_LIMIT}; links count 23, emoji 2). "
        f"Cut at least {over + 15} characters:\n\n{text}",
        Shortened, totals, effort="low", model=model,
    )
    return tidy(result.text)


# ---------- The pipeline ----------

def write_and_edit(digest: str, history: list[dict] | None = None, max_posts: int = MAX_POSTS,
                   brief: str = "", model: str = MODEL) -> list[dict]:
    """history: past posts. None = load from posted_history.json.
    brief: extra instructions for this job (e.g. 'write a match preview'), shown to Writer AND Editor.
    Returns approved posts in the Writer's order."""
    client = anthropic.Anthropic()
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "searches": 0}
    today = f"{now_text()}. Write at most {max_posts} post(s)"
    if brief:
        today += f".\n\n<this_job>\n{brief}\n</this_job>"
    if history is None:
        history = load_history()
    memory_block = f"<already_posted>\n{format_history(history)}\n</already_posted>"
    print(f"[memory] {len(history)} post(s) from the last week\n")

    # 1. Writer
    drafts = ask(
        client, WRITER_PROMPT,
        f"Today is {today}.\n\n{memory_block}\n\n<digest>\n{digest}\n</digest>\n\nWrite the posts.",
        Drafts, totals, model=model,
    ).drafts[:max_posts]

    print("=== WRITER DRAFTS ===")
    for i, d in enumerate(drafts, 1):
        print(f"\n[{i}] ({d.kind}, {x_length(d.text)} chars) {d.text}")
    if not drafts:
        print("\n(no drafts - nothing new worth posting today)\n")
        print_cost(totals, requests=1)
        return []

    # 2. Editor
    numbered = "\n\n".join(
        f"Draft {i} ({d.kind}, source: {d.source}):\n{d.text}" for i, d in enumerate(drafts, 1)
    )
    report = ask(
        client, EDITOR_PROMPT,
        f"Today is {today}.\n\n{memory_block}\n\n<digest>\n{digest}\n</digest>\n\n<drafts>\n{numbered}\n</drafts>\n\nReview every draft.",
        EditorReport, totals, model=model,
    )
    already = {normalize(p["text"]) for p in history}
    real_urls = verified_urls(digest)

    # 3. Code-level checks, then keep what passed
    print("\n\n=== EDITOR REVIEW ===")
    approved = []
    for r in report.reviews:
        if not 1 <= r.draft_number <= len(drafts):
            continue
        d = drafts[r.draft_number - 1]
        verdict, reason, text = r.verdict, r.reason, r.final_text.strip()

        if verdict != "reject":
            # Links: keep only URLs the agent really saw; strip anything else (it may be made up).
            urls = find_urls(text)
            fake = [u for u in urls if u not in real_urls]
            for u in fake:
                text = tidy(text.replace(u, ""))
                reason += f" [code removed unverified link: {u}]"
            if len(urls) - len(fake) > 1:
                verdict, reason = "reject", "more than one link"

        if verdict != "reject" and x_length(text) > X_LIMIT:
            # Don't throw away a good post for being a bit long: one cheap shortening call.
            long_len = x_length(text)
            text = shorten(client, text, totals, model)
            reason += f" [code: shortened from {long_len} chars]"
            if any(u not in real_urls for u in find_urls(text)):
                verdict, reason = "reject", "shortening changed the link"

        if verdict != "reject":
            if x_length(text) > X_LIMIT:
                verdict, reason = "reject", f"too long ({x_length(text)} chars)"
            elif normalize(text) in already:
                verdict, reason = "reject", "exact repeat of an earlier post"

        print(f"\n[{r.draft_number}] {verdict.upper()}: {reason}")
        if verdict != "reject":
            print(f"    -> {text}  ({x_length(text)} chars)")
            approved.append({
                "order": r.draft_number,
                "text": text,
                "story": d.story,
                "kind": d.kind,
                "source": d.source,
                "editor_note": reason,
                "status": "pending",  # step 4: you approve -> "posted"
                "date": date.today().isoformat(),
            })

    print()
    print_cost(totals, requests=2)
    return sorted(approved, key=lambda p: p["order"])


if __name__ == "__main__":
    try:
        with open("digest.md", encoding="utf-8") as f:
            digest = f.read()
    except FileNotFoundError:
        raise SystemExit("No digest.md yet - run researcher.py first.")

    try:
        posts = write_and_edit(digest)
    except anthropic.AuthenticationError:
        raise SystemExit("Not signed in. Check ANTHROPIC_API_KEY in .env.")
    except anthropic.APIStatusError as e:
        raise SystemExit(f"API error {e.status_code}: {e.message}")

    with open("drafts.json", "w", encoding="utf-8") as f:
        json.dump(posts, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(posts)} post(s) to drafts.json")
