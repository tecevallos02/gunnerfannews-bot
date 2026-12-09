"""
The whole pipeline in one command:  research -> write + edit -> you approve -> post.

Run in YOUR terminal:  .\\.venv\\Scripts\\python.exe run.py
"""

import json

import poster
from researcher import run_researcher
from writer import write_and_edit

print("Step 1/3: researching today's Arsenal news...\n")
digest = run_researcher()

print("Step 2/3: writing and editing posts...\n")
posts = write_and_edit(digest)
with open("drafts.json", "w", encoding="utf-8") as f:
    json.dump(posts, f, indent=2, ensure_ascii=False)

if posts:
    print("\nStep 3/3: your approval\n")
    poster.main()
else:
    print("\nNothing new worth posting today.")
