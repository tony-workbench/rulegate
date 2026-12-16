"""The Cypher statements, kept in queries/*.cypher so the Python package and the browser demo run the same text."""

from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Protocol

FOLDER = Path(__file__).parent / "queries"


class Row(Protocol):
    """One row of an answer, read by column name."""

    def __getitem__(self, name: str, /) -> Any: ...

    def keys(self) -> Iterable[str]: ...


class Result(Protocol):
    """The rows a statement gave."""

    def __iter__(self) -> Iterator[Any]: ...

    def single(self) -> Any: ...


class Db(Protocol):
    """What Rulegate needs of a store: a Relate connection, the browser build of Relate, or a wrapper of either."""

    def execute(self, statement: str, params: dict | None = None, /) -> Result: ...


def _lines(name):
    return (FOLDER / f"{name}.cypher").read_text().splitlines()


def get(name: str) -> str:
    """One statement, without its // comment lines."""
    return "\n".join(line for line in _lines(name) if not line.lstrip().startswith("//")).strip()


def many(name: str) -> list[str]:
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


def header(name: str, key: str) -> str | None:
    """The value of a `// key: value` line at the top of a file."""
    for line in _lines(name):
        if line.startswith(f"// {key}: "):
            return line[len(f"// {key}: "):]
    return None


def checks() -> list[tuple[str | None, str | None, str]]:
    """The health checks in file order, as (name, advice, statement)."""
    files = sorted((FOLDER / "health").glob("[0-9]*-*.cypher"), key=lambda p: int(p.name.split("-")[0]))
    names = [f"health/{p.stem}" for p in files]
    return [(header(n, "name"), header(n, "advice"), get(n)) for n in names]


_NAMES = None


def name_of(statement: str) -> str:
    """The file a statement came from (gate/applicable), or "inline" for one written in the Python code."""
    global _NAMES
    if _NAMES is None:
        _NAMES = {}
        for path in sorted(FOLDER.rglob("*.cypher")):
            name = path.relative_to(FOLDER).with_suffix("").as_posix()
            _NAMES[get(name)] = name
            for text in many(name):
                _NAMES.setdefault(text, name)
    return _NAMES.get(statement.strip(), "inline")
