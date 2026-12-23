"""Pass when every failed test in a pytest JUnit XML file failed only because a recording is older than its prompt.

    python scripts/only_stale_failures.py tests.xml

Before step 4 of scripts/run_on_mac.sh records the model replies again, the replay tests fail with
"recorded from a different prompt"; that is expected, and step 4 fixes it. Any other failure is real.
Used by scripts/preflight_mac.sh (part D) and scripts/rehearse.sh (scene 6).
"""

import argparse
import xml.etree.ElementTree as ET

parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument("xml", help="the file pytest --junitxml wrote")

bad, stale = [], 0
for case in ET.parse(parser.parse_args().xml).iter("testcase"):
    for problem in list(case.iter("failure")) + list(case.iter("error")):
        text = (problem.get("message") or "") + (problem.text or "")
        if "recorded from a different prompt" in text:
            stale += 1
        else:
            bad.append(f"{case.get('classname')}::{case.get('name')}: {(problem.get('message') or '')[:200]}")
print("\n".join(bad) or f"no failure but {stale} stale recording(s)")
raise SystemExit(1 if bad else 0)
