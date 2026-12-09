"""
Memory test: pretend today's drafts (drafts.json) were posted YESTERDAY, then run the
Writer + Editor again on the same digest. They should NOT repeat those stories.

Doesn't touch posted_history.json or drafts.json.

Run:  python test_memory.py
"""

import json
from datetime import date, timedelta

from writer import write_and_edit


def main():
    with open("digest.md", encoding="utf-8") as f:
        digest = f.read()
    with open("drafts.json", encoding="utf-8") as f:
        fake_posted = json.load(f)

    yesterday = (date.today() - timedelta(days=1)).isoformat()
    history = [{**p, "date": yesterday} for p in fake_posted]

    print("Pretending these were posted yesterday:")
    for p in history:
        print(f"  - {p['story']}")
    print()

    new_posts = write_and_edit(digest, history=history)

    print("\n=== RESULT ===")
    print("Already posted:", ", ".join(p["story"] for p in history))
    print("New posts:     ", ", ".join(p["story"] for p in new_posts) or "(none)")


if __name__ == "__main__":
    main()
