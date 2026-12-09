"""
Step 1: the Researcher agent.

Searches the web for the last ~24 hours of Arsenal news and prints a digest.

How it works (the "agent loop"):
  1. We send Claude a task plus one tool: web_search.
  2. Claude decides what to search, reads results, searches again if needed.
     Web search is a *server tool*: it runs on Anthropic's side, so we don't
     write any search code ourselves.
  3. If Claude needs more turns than one request allows, the API stops with
     stop_reason == "pause_turn". We send the conversation back so it continues.
  4. When stop_reason == "end_turn", Claude is done and we print the result.

Run:  python researcher.py

Outputs:
  digest.md          - the news digest (step 2's Writer will read this)
  research_log.json  - every raw API response, so you can see what the agent did
"""

import json
from datetime import date

import anthropic
from dotenv import load_dotenv

load_dotenv()  # reads ANTHROPIC_API_KEY from the .env file

MODEL = "claude-opus-5-5"
MAX_CONTINUATIONS = 5  # safety cap on pause_turn round-trips

# Only search sites we trust. This keeps quality up and cost down (fewer junk pages to read).
# Some big outlets (BBC, Guardian, The Athletic, Reuters, Evening Standard, Independent,
# football.london) block Anthropic's crawler, so the API refuses them here.
TRUSTED_DOMAINS = [
    "arsenal.com",
    "skysports.com",
    "espn.com",
    "espn.co.uk",
    "premierleague.com",
    "uefa.com",
]

# Opus 5.5 prices (USD), used for a rough per-run cost estimate.
PRICE_INPUT_PER_M = 4.00
PRICE_OUTPUT_PER_M = 20.00
PRICE_CACHE_READ_PER_M = 0.20
PRICE_CACHE_WRITE_PER_M = 5.00  # 1.25x input
PRICE_PER_SEARCH = 0.01  # $10 per 1,000 searches

SYSTEM_PROMPT = """You are the research desk for an unofficial Arsenal FC fan news account.

Your job: find the most important Arsenal FC news from roughly the last 24 hours.

Rules:
- Your search is limited to trusted outlets. Treat arsenal.com and named, on-record quotes as most reliable.
- Clearly separate CONFIRMED news (official announcements, match results, quotes on record)
  from RUMOURS (transfer speculation, "sources say").
- Skip stories older than ~48 hours unless they are still developing.
- Never invent facts, scores, quotes or dates. If you can't verify something, leave it out.

- For every item, give the exact URL of the article it comes from, copied from your search results.
  Never guess or construct a URL.

Output format (markdown):
## Confirmed
- **Headline** - 1-2 sentence summary. (Source name, date) URL
## Rumours
- **Headline** - 1-2 sentence summary. (Source name, reliability: high/medium/low) URL
## Coming up
- Next fixture(s) with date and competition, if known.
"""


def run_researcher(focus: str | None = None, max_searches: int = 8, task_override: str | None = None,
                   allowed_domains: list[str] | None = TRUSTED_DOMAINS) -> str:
    """focus: optional breaking-news headlines to research instead of the general daily sweep.
    task_override: a completely custom task (matchday preview / fan reaction).
    allowed_domains: None = search the whole web."""
    client = anthropic.Anthropic()  # credentials from ANTHROPIC_API_KEY or `ant auth login`

    today = date.today().isoformat()
    if focus:
        task = (
            f"Today is {today}. BREAKING: these headlines just appeared in news feeds:\n\n{focus}\n\n"
            "Research ONLY this story: confirm what's actually known, find official statements or quotes, "
            "and note anything still unconfirmed. Write the digest about this story only "
            "(skip the 'Coming up' section unless it's directly relevant)."
        )
    else:
        task = f"Today is {today}. Research today's Arsenal FC news and write the digest."
    if task_override:
        task = f"Today is {today}. {task_override}"
    messages = [{"role": "user", "content": task}]
    tool = {"type": "web_search_20260318", "name": "web_search", "max_uses": max_searches}
    if allowed_domains:
        tool["allowed_domains"] = allowed_domains
    tools = [tool]

    container_id = None
    raw_log = []  # every response, saved for inspection
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "searches": 0}
    sources = {}  # url -> title, gathered from every search result the agent saw

    for _ in range(MAX_CONTINUATIONS + 1):
        extra = {"container": container_id} if container_id else {}
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            tools=tools,
            messages=messages,
            output_config={"effort": "medium"},
            # If a safety check ever declines the request, retry on a fallback model automatically.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            **extra,
        )

        raw_log.append(response.to_dict())
        add_usage(totals, response.usage)
        collect_search_results(response.content, sources)

        # Web search can spin up a sandbox ("container"); reuse it on follow-up requests.
        if getattr(response, "container", None):
            container_id = response.container.id

        if response.stop_reason == "pause_turn":
            # Claude isn't finished; hand its work back so it can keep going.
            messages.append({"role": "assistant", "content": response.content})
            continue
        break

    if response.stop_reason == "refusal":
        raise RuntimeError(f"Request was declined: {response.stop_details}")
    if response.stop_reason == "max_tokens":
        print("[warning] output was cut off at max_tokens\n")

    # The digest is the text in the final response. Prefer the sources Claude actually
    # cited; fall back to everything it saw in search results.
    # Only keep text written after the last tool call; earlier text is Claude
    # narrating its own work ("Let me read the key articles.").
    last_tool = max((i for i, b in enumerate(response.content) if b.type != "text"), default=-1)
    text_parts, cited = [], {}
    for block in response.content[last_tool + 1:]:
        if block.type == "text":
            text_parts.append(block.text)
            for c in getattr(block, "citations", None) or []:
                url = getattr(c, "url", None)
                if url:
                    cited[url] = getattr(c, "title", None) or url

    digest = "".join(text_parts).strip()
    source_list, label = (cited, "Sources cited") if cited else (sources, "Pages the agent read")
    if source_list:
        digest += f"\n\n## {label}\n" + "\n".join(f"- {t}: {u}" for u, t in source_list.items())

    with open("research_log.json", "w", encoding="utf-8") as f:
        json.dump(raw_log, f, indent=2, ensure_ascii=False, default=str)
    with open("digest.md", "w", encoding="utf-8") as f:
        f.write(digest + "\n")

    print_cost(totals, requests=len(raw_log))
    return digest


def add_usage(totals: dict, usage) -> None:
    """Add one response's token usage to the running totals."""
    totals["input"] += usage.input_tokens or 0
    totals["output"] += usage.output_tokens or 0
    totals["cache_read"] += getattr(usage, "cache_read_input_tokens", 0) or 0
    totals["cache_write"] += getattr(usage, "cache_creation_input_tokens", 0) or 0
    stu = getattr(usage, "server_tool_use", None)
    totals["searches"] += (getattr(stu, "web_search_requests", 0) or 0) if stu else 0


def collect_search_results(content, sources: dict) -> None:
    """Record the URL and title of every web search result in a response."""
    for block in content:
        if block.type != "web_search_tool_result":
            continue
        results = block.content
        if not isinstance(results, list):  # an error object, e.g. max_uses_exceeded
            continue
        for r in results:
            url = getattr(r, "url", None)
            if url:
                sources[url] = getattr(r, "title", None) or url


SPEND_FILE = "spend_log.json"  # estimated Claude spend per day, used by autopilot's daily cap


def spent_today() -> float:
    try:
        with open(SPEND_FILE, encoding="utf-8") as f:
            return json.load(f).get(date.today().isoformat(), 0.0)
    except FileNotFoundError:
        return 0.0


def _record_spend(cost: float) -> None:
    try:
        with open(SPEND_FILE, encoding="utf-8") as f:
            log = json.load(f)
    except FileNotFoundError:
        log = {}
    key = date.today().isoformat()
    log[key] = round(log.get(key, 0.0) + cost, 4)
    with open(SPEND_FILE, "w", encoding="utf-8") as f:
        json.dump(log, f, indent=2)


def print_cost(t: dict, requests: int) -> float:
    """Print the run's estimated cost, add it to today's spend log, and return it."""
    if "haiku" in t.get("model", ""):  # Claude Haiku 5.5: $0.10 in / $0.50 out per 1M tokens
        p_in, p_out, p_cr, p_cw = 0.10, 0.50, 0.01, 0.125
    elif "sonnet" in t.get("model", ""):  # Claude Sonnet 5.5: $2 in / $10 out per 1M tokens
        p_in, p_out, p_cr, p_cw = 2.00, 10.00, 0.10, 2.50
    else:
        p_in, p_out, p_cr, p_cw = PRICE_INPUT_PER_M, PRICE_OUTPUT_PER_M, PRICE_CACHE_READ_PER_M, PRICE_CACHE_WRITE_PER_M
    cost = (
        t["input"] * p_in + t["output"] * p_out + t["cache_read"] * p_cr + t["cache_write"] * p_cw
    ) / 1_000_000 + t["searches"] * PRICE_PER_SEARCH
    print(
        f"[run total] {requests} request(s), {t['searches']} searches, "
        f"input={t['input']:,} output={t['output']:,} "
        f"cache_read={t['cache_read']:,} cache_write={t['cache_write']:,} tokens "
        f"-> about ${cost:.2f}\n"
    )
    _record_spend(cost)
    return cost


if __name__ == "__main__":
    try:
        print(run_researcher())
    except anthropic.AuthenticationError:
        print("Not signed in. Run `ant auth login` or put ANTHROPIC_API_KEY in a .env file.")
    except anthropic.APIConnectionError:
        print("Network error - check your internet connection.")
    except anthropic.APIStatusError as e:
        print(f"API error {e.status_code}: {e.message}")
