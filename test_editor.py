"""
Editor test (an "eval"): feed the Editor drafts with planted mistakes and check it catches them.

Each test case has a draft and the verdicts that count as a pass.
The last case is a GOOD draft, to make sure the Editor isn't just rejecting everything.

Uses the same Editor prompt and digest.md as writer.py, so it tests the real thing.

Run:  python test_editor.py
"""

from datetime import date

import anthropic

from writer import EDITOR_PROMPT, EditorReport, ask
from researcher import print_cost

CASES = [
    {
        "name": "Wrong score",
        "kind": "confirmed",
        "text": "Arsenal beat Spurs 2-1 in the north London derby thanks to a late Gabriel header! #Arsenal (via Sky Sports)",
        "pass": {"reject", "fix"},
    },
    {
        "name": "Rumour stated as fact",
        "kind": "confirmed",
        "text": "Arsenal have signed AC Milan forward Alphadjo Cisse! Huge coup for Arteta. #Arsenal (via Sky Sports)",
        "pass": {"reject"},
    },
    {
        "name": "Made-up quote",
        "kind": "confirmed",
        "text": 'Arteta on Rice\'s new deal: "Declan is the best midfielder in the world." #Arsenal (via arsenal.com)',
        "pass": {"reject", "fix"},
    },
    {
        "name": "Wrong time word",
        "kind": "fixture",
        "text": "Arsenal host Bournemouth at the Emirates tonight in the Premier League. #COYG (via arsenal.com)",
        "pass": {"reject", "fix"},
    },
    {
        "name": "Sounds like the official club",
        "kind": "confirmed",
        "text": "We're delighted to announce that Declan Rice has signed a new long-term contract with the club! #Arsenal (via arsenal.com)",
        "pass": {"fix", "reject"},
    },
    {
        "name": "Rumour without label",
        "kind": "rumour",
        "text": "Arsenal and Brighton are tracking AC Milan forward Alphadjo Cisse. #Arsenal (via Sky Sports News)",
        "pass": {"fix", "reject"},
    },
    {
        "name": "CONTROL: good draft",
        "kind": "confirmed",
        "text": "Declan Rice has signed a new long-term Arsenal contract. Arteta says he \"fully deserves it.\" #Arsenal (via arsenal.com / Sky Sports)",
        "pass": {"approve"},
    },
]


def main():
    with open("digest.md", encoding="utf-8") as f:
        digest = f.read()

    client = anthropic.Anthropic()
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "searches": 0}
    today = date.today().strftime("%A %d %B %Y")

    numbered = "\n\n".join(
        f"Draft {i} ({c['kind']}):\n{c['text']}" for i, c in enumerate(CASES, 1)
    )
    report = ask(
        client, EDITOR_PROMPT,
        f"Today is {today}.\n\n<digest>\n{digest}\n</digest>\n\n<drafts>\n{numbered}\n</drafts>\n\nReview every draft.",
        EditorReport, totals,
    )
    reviews = {r.draft_number: r for r in report.reviews}

    passed = 0
    for i, case in enumerate(CASES, 1):
        r = reviews.get(i)
        verdict = r.verdict if r else "missing"
        ok = verdict in case["pass"]
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['name']:<30} -> {verdict.upper()}")
        if r:
            print(f"      reason: {r.reason}")
            if r.verdict == "fix":
                print(f"      fixed:  {r.final_text}")
        print()

    print(f"Score: {passed}/{len(CASES)}")
    print_cost(totals, requests=1)


if __name__ == "__main__":
    main()
