"""
Matchday coverage: preview -> starting XI -> post-match thread, for every Arsenal match.

Runs inside every watcher run (every 30 min). It checks ESPN's public data for Arsenal fixtures and:

  ~3h before kick-off   PREVIEW      Researcher (form, injuries, quotes) -> Writer/Editor -> 1 post
  line-up announced     STARTING XI  built by CODE from ESPN's official line-up (no AI, no guessing)
  ~45 min after FT      POST-MATCH   thread: 1) result + scorers, built by CODE from ESPN data
                                             2-3) fan verdict, from web research on fan reaction

Facts that must be exact (line-up, score, scorers) come from data, not from the model.
The model only does what it's good at: summarising research and fan opinion.

ESPN's feed is free but unofficial; if it breaks, matchday posts stop and everything else carries on.
State (what's already been posted per match) lives in matchday_state.json.
"""

import json
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from poster import autopost
from researcher import run_researcher
from writer import X_LIMIT, write_and_edit, x_length

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"
ARSENAL_ID = "359"
STATE_FILE = "matchday_state.json"

PREVIEW_BEFORE = timedelta(hours=3)
XI_FROM = timedelta(minutes=90)            # start checking for the line-up this long before kick-off
POSTMATCH_WAIT = timedelta(minutes=40)     # let fans react before the post-match thread
COMPETITIONS = {
    "eng.1": "Premier League", "uefa.champions": "Champions League", "eng.fa": "FA Cup",
    "eng.league_cup": "Carabao Cup", "uefa.europa": "Europa League", "club.friendly": "Friendly",
}
NICKNAMES = {"Gabriel Magalhães": "Gabriel"}  # how fans actually refer to players
UK, ET = ZoneInfo("Europe/London"), ZoneInfo("America/New_York")


# ---------- ESPN data ----------

def _get(url: str) -> dict:
    r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.json()


def matches_near(now: datetime) -> list[dict]:
    """Arsenal matches kicking off between 6h ago and 4h from now."""
    events = {}
    for url in (f"{ESPN}/all/teams/{ARSENAL_ID}/schedule?fixture=true", f"{ESPN}/all/teams/{ARSENAL_ID}/schedule"):
        for e in _get(url).get("events", []):
            events[e["id"]] = e
    out = []
    for e in events.values():
        ko = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
        if now - timedelta(hours=6) <= ko <= now + timedelta(hours=4):
            slug = e.get("league", {}).get("slug", "")
            out.append({"id": e["id"], "league": slug, "kickoff": ko, "name": e["name"],
                        "competition": COMPETITIONS.get(slug, e.get("league", {}).get("name", ""))})
    return out


def summary(m: dict) -> dict:
    return _get(f"{ESPN}/{m['league']}/summary?event={m['id']}")


def teams(s: dict) -> tuple[dict, dict]:
    """(home, away) competitor dicts."""
    comps = s["header"]["competitions"][0]["competitors"]
    home = next(c for c in comps if c["homeAway"] == "home")
    away = next(c for c in comps if c["homeAway"] == "away")
    return home, away


def opponent_name(s: dict) -> str:
    home, away = teams(s)
    return (away if home["team"]["id"] == ARSENAL_ID else home)["team"]["displayName"]


def kickoff_text(ko: datetime) -> str:
    uk = ko.astimezone(UK).strftime("%-I:%M%p" if hasattr(time, "tzset") else "%#I:%M%p").lower().replace(":00", "")
    et = ko.astimezone(ET).strftime("%-I:%M%p" if hasattr(time, "tzset") else "%#I:%M%p").lower().replace(":00", "")
    return f"{uk} UK / {et} ET"


# ---------- Starting XI (built by code) ----------

def _line(pos: str) -> int:
    """Which line of the team sheet a position belongs to: 0 GK, 1 DEF, 2 MID, 3 AM, 4 FWD."""
    p = pos.upper()
    if p == "G":
        return 0
    if p.startswith("CD") or p.endswith("B") or "WB" in p:
        return 1
    if p.startswith("AM"):
        return 3
    if p.startswith(("DM", "CM", "M", "LM", "RM")):
        return 2
    return 4


def _side(pos: str) -> int:
    """Team-sheet order: wide right, inside right, centre, inside left, wide left.
    e.g. RB=0, CD-R=1, CD=2, CD-L=3, LB=4."""
    p = pos.upper()
    if p.startswith("R"):
        return 0
    if p.endswith("-R"):
        return 1
    if p.endswith("-L"):
        return 3
    if p.startswith("L"):
        return 4
    return 2


def _starters(s: dict) -> tuple[dict | None, list[dict]]:
    team = next((t for t in s.get("rosters", []) if t["team"]["id"] == ARSENAL_ID), None)
    return team, [p for p in (team or {}).get("roster", []) if p.get("starter")]


def _name(p: dict) -> str:
    return NICKNAMES.get(p["athlete"]["displayName"], p["athlete"].get("lastName") or p["athlete"]["displayName"])


def starter_names(s: dict) -> list[str]:
    """Current Arsenal starting XI names ([] if not announced)."""
    _, starters = _starters(s)
    return sorted(_name(p) for p in starters) if len(starters) == 11 else []


def late_change_post(old: list[str], new: list[str], opp: str) -> str:
    """Post for a change to an already-announced XI (e.g. a warm-up injury)."""
    out_, in_ = [n for n in old if n not in new], [n for n in new if n not in old]
    if len(out_) == 1 and len(in_) == 1:
        change = f"{out_[0]} drops out of the Arsenal XI. {in_[0]} starts instead."
    else:
        change = f"OUT: {', '.join(out_)}\nIN: {', '.join(in_)}"
    return f"🚨 LATE CHANGE 🚨\n\n{change}\n\nArsenal v {opp}, kick-off minutes away. More when we know why.\n#COYG #Arsenal"


def starting_xi_post(m: dict, s: dict) -> str | None:
    """The XI post, or None if the line-up isn't out yet."""
    team, starters = _starters(s)
    if len(starters) != 11:
        return None
    lines = {}
    for p in starters:
        pos = p.get("position", {}).get("abbreviation", "")
        name = NICKNAMES.get(p["athlete"]["displayName"], p["athlete"].get("lastName") or p["athlete"]["displayName"])
        lines.setdefault(_line(pos), []).append((_side(pos), name))
    sheet = "\n".join(", ".join(n for _, n in sorted(lines[k])) for k in sorted(lines))  # one row per line
    formation = f" ({team['formation']})" if team.get("formation") else ""
    text = (f"🚨 TEAM NEWS 🚨\n\nArsenal XI v {opponent_name(s)}{formation}:\n\n{sheet}\n\n"
            f"{m['competition']} · KO {kickoff_text(m['kickoff'])}\n#COYG #Arsenal")
    return text if x_length(text) <= X_LIMIT else text.replace("\n#COYG #Arsenal", "\n#COYG")


# ---------- Result (built by code) ----------

def match_finished(s: dict) -> bool:
    st = s["header"]["competitions"][0]["status"]["type"]
    desc = st.get("description", "").lower()
    return bool(st.get("completed")) and not any(w in desc for w in ("postpon", "cancel", "abandon"))


def match_facts(s: dict) -> tuple[str, str]:
    """(result post text, plain-text facts for the Writer)."""
    home, away = teams(s)
    score = f"{home['team']['displayName']} {home.get('score')}-{away.get('score')} {away['team']['displayName']}"
    goals, reds = {}, []
    for k in s.get("keyEvents", []):
        kind = k.get("type", {}).get("text", "")
        who = [p["athlete"]["displayName"] for p in k.get("participants", [])]
        minute = k.get("clock", {}).get("displayValue", "")
        team = k.get("team", {}).get("displayName", "")
        if "Goal" in kind and who:
            tag = " (pen)" if "Penalty" in kind else " (OG)" if "Own" in kind else ""
            scorer = NICKNAMES.get(who[0], who[0].split()[-1])
            goals.setdefault(team, []).append(f"{scorer} {minute}{tag}")
        elif "Red" in kind and who:
            reds.append(f"{who[0]} ({team}) {minute}")
    lines = [f"FULL TIME: {score}"]
    for t in (home["team"]["displayName"], away["team"]["displayName"]):
        if goals.get(t):
            lines.append(f"⚽ {t}: {', '.join(goals[t])}")
    if reds:
        lines.append("🟥 " + ", ".join(reds))
    post = "\n".join(lines) + "\n\n#COYG #Arsenal"
    facts = "MATCH FACTS (official data):\n" + "\n".join(lines)
    return post, facts


# ---------- State ----------

def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


# ---------- The three jobs ----------

def do_preview(m: dict, s: dict, dry_run: bool) -> None:
    opp = opponent_name(s)
    home_away = "at the Emirates" if teams(s)[0]["team"]["id"] == ARSENAL_ID else f"away at {opp}"
    facts = f"MATCH: Arsenal v {opp}, {m['competition']}, {home_away}. Kick-off {kickoff_text(m['kickoff'])} TODAY."
    digest = run_researcher(
        task_override=(f"MATCH PREVIEW. {facts}\nResearch this match only: Arsenal's recent form, team news and "
                       f"injuries, the manager's pre-match quotes, the opponent's form and key players, and what's "
                       f"at stake. Write the digest about this match only."),
        max_searches=4,
    )
    digest = facts + "\n\n" + digest
    drafts = write_and_edit(digest, max_posts=1, brief=(
        "Write ONE matchday PREVIEW post (kind: fixture): opponent, competition, kick-off time "
        "(UK and ET as given), the key storyline, and team news. Build excitement. Use 'today'/'tonight' correctly."))
    for d in drafts:
        d["story"] = f"Preview: Arsenal v {opp}"
    autopost(drafts, dry_run=dry_run)


def do_xi(m: dict, s: dict, dry_run: bool) -> bool:
    text = starting_xi_post(m, s)
    if not text:
        print("[matchday] line-up not announced yet")
        return False
    opp = opponent_name(s)
    d = {"text": text, "story": f"Starting XI v {opp}", "kind": "fixture", "date": datetime.now().date().isoformat()}
    autopost([d], dry_run=dry_run)
    return True


def do_postmatch(m: dict, s: dict, dry_run: bool) -> None:
    result_post, facts = match_facts(s)
    opp = opponent_name(s)
    reaction = run_researcher(
        task_override=(
            f"POST-MATCH FAN REACTION. {facts}\n\nFind how FANS and pundits rated Arsenal's performance in this match: "
            "fan reaction round-ups, social media reaction pieces, player ratings, fan forums and match reports. "
            "Summarise: the overall fan mood (one line), what fans praised, what they criticised, who they rated "
            "best and worst, and the main talking points. Report opinions as opinions. Never name or quote "
            "individual fans or social media users; summarise the general mood. Note where opinion is split."),
        max_searches=3, allowed_domains=None,
    )
    # The real voice of the fans: a sample of posts on X since kick-off (anonymised, not stored).
    try:
        import x_reader
        fan_posts = x_reader.fan_reaction_sample(m["kickoff"])
    except BaseException as e:  # X unavailable -> web reaction only
        print(f"[matchday] X fan sample unavailable: {e}")
        fan_posts = ""
    digest = facts + "\n\n" + reaction
    if fan_posts:
        digest += ("\n\n## Fan posts on X since kick-off (anonymised sample, most relevant first)\n"
                   "Use these to judge the OVERALL fan mood and who fans rated best/worst. Weigh posts "
                   "with more likes more. Never quote or identify any individual post.\n" + fan_posts)
    replies = write_and_edit(digest, max_posts=2, brief=(
        f"These are REPLIES in a post-match thread. The first post (already written by code) is:\n{result_post}\n\n"
        "Write 2 reply posts (kind: reaction), in order:\n"
        "1) The fans' verdict on the performance: the overall mood on X and the main talking points.\n"
        "2) Who fans rated best and worst, and why.\n"
        "Don't repeat the score/scorers line. Present opinions as fans' views ('Fans are hailing...', "
        "'Plenty of criticism for...'), never as facts. No individual fans named or quoted."))
    first = {"text": result_post, "story": f"Result: Arsenal v {opp}", "kind": "confirmed",
             "date": datetime.now().date().isoformat()}
    for r in replies:
        r["story"] = f"Fan verdict: Arsenal v {opp}"
    autopost([first] + replies, dry_run=dry_run, thread=True)


def run(dry_run: bool = False, now: datetime | None = None) -> None:
    """Check for Arsenal matches and do whatever matchday job is due."""
    now = now or datetime.now(timezone.utc)
    try:
        matches = matches_near(now)
    except Exception as e:
        print(f"[matchday] ESPN data unavailable, skipping: {e}")
        return
    state = load_state()
    for m in matches:
        st = state.setdefault(m["id"], {})
        ko = m["kickoff"]
        print(f"[matchday] {m['name']} ({m['competition']}) KO {kickoff_text(ko)}")
        try:
            s = summary(m)
        except Exception as e:
            print(f"[matchday] couldn't load match data: {e}")
            continue

        if not st.get("preview") and ko - PREVIEW_BEFORE <= now < ko:
            print("[matchday] -> preview")
            do_preview(m, s, dry_run)
            st["preview"] = True                       # one attempt only (it costs money)

        if not st.get("xi") and ko - XI_FROM <= now < ko + timedelta(minutes=30):
            print("[matchday] -> starting XI")
            if do_xi(m, s, dry_run):
                st["xi"] = True
                st["xi_names"] = starter_names(s)

        # After the XI is out: watch for late changes (warm-up injuries) until just after kick-off.
        elif st.get("xi") and now < ko + timedelta(minutes=10):
            current = starter_names(s)
            if current and not st.get("xi_names"):
                st["xi_names"] = current           # XI posted before this feature existed
            elif current and current != st["xi_names"]:
                print("[matchday] -> LATE CHANGE to the XI")
                post = late_change_post(st["xi_names"], current, opponent_name(s))
                autopost([{"text": post, "story": f"Late XI change v {opponent_name(s)}", "kind": "confirmed",
                           "date": datetime.now().date().isoformat()}], dry_run=dry_run)
                st["xi_names"] = current
            else:
                print("[matchday] XI unchanged")

        if not st.get("postmatch") and match_finished(s):
            st.setdefault("finished_seen", now.isoformat())
            if now - datetime.fromisoformat(st["finished_seen"]) >= POSTMATCH_WAIT:
                print("[matchday] -> post-match thread")
                do_postmatch(m, s, dry_run)
                st["postmatch"] = True
            else:
                print("[matchday] full time - waiting for fan reaction before the post-match thread")

    if not dry_run:
        save_state(state)


def match_imminent(now: datetime | None = None) -> bool:
    """True from 90 min before kick-off until the end of the match: breaking news must be FAST."""
    now = now or datetime.now(timezone.utc)
    try:
        return any(m["kickoff"] - timedelta(minutes=90) <= now <= m["kickoff"] + timedelta(hours=2)
                   for m in matches_near(now))
    except Exception:
        return False


def match_today(now: datetime | None = None) -> str | None:
    """Name of an Arsenal match kicking off in the next 18h, for the daily roundup to avoid."""
    now = now or datetime.now(timezone.utc)
    try:
        for e in _get(f"{ESPN}/all/teams/{ARSENAL_ID}/schedule?fixture=true").get("events", []):
            ko = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
            if now <= ko <= now + timedelta(hours=18):
                return e["name"]
    except Exception:
        pass
    return None
