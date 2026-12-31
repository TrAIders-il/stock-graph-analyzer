"""Write the six function fingerprints accepted on 2026-12-31 (``pinned-functions.md``).

It pins that reviewed code and nothing else. It stops when ``app.py`` or ``radar_worker.py`` is
no longer the reviewed file, when any other pin differs too (another Python version prints the
syntax tree differently, or something unreviewed changed), or when a behavior test fails.

    python docs/bot-audit-64ef514/repin.py             # show old and new, write nothing
    python docs/bot-audit-64ef514/repin.py --write     # run the behavior tests, then write
"""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from tests import test_bot_execution_restore as pins  # noqa: E402

REVIEWED = {"app.py": "87400dc", "stockanalyzer/radar_worker.py": "fe1dd1e"}      # git blob ids
ACCEPTED = {"_quiet_price", "_radar_body", "_run_bots", "_run_reversal_bots", "run_forever",
            "process_analysis"}
BEHAVIOR = ["tests/test_app_execution.py", "tests/test_exit_protection.py",
            "tests/test_radar_worker.py", "tests/test_book_concurrency.py"]

for path, blob in REVIEWED.items():
    found = subprocess.run(["git", "hash-object", path], capture_output=True, text=True,
                           check=True).stdout.strip()
    if not found.startswith(blob):
        sys.exit(f"{path} is {found[:7]}, reviewed was {blob}: review it again")

target = Path(pins.__file__)
text = target.read_bytes().decode("utf-8")              # bytes: the line endings stay
rows = re.findall(r"\('([^']+)', '([^']+)', '([0-9a-f]{64})'\)", text)
if len(rows) != 10:
    sys.exit(f"{len(rows)} pins found, expected 10")
differ = {}
for path, name, old in rows:
    new = pins._fingerprint(pins._functions(path)[name])
    if new != old:
        differ[name] = (old, new)
        print(f"{path}:{name}\n  {old}\n  {new}")
if not differ:
    sys.exit("nothing to do: every pin matches")
if set(differ) != ACCEPTED:
    sys.exit(f"these differ from the six accepted ones: {sorted(set(differ) ^ ACCEPTED)}")
if "--write" in sys.argv:
    if subprocess.run([sys.executable, "-m", "pytest", "-q", *BEHAVIOR]).returncode:
        sys.exit("a behavior test failed: nothing written")
    for old, new in differ.values():
        text = text.replace(old, new)
    target.write_bytes(text.encode("utf-8"))
    print(f"wrote {target}")
