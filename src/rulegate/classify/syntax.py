"""Shell syntax: commands, quotes, substitutions, braces, functions, here-documents and redirects."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator

from .. import scripts
from .paths import expand
from .programs import LIVE, LIVE_QUOTED, OUTPUT_REDIRECTS, xargs_options, xargs_replace

SEPARATORS = {"&&", "||", ";", ";;", "|", "|&", "&", "(", ")"}

# What `$(mktemp -d)` stands for: a new, empty folder in the temporary folder, outside the repository.
MADE_BY_MKTEMP = "tmp.made-by-mktemp"


# --- shell syntax ---------------------------------------------------------------


def substitute_known(command: str) -> str:
    """Fill in a command substitution whose output is known from the line itself.

    `rm -rf $(echo dist)` is `rm -rf dist`, and `$(mktemp -d)` is a new folder in the temporary
    folder. Any other `$(...)` is left as it is, so the part it stands for stays unknown.
    """
    import tempfile

    out, at, quote = [], 0, None
    while at < len(command):
        ch = command[at]
        if quote == "'":
            quote = None if ch == "'" else quote
        elif ch == "'" and quote is None:
            quote = "'"
        elif ch == '"':
            quote = None if quote == '"' else '"'
        elif ch == "\\":
            out.append(command[at:at + 2])
            at += 2
            continue
        elif command.startswith("$(", at) and not command.startswith("$((", at):
            end = command.find(")", at + 2)
            inside = command[at + 2:end] if end > 0 else ""
            value = None
            if end > 0 and not any(c in inside for c in "()$`;|&<>\\\"'"):
                words = inside.split()
                if words and words[0] == "echo" and len(words) > 1 and not words[1].startswith("-"):
                    value = " ".join(words[1:])
                elif words in (["mktemp"], ["mktemp", "-d"]):
                    value = os.path.join(tempfile.gettempdir(), MADE_BY_MKTEMP)
            if value is not None:
                out.append(value)
                at = end + 1
                continue
        out.append(ch)
        at += 1
    return "".join(out)


# A command substitution that prints one folder (Classifier.folder_printed works it out).
FOLDER_PRINTER = re.compile(r"\s*(?:pwd(?:\s+-[LP])*|git\s+(?:-C\s+\S+\s+)?rev-parse\s+--(?:show-toplevel|show-prefix|"
                            r"show-cdup|git-dir|absolute-git-dir|git-common-dir)|dirname\s+[^()`;|&<>]+|"
                            r"realpath\s+[^()`;|&<>]+|readlink\s+-f\s+[^()`;|&<>]+)\s*")


def quote_folder_substitutions(command: str) -> str:
    """Write `$(pwd)`, `$(git rev-parse --show-toplevel)`, `` `pwd` `` ... outside quotes as "$(...)", and the
    folder a cd or pushd outside quotes is given as `$(...)` too, so each stays one word the reader can fill in
    (Classifier.fill_folders), or know it cannot. Outside quotes the shell splits the output into words; a folder
    printed by these commands is one word."""
    out, at, quote = [], 0, None
    while at < len(command):
        ch = command[at]
        if quote == "'":
            quote = None if ch == "'" else quote
        elif ch == "\\":
            out.append(command[at:at + 2])
            at += 2
            continue
        elif ch == "'" and quote is None:
            quote = "'"
        elif ch == '"':
            quote = None if quote == '"' else '"'
        elif (command.startswith("$(", at) and not command.startswith("$((", at)) or ch == "`":
            if ch == "`":
                end = command.find("`", at + 1)
                inner = command[at + 1:end] if end > 0 else None
            else:
                depth, end, inside = 0, -1, None
                for i in range(at + 1, len(command)):
                    c = command[i]
                    if inside:
                        inside = None if c == inside else inside
                    elif c in "'\"":
                        inside = c
                    elif c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                        if depth == 0:
                            end = i
                            break
                inner = command[at + 2:end] if end > 0 else None
            if inner is not None and "`" not in inner:
                folder = FOLDER_PRINTER.fullmatch(inner) is not None
                after_cd = quote is None and re.search(r"(?:^|[\s;&|(])(?:cd|pushd)\s+(?:\S*/)?$", "".join(out))
                if folder or after_cd:
                    word = "$(" + inner + ")"
                    out.append(word if quote == '"' else '"' + word + '"')
                    at = end + 1
                    continue
        out.append(ch)
        at += 1
    return "".join(out)


def made_by_mktemp(full: str) -> bool:
    """True for the path `$(mktemp)` or `$(mktemp -d)` stands for in this call (substitute_known), or one inside it."""
    import tempfile
    made = os.path.join(tempfile.gettempdir(), MADE_BY_MKTEMP)
    for place in {made, os.path.realpath(os.path.dirname(made)) + os.sep + MADE_BY_MKTEMP}:
        if full == place or full.startswith(place + os.sep):
            return True
    return False


def split_commands(command: str, bodies: list[str] | None = None, quoted: list[bool] | None = None,
                   functions: dict[str, str] | None = None,
                   mark: bool = False) -> Iterator[tuple[list[str], str | None]]:
    """Yield (tokens, the separator after them) for each simple command.

    A here-document's body is put in `bodies` (and whether its end word was quoted in `quoted`), and its
    place on the line holds a placeholder word (HEREDOC), so a reader can tell which command it was
    given to. With `functions`, shell functions defined on the line are taken out into it. With `mark`,
    each $ or ` the shell expands carries a marker (LIVE or LIVE_QUOTED), so a reader can tell a
    variable in quotes from one the shell splits into words.
    """
    text = drop_heredoc_bodies(command, bodies, quoted)
    if functions is not None:
        text = take_functions(text, functions)
    text = widen_extglobs(text)
    if mark:
        text = mark_expansions(text)
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    current = []
    for word in lexer:
        # The lexer joins punctuation that touches into one word, so `); rm x` or `&&(` hide a
        # separator; split such a run into the shell's own operators first.
        pieces = operators(word) if word and all(ch in ";&|()<>" for ch in word) else [word]
        if mark:
            pieces = [w for piece in pieces for w in brace_words(piece)]
        for token in pieces:
            if token in SEPARATORS:
                if current or token in ("(", ")"):
                    # Brackets are yielded even with no command before them, so a reader can tell
                    # where a subshell starts and ends.
                    yield current, token
                current = []
            else:
                current.append(token)
    if current:
        yield current, None


def widen_extglobs(text: str) -> str:
    """Read each extended pattern outside quotes (`!(src)`, `@(a|b)`, `?(x)`, `*(x)`, `+(x)`) as `*`.

    Left as they are, their brackets look like a subshell, so `rm -rf !(src)` would be an rm with no files.
    `*` names at least the files the pattern does. `!(cmd)` where a command starts is a subshell whose
    status is turned round, and brackets inside `(( ... ))` are arithmetic: both are left alone."""
    if not re.search(r"[!@?*+]\(", text):
        return text
    states, out, at = quote_states(text), [], 0
    while at < len(text):
        if states[at] is None and text[at] == "\\":
            out.append(text[at:at + 2])
            at += 2
            continue
        if states[at] is None and text.startswith("((", at):
            end = text.find("))", at)
            end = len(text) if end < 0 else end + 2
            out.append(text[at:end])
            at = end
            continue
        if states[at] is None and text[at] in "!@?*+" and text.startswith("(", at + 1):
            before = "".join(out).rstrip(" \t")
            starts = not before or before[-1] in ";&|(\n" or re.search(
                r"(?:^|[\s;&|(])(?:then|do|else|elif|if|while|until|\{)$", before) is not None
            end = None if text[at] == "!" and starts else closing_bracket(text, at + 2)
            if end is not None:
                out.append("*")
                at = end + 1
                continue
        out.append(text[at])
        at += 1
    return "".join(out)


def quoted_substitutions(tokens: list[str]) -> list[str]:
    """The commands of the command substitutions inside double quotes in these words ("$(cat x)", "`cat x`"),
    which mark_expansions marked with LIVE_QUOTED; the lexer leaves them inside one word."""
    found = []
    for token in tokens:
        at = 0
        while True:
            at = token.find(LIVE_QUOTED, at)
            if at < 0:
                break
            rest = token[at + 1:]
            if rest.startswith("$(") and not rest.startswith("$(("):
                depth, end, quote = 0, None, None
                for i, ch in enumerate(rest[1:], 1):
                    if quote:
                        quote = None if ch == quote else quote
                    elif ch in "'\"":
                        quote = ch
                    elif ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0:
                            end = i
                            break
                if end is not None:
                    found.append(rest[2:end])
                    at += end
            elif rest.startswith("`"):
                end = rest.find("`", 1)
                if end > 0:
                    found.append(rest[1:end])
                    at += end
            at += 1
    return [inner.replace(LIVE, "").replace(LIVE_QUOTED, "").strip() for inner in found
            if inner.replace(LIVE, "").replace(LIVE_QUOTED, "").strip()]


def quote_states(text: str) -> list[str | None]:
    """For each character: None outside quotes, or the quote it is inside."""
    states, quote, at = [], None, 0
    while at < len(text):
        ch = text[at]
        states.append(quote)
        if ch == "\\" and quote != "'":
            if at + 1 < len(text):
                states.append(quote)
            at += 2
            continue
        if quote is None and ch in "'\"":
            quote = ch
        elif ch == quote:
            quote = None
        at += 1
    return states[:len(text)]


def mark_expansions(text: str) -> str:
    """Put LIVE before each $ or ` the shell expands outside quotes, and LIVE_QUOTED before one in double quotes.

    Braces and commas outside quotes are swapped for BRACE marks, so brace_words can tell `{a,b}`,
    which the shell expands, from `"{a,b}"` or `\\{a,b}`, which it does not. `${NAME}` keeps its braces.
    """
    out, quote, at = [], None, 0
    while at < len(text):
        ch = text[at]
        if ch == "\\" and quote != "'":
            out.append(text[at:at + 2])
            at += 2
            continue
        if quote is None and ch in "'\"":
            quote = ch
        elif ch == quote:
            quote = None
        elif quote != "'" and (ch == "`" or (ch == "$" and at + 1 < len(text) and re.match(r"[\w{@*#?$!(-]", text[at + 1]))):
            out.append(LIVE if quote is None else LIVE_QUOTED)
            if ch == "$" and text[at + 1] == "{":
                end = text.find("}", at + 2)
                end = len(text) - 1 if end < 0 else end
                out.append(text[at:end + 1])
                at = end + 1
                continue
        elif quote is None and ch in BRACE_MARKS:
            out.append(BRACE_MARKS[ch])
            at += 1
            continue
        out.append(ch)
        at += 1
    return "".join(out)


# Unquoted { , } on a marked line (see mark_expansions), and the most words one brace expansion may make
# before the command is asked about instead.
BRACE_MARKS = {"{": "", ",": "", "}": ""}
BRACE_TEXT = {mark: ch for ch, mark in BRACE_MARKS.items()}
BRACE_OPEN, BRACE_COMMA, BRACE_CLOSE = BRACE_MARKS["{"], BRACE_MARKS[","], BRACE_MARKS["}"]
BRACE_LIMIT = 1000
BRACE_SEQUENCE = re.compile(r"^(?:([+-]?\d+)\.\.([+-]?\d+)|([A-Za-z])\.\.([A-Za-z]))(?:\.\.([+-]?\d+))?$")


def brace_words(word: str) -> list[str]:
    """The words bash's brace expansion makes of one word: `{data,build}` gives data and build, `a{,.bak}`
    gives a and a.bak, `x{1..3}` gives x1 x2 x3, and nested braces work as in bash. A brace with no comma
    and no sequence in it (`{}`, `stash@{0}`) stays as it is. Raises ValueError when it would make too many."""
    if BRACE_OPEN not in word:
        return [restore_braces(word)]
    found = []
    pending = [word]
    while pending:
        current = pending.pop()
        parts = first_brace(current)
        if parts is None:
            found.append(restore_braces(current))
        else:
            prefix, choices, suffix = parts
            pending += [prefix + choice + suffix for choice in reversed(choices)]
        if len(found) + len(pending) > BRACE_LIMIT:
            raise ValueError(f"the braces in {restore_braces(word)} make more than {BRACE_LIMIT} words")
    return [w for w in found if w]  # an empty word a brace makes (`{,}`) is no word at all


def restore_braces(word: str) -> str:
    return "".join(BRACE_TEXT.get(ch, ch) for ch in word)


def first_brace(word: str) -> tuple[str, list[str], str] | None:
    """(text before, the choices, text after) for the first brace the shell expands, or None."""
    for start, ch in enumerate(word):
        if ch != BRACE_OPEN:
            continue
        depth, commas = 0, []
        for at in range(start, len(word)):
            if word[at] == BRACE_OPEN:
                depth += 1
            elif word[at] == BRACE_CLOSE:
                depth -= 1
                if depth == 0:
                    inside = word[start + 1:at]
                    if commas:
                        bounds = [start] + commas + [at]
                        choices = [word[a + 1:b] for a, b in zip(bounds, bounds[1:])]
                    else:
                        choices = brace_sequence(restore_braces(inside))
                    if choices is None:
                        break
                    return word[:start], choices, word[at + 1:]
            elif word[at] == BRACE_COMMA and depth == 1:
                commas.append(at)
    return None


def brace_sequence(text: str) -> list[str] | None:
    """The words of `1..3`, `a..e`, `01..10` or `10..1..2`, or None when the text is no sequence."""
    match = BRACE_SEQUENCE.match(text)
    if not match:
        return None
    step = abs(int(match.group(5) or 1)) or 1
    if match.group(3):
        first, last = ord(match.group(3)), ord(match.group(4))
        if abs(last - first) // step + 1 > BRACE_LIMIT:
            raise ValueError(f"{{{text}}} makes more than {BRACE_LIMIT} words")
        values = range(first, last + (1 if last >= first else -1), step if last >= first else -step)
        return [chr(v) for v in values]
    first, last = int(match.group(1)), int(match.group(2))
    if abs(last - first) // step + 1 > BRACE_LIMIT:
        raise ValueError(f"{{{text}}} makes more than {BRACE_LIMIT} words")
    padded = any(re.match(r"^[+-]?0\d", g) for g in (match.group(1), match.group(2)))
    width = max(len(match.group(1).lstrip("+")), len(match.group(2).lstrip("+"))) if padded else 0
    values = range(first, last + (1 if last >= first else -1), step if last >= first else -step)
    return [str(v).zfill(width) if v >= 0 else "-" + str(-v).zfill(width - 1) for v in values]


FUNCTION = re.compile(r"(?:(?<=^)|(?<=[;&|(\s]))(?:function\s+([\w.:-]+)\s*(?:\(\s*\))?|([\w.:-]+)\s*\(\s*\))\s*\{(?=\s)")


def take_functions(text: str, functions: dict) -> str:
    """Take shell functions defined in the text (`f() { ...; }`, `function f { ...; }`) out of it, into `functions`."""
    states = quote_states(text)
    out, at = [], 0
    for match in FUNCTION.finditer(text):
        if match.start() < at or states[match.start()] is not None:
            continue
        end = scripts.closing_brace(text, match.end())
        if end is None:
            continue
        out.append(text[at:match.start()] + " ")
        functions[match.group(1) or match.group(2)] = text[match.end():end]
        at = end + 1
    out.append(text[at:])
    return "".join(out)


def closing_bracket(text: str, at: int) -> int | None:
    """Where the ) that closes a bracket opened just before `at` is, minding quotes and inner brackets."""
    depth, quote = 1, None
    while at < len(text):
        ch = text[at]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"':
                at += 1
        elif ch == "\\":
            at += 1
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return at
        at += 1
    return None


def printed_text(command: str) -> str | None:
    """What a command prints, when the line itself says (echo a, printf 'x'); None otherwise."""
    try:
        parts = list(split_commands(command))
    except ValueError:
        return None
    if len(parts) != 1 or parts[0][1] is not None:
        return None
    return echo_text(parts[0][0])


def echo_text(tokens: list[str]) -> str | None:
    """The text echo or printf writes, when it can be read from its words; None otherwise."""
    program = os.path.basename(tokens[0]) if tokens else ""
    if program not in ("echo", "printf") or len(tokens) < 2 or any(ch in w for w in tokens for ch in "$`"):
        return None
    words = tokens[1:]
    escapes = program == "printf" or "-e" in words
    words = [w for w in words if w not in ("-n", "-e", "-E")]
    text = None
    if program == "printf" and len(words) == 1 and "%" not in words[0]:
        text = words[0]
    elif program == "echo":
        text = " ".join(words) + "\n"
    if text is not None and escapes:
        text = text.replace("\\n", "\n").replace("\\t", "\t")
    return text


# The shell's operators, longest first, for splitting a run of punctuation the way the shell reads it.
OPERATORS = sorted(SEPARATORS | OUTPUT_REDIRECTS | {"<", "<<", "<<<", "<<-", ">&", "<&", "<>"}, key=len, reverse=True)


def operators(run: str) -> list[str]:
    out, at = [], 0
    while at < len(run):
        piece = next(op for op in OPERATORS + list(run[at]) if run.startswith(op, at))
        out.append(piece)
        at += len(piece)
    return out


HEREDOC_START = re.compile(r"""<<(-?)[ \t]*((?:'[^'\n]*'|"[^"\n]*"|\\[^\n]|[^\s;&|<>()'"\\])+)""")


def shell_edits(text: str) -> tuple[list[tuple[int, int]], list[tuple], list[int], list[int]]:
    """Where the shell's own reading of a command starts and stops: (comments, here-documents, joined lines, line
    breaks). A comment is (start, end). A here-document is (start and end of its `<<WORD`, start of its body, end
    of the line that ends it, the body, whether its end word was quoted). A joined line is where its backslash is,
    and a line break is one outside quotes, which ends a command."""
    comments, documents, joins, breaks = [], [], [], []
    inside, waiting, at = [], [], 0  # the open quotes and brackets, the here-documents whose body is still to come
    while at < len(text):
        ch, top = text[at], inside[-1] if inside else None
        if top in ("'", "$'"):
            at += 1 if top == "$'" and ch == "\\" else 0
            if ch == "'":
                inside.pop()
        elif ch == "\\":
            if text.startswith("\n", at + 1):
                joins.append(at)
            at += 1
        elif text.startswith(("((", "$(("), at) and text.startswith(
                "))", end := closing_bracket(text, text.index("((", at) + 2) or len(text)):
            at = end + 1  # arithmetic: a << or # in it is no here-document and no comment
        elif ch == '"':
            inside.pop() if top == '"' else inside.append('"')
        elif text.startswith(("$(", "${"), at):
            inside.append(text[at + 1])
            at += 1
        elif ch == "\n":
            if '"' not in inside:
                breaks.append(at)
            for start, stop, end_word, tabs, quoted in waiting:
                body, line_at, closed = [], at + 1, False
                while line_at < len(text) and not closed:
                    line_end = text.find("\n", line_at)
                    line_end = len(text) if line_end < 0 else line_end
                    line = text[line_at:line_end]
                    line_at, closed = line_end + 1, line.strip() == end_word
                    if not closed:
                        body.append(line.lstrip("\t") if tabs else line)
                # A here-document with no end word runs to the end of the command, as the shell reads it.
                documents.append((start, stop, at + 1, min(line_at, len(text)),
                                  "\n".join(body) + ("\n" if body or closed else ""), quoted))
                at = min(line_at, len(text)) - 1
            waiting = []
        elif top == '"':
            pass
        elif top == "{":
            if ch == "'":
                inside.append("'")
            elif ch == "}":
                inside.pop()
        elif ch == "'":
            inside.append("$'" if text[at - 1:at] == "$" else "'")
        elif ch == "(":
            inside.append("(")
        elif ch == ")" and top == "(":
            inside.pop()
        elif ch == "#" and (at == 0 or text[at - 1] in " \t\n;&|()"):
            end = text.find("\n", at)
            comments.append((at, len(text) if end < 0 else end))
            at = comments[-1][1] - 1
        elif text.startswith("<<<", at):
            at += 2
        elif match := HEREDOC_START.match(text, at):
            word = match.group(2)
            waiting.append((at, match.end(), re.sub(r"['\"\\]", "", word), bool(match.group(1)),
                            re.search(r"['\"\\]", word) is not None))
            at = match.end() - 1
        at += 1
    for start, stop, _, _, quoted in waiting:
        documents.append((start, stop, len(text), len(text), "", quoted))
    return comments, documents, joins, breaks


def drop_comments(command: str) -> str:
    """The command without its comments (`# don't ...`), whose quotes and brackets mean nothing to the shell."""
    out, at = [], 0
    for start, end in shell_edits(command)[0] if "#" in command else []:
        out.append(command[at:start])
        at = end
    return "".join(out) + command[at:]


def drop_heredoc_bodies(command: str, bodies: list[str] | None = None, quoted: list[bool] | None = None) -> str:
    """Remove here-document bodies and comments, join continued lines, and turn unquoted line breaks into ';'.

    With `bodies`, each body is added to it and a placeholder word marks where it was given; `quoted`
    gets whether its end word was quoted (<<'EOF'), in which case the shell fills in nothing in it."""
    comments, documents, joins, breaks = shell_edits(command)
    edits = [(start, end, "") for start, end in comments] + [(at, at + 2, "") for at in joins]
    edits += [(at, at + 1, " ; ") for at in breaks]
    for start, stop, body_at, body_end, body, literal in documents:
        edits += [(start, stop, f" RULEGATEHEREDOC{len(bodies)} " if bodies is not None else ""), (body_at, body_end, "")]
        if bodies is not None:
            bodies.append(body)
            if quoted is not None:
                quoted.append(literal)
    out, at = [], 0
    for start, end, text in sorted(edits):
        out += [command[at:start], text]
        at = max(at, end)
    return "".join(out) + command[at:]


def heredoc_substitutions(body: str) -> list[str]:
    """The commands the shell runs to fill in a here-document whose end word is not quoted: `$(cmd)` and backticks."""
    found, at = [], 0
    while at < len(body):
        if body[at] == "\\":
            at += 1
        elif body.startswith("$(", at) and not body.startswith("$((", at):
            end = closing_bracket(body, at + 2)
            if end is not None:
                found.append(body[at + 2:end])
                at = end
        elif body[at] == "`":
            end = body.find("`", at + 1)
            if end > 0:
                found.append(body[at + 1:end])
                at = end
        at += 1
    return found


def take_redirects(tokens: list[str]) -> tuple[list[str], list[tuple]]:
    """Split off redirections. Returns (the other tokens, [(operator, path)])."""
    kept, redirects, skip = [], [], False
    for i, token in enumerate(tokens):
        if skip:
            skip = False
            continue
        if token in OUTPUT_REDIRECTS or token == "<":
            if kept and kept[-1].isdigit():
                kept.pop()
            if i + 1 < len(tokens):
                redirects.append((token, tokens[i + 1]))
                skip = True
            continue
        if token == "<<<":
            if i + 1 < len(tokens):
                redirects.append((token, tokens[i + 1]))
                skip = True
            continue
        if token in {">&", "<&", "<>"}:
            if kept and kept[-1].isdigit():
                kept.pop()
            if token == ">&" and i + 1 < len(tokens) and not re.fullmatch(r"\d*-?", tokens[i + 1]):
                redirects.append(("&>", tokens[i + 1]))  # `cmd >& FILE` sends both outputs to FILE, as `&>` does
            skip = True
            continue
        kept.append(token)
    return kept, redirects


def inline_code(tokens: list[str]) -> str | None:
    """The code an interpreter is given on the command line (python -c CODE, node --eval CODE), or None."""
    found = scripts.inline_code(tokens)
    return found[0] if found else None


def code_arguments(tokens: list[str]) -> list[str]:
    """The words after the code an interpreter is given (python -c CODE a b gives a and b)."""
    found = scripts.inline_code(tokens)
    return [t for t in found[1] if t != "--"] if found else []


# printf formats that print each word on its own: what ends a word, as typed on the command line.
PRINTF_EACH = {"%s\\n": "\n", "%s\\0": "\0", "%s ": " "}


def echoed_words(producer: list[str], xargs_tokens: list[str], cwd: str) -> list[str] | None:
    """The words `echo a b | xargs ...` passes on: a and b. None when they cannot be read from the line.

    xargs splits what it reads at blanks, so a quoted "a b" is two files; with -0 it splits only at
    the zero byte that `printf '%s\\0' a b` puts after each word. Escapes (echo -e), other formats,
    variables and xargs options that change the splitting (-d, -I, -L, -E) make the words unknown.
    """
    if not producer:
        return None
    options = xargs_options(xargs_tokens)
    if any(t in ("-d", "--delimiter", "-L", "-E", "--max-lines", "-l", "-e", "--eof") for t in options):
        return None
    # With -I each input line is one word, blanks and all.
    lines = xargs_replace(xargs_tokens) is not None
    nul = any(t in ("-0", "--null") for t in options)
    program, words = os.path.basename(producer[0]), list(producer[1:])
    if program == "echo":
        while words and words[0] in ("-n", "-E"):
            words.pop(0)
        if nul:
            return None
    elif program == "printf" and words and words[0] in PRINTF_EACH:
        if (PRINTF_EACH[words.pop(0)] == "\0") != nul:
            return None
    else:
        return None
    if not words or words[0].startswith("-"):
        return None
    if any(ch in word for word in words for ch in "$`\\"):
        return None
    if lines and program == "echo":
        return [" ".join(words).strip()]
    out = []
    for word in words:
        for path in expand(word, cwd):
            out += [path] if nul or lines else path.split()
    return out or None
