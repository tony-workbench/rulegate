"""The Cypher statements, kept in queries/*.cypher so the Python package and the browser demo run the same text."""

from pathlib import Path

FOLDER = Path(__file__).parent / "queries"


def _lines(name):
    return (FOLDER / f"{name}.cypher").read_text().splitlines()


def get(name):
    """One statement, without its // comment lines."""
    return "\n".join(line for line in _lines(name) if not line.lstrip().startswith("//")).strip()


def many(name):
    """Several statements in one file, separated by a line holding only ';'."""
    statements, current = [], []
    for line in _lines(name) + [";"]:
        if line.strip() == ";":
            if any(part.strip() for part in current):
                statements.append("\n".join(current).strip())
            current = []
        elif not line.lstrip().startswith("//"):
            current.append(line)
    return statements


def header(name, key):
    """The value of a `// key: value` line at the top of a file."""
    for line in _lines(name):
        if line.startswith(f"// {key}: "):
            return line[len(f"// {key}: "):]
    return None


def checks():
    """The health checks in file order, as (name, advice, statement)."""
    files = sorted((FOLDER / "health").glob("[0-9]*-*.cypher"), key=lambda p: int(p.name.split("-")[0]))
    names = [f"health/{p.stem}" for p in files]
    return [(header(n, "name"), header(n, "advice"), get(n)) for n in names]
