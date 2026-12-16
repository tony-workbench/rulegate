"""Write web/manifest.json: the files the page copies into Pyodide.

The page reads the package and the Cypher from src/, not from a copy, so the
browser demo runs exactly what `rulegate check` runs. Run after changing them:
    python web/build.py
"""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def files() -> list[str]:
    found = sorted(ROOT.glob("src/rulegate/**/*.py")) + sorted(ROOT.glob("src/rulegate/queries/**/*.cypher"))
    found += sorted(ROOT.glob("examples/*/graph.json")) + sorted(ROOT.glob("examples/*/scenarios.json"))
    return [p.relative_to(ROOT).as_posix() for p in found]


def manifest() -> dict[str, list[str]]:
    sets = sorted(p.parent.name for p in ROOT.glob("examples/*/scenarios.json"))
    return {"files": files(), "sets": sets}


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    out = ROOT / "web" / "manifest.json"
    out.write_text(json.dumps(manifest(), indent=1) + "\n")
    print(f"Wrote {out.relative_to(ROOT)} with {len(manifest()['files'])} files")
