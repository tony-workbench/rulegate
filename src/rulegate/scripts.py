"""Read the deletes inside a script file, so `sh scratch/x.sh` or `python3 scratch/x.py` is checked
by what the file does, not passed as an unknown program.

An agent that has learned a delete is stopped on the command line can write the same delete into a
file and run the file. Each reader here returns (shell lines, unclear): the shell lines that do the
same deletes, for the classifier to read as it reads any command, and a reason when the file
deletes something whose path cannot be worked out from the file and its arguments. A file that
deletes nothing gives ([], None).
"""

import ast
import os
import re
import shlex
from dataclasses import dataclass

# How far into a script file the reader looks; a longer file is read up to here.
MAX_BYTES = 256 * 1024
# The languages Rulegate can read the deletes of. A program in another language (PHP, Lua, PowerShell
# ...) that runs code or a script file is asked about: what it does cannot be read.
READERS = {"python", "node", "perl", "ruby", "applescript", "awk"}
EXTENSIONS = {".sh": "shell", ".bash": "shell", ".zsh": "shell", ".ksh": "shell", ".csh": "shell", ".tcsh": "shell",
              ".fish": "shell", ".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node", ".ts": "node",
              ".mts": "node", ".cts": "node", ".tsx": "node", ".jsx": "node", ".rb": "ruby", ".pl": "perl",
              ".php": "php", ".lua": "lua", ".r": "r", ".jl": "julia", ".tcl": "tcl", ".exp": "expect",
              ".ps1": "powershell", ".applescript": "applescript", ".scpt": "applescript", ".awk": "awk"}


@dataclass(frozen=True)
class Options:
    """How a program reads its own options, so the code, script file or input it runs can be found.

    Short options may be joined in one word (`-Bc`, `-lne`). `code` letters take code: the rest of the
    word or, if nothing is left, the next word. `file` letters take the script file the same way
    (php -f x.php). `value` letters take the rest of the word or the next word; `attached` letters take
    only the rest of the word; `digits` letters take only the digits after them. `stop` options run
    something that is not a file or code (python -m). A program whose code ends its options (python)
    passes every word after the code to it. Without `code_attached` the code is always the next word
    (node -pe CODE). `subcommands` name what the first word after the options does: "file" (the
    next word is the script, as in deno run x.ts), "code" (the next word is code, as in deno eval) or
    "other" (it runs no code given here, as in deno fmt). `words` are options spelled as whole words
    with one dash (pwsh -Command), by what they take: "code", "file", "value" or "other".
    """
    language: str
    code: str = ""
    code_long: frozenset = frozenset()
    file: str = ""
    value: str = ""
    value_long: frozenset = frozenset()
    attached: str = ""
    digits: str = ""
    stop: str = ""
    stop_long: frozenset = frozenset()
    code_ends_options: bool = False
    code_attached: bool = True
    subcommands: tuple = ()
    words: tuple = ()


NODE = Options("node", code="ep", code_long=frozenset({"--eval", "--print"}), value="r", code_attached=False,
               value_long=frozenset({"--require", "--import", "--loader", "--experimental-loader", "--input-type",
                                     "--title", "--env-file", "--conditions", "--tsconfig"}),
               stop_long=frozenset({"--version", "--help"}))
PYTHON = Options("python", code="c", value="WX", stop="mV", value_long=frozenset({"--check-hash-based-pycs"}),
                 stop_long=frozenset({"--version", "--help"}), code_ends_options=True)
RUBY = Options("ruby", code="e", value="rICE", attached="ix0KTWF")
# Subcommands of programs that run JavaScript or TypeScript files and also do other work.
BUN_WORDS = (("run", "file"), ("exec", "other"), ("x", "other"), ("install", "other"), ("i", "other"),
             ("add", "other"), ("remove", "other"), ("rm", "other"), ("update", "other"), ("link", "other"),
             ("unlink", "other"), ("pm", "other"), ("init", "other"), ("create", "other"), ("upgrade", "other"),
             ("build", "other"), ("test", "other"), ("outdated", "other"), ("publish", "other"),
             ("patch", "other"), ("audit", "other"), ("info", "other"), ("why", "other"), ("repl", "other"))
DENO_WORDS = (("run", "file"), ("serve", "file"), ("eval", "code"), ("install", "other"), ("i", "other"),
              ("add", "other"), ("remove", "other"), ("uninstall", "other"), ("test", "other"), ("fmt", "other"),
              ("lint", "other"), ("check", "other"), ("task", "other"), ("compile", "other"), ("bench", "other"),
              ("upgrade", "other"), ("info", "other"), ("doc", "other"), ("repl", "other"), ("cache", "other"),
              ("coverage", "other"), ("types", "other"), ("init", "other"), ("jupyter", "other"),
              ("publish", "other"), ("outdated", "other"), ("clean", "other"), ("completions", "other"),
              ("help", "other"), ("vendor", "other"), ("lsp", "other"))
INTERPRETERS = {
    "python": PYTHON, "pypy": PYTHON, "jython": PYTHON, "ipython": PYTHON,
    "node": NODE, "nodejs": NODE,
    "bun": Options("node", code="ep", code_long=frozenset({"--eval", "--print"}), value="r", code_attached=False,
                   value_long=frozenset({"--require", "--preload", "--cwd", "--env-file", "--config", "--tsconfig-override"}),
                   stop_long=frozenset({"--version", "--help", "--revision"}), subcommands=BUN_WORDS),
    "deno": Options("node", value="cL", code_attached=False,
                    value_long=frozenset({"--config", "--import-map", "--location", "--seed", "--cert", "--ext",
                                          "--log-level"}),
                    stop="hV", stop_long=frozenset({"--version", "--help"}), subcommands=DENO_WORDS),
    "tsx": Options("node", code="ep", code_long=frozenset({"--eval", "--print"}), value="r", code_attached=False,
                   value_long=NODE.value_long, stop="hv", stop_long=frozenset({"--version", "--help"}),
                   subcommands=(("watch", "file"),)),
    "ts-node": Options("node", code="ep", code_long=frozenset({"--eval", "--print"}), value="rPOCI",
                       code_attached=False, stop="hv", stop_long=frozenset({"--version", "--help"}),
                       value_long=frozenset({"--require", "--project", "--compiler-options", "--compiler", "--ignore",
                                             "--cwd", "--dir", "--scope-dir"})),
    "perl": Options("perl", code="eE", value="IMm", attached="ixdDF", digits="l0C"),
    "ruby": RUBY, "jruby": RUBY, "truffleruby": RUBY,
    "php": Options("php", code="rBRE", file="f", value="cdzt", stop="lvmihsSa",
                   stop_long=frozenset({"--version", "--help", "--info", "--modules"})),
    "lua": Options("lua", code="e", value="l", stop="v"), "luajit": Options("lua", code="e", value="lbj", stop="v"),
    "Rscript": Options("r", code="e", stop_long=frozenset({"--version", "--help"})),
    # R itself runs code given with -e, or a file given with -f (R --vanilla -e '...', R -f x.R).
    "R": Options("r", code="e", file="f", value="g", stop_long=frozenset({"--version", "--help"})),
    "julia": Options("julia", code="eE", value="pJCtL", stop="vh", stop_long=frozenset({"--version", "--help"})),
    "tclsh": Options("tcl"), "wish": Options("tcl"),
    "expect": Options("expect", code="c", file="f", stop="v"),
    "osascript": Options("applescript", code="e", value="ls", stop_long=frozenset({"--help"})),
    "pwsh": Options("powershell", words=(("-command", "code"), ("-c", "code"), ("-encodedcommand", "code"),
                                         ("-e", "code"), ("-ec", "code"), ("-file", "file"), ("-f", "file"),
                                         ("-executionpolicy", "value"), ("-ex", "value"), ("-ep", "value"),
                                         ("-workingdirectory", "value"), ("-wd", "value"), ("-version", "other"),
                                         ("-v", "other"), ("-help", "other"), ("-h", "other"),
                                         ("-configurationname", "value"), ("-settingsfile", "value"),
                                         ("-inputformat", "value"), ("-outputformat", "value"),
                                         ("-windowstyle", "value"))),
}
INTERPRETERS["powershell"] = INTERPRETERS["pwsh"]
SHELL_NAMES = {"sh", "bash", "zsh", "dash", "ksh", "ash", "mksh", "oksh", "loksh", "yash", "posh", "hush", "rbash",
               "fish", "csh", "tcsh"}
# Shell options that take a value: the next word (bash -o errexit, bash --rcfile x, fish -C init).
SHELL_VALUE = {"o", "O", "C"}
SHELL_VALUE_LONG = {"--rcfile", "--init-file", "--init-command", "--features", "--debug", "--profile"}


def program_name(word):
    """python3.12 is python, /usr/bin/bash is bash, pypy3 is pypy."""
    name = os.path.basename(word)
    return name if name in INTERPRETERS else name.rstrip("0123456789.")


def interpreter_start(tokens):
    """How an interpreter is started: (mode, value, arguments), or None if it is not one.

    mode is "code" (value: the code given on the command line, several -e joined by lines), "file"
    (value: the script file), "stdin" (it runs what it reads from standard input) or "other"
    (python -m, a module and not a file; deno fmt, a subcommand that runs no code given here).
    """
    spec = INTERPRETERS.get(program_name(tokens[0])) if tokens else None
    if spec is None:
        return None
    codes, files, at, words = [], [], 1, dict(spec.words)
    subcommand = None
    while at < len(tokens):
        token = tokens[at]
        if token == "--":
            at += 1
            break
        if token == "-" or not token.startswith("-"):
            if spec.subcommands and subcommand is None and not codes and not files:
                subcommand = dict(spec.subcommands).get(token)
                if subcommand == "other":
                    return ("other", None, [])
                if subcommand is not None:
                    at += 1
                    continue
                subcommand = "file"  # deno x.ts, bun x.ts: a file with no subcommand
            break
        if words:
            name, _, inline = token.partition(":")
            took = words.get(name.lower())
            if took == "other":
                return ("other", None, [])
            if took in ("code", "file"):
                given = inline or (tokens[at + 1] if at + 1 < len(tokens) else None)
                if given is not None:
                    (codes if took == "code" else files).append(given)
                at += 1 if inline else 2
                if took == "file":
                    break
                continue
            at += 2 if took == "value" and not inline else 1
            continue
        if token.startswith("--"):
            name, eq, value = token.partition("=")
            if name in spec.stop_long:
                return ("other", None, [])
            if name in spec.code_long:
                if eq:
                    codes.append(value)
                elif at + 1 < len(tokens):
                    codes.append(tokens[at + 1])
                    at += 1
                at += 1
                if spec.code_ends_options:
                    break
                continue
            at += 1 if eq or name not in spec.value_long else 2
            continue
        letters, i, next_word = token[1:], 0, False
        while i < len(letters):
            ch, rest = letters[i], letters[i + 1:]
            if ch in spec.stop:
                return ("other", None, [])
            if ch in spec.code or ch in spec.file:
                found = codes if ch in spec.code else files
                if rest and (spec.code_attached or ch in spec.file):
                    found.append(rest)
                elif at + 1 < len(tokens):
                    found.append(tokens[at + 1])
                    next_word = True
                break
            if ch in spec.value:
                next_word = not rest
                break
            if ch in spec.attached:
                break
            i += 1
            if ch in spec.digits:
                while i < len(letters) and letters[i].isdigit():
                    i += 1
        at += 2 if next_word else 1
        if (codes and spec.code_ends_options) or files:
            break
    rest = list(tokens[at:])
    if subcommand == "code":
        return ("code", rest[0], rest[1:]) if rest else ("other", None, [])
    if codes:
        return ("code", "\n".join(codes), rest)
    if files:
        return ("file", files[-1], rest)
    if not rest or rest[0] == "-":
        return ("stdin", None, rest[1:])
    return ("file", rest[0], rest[1:])


def inline_code(tokens):
    """(code, the words after it) for code given on the command line (python -Bc CODE a), or None."""
    start = interpreter_start(tokens)
    return (start[1], start[2]) if start and start[0] == "code" else None


def shell_start(tokens):
    """How a shell is started: (mode, value, arguments).

    mode is "command" (bash -c, in any option cluster such as -lc; value: the command, None if missing),
    "file" (value: the script file) or "stdin" (it reads its commands from standard input: no script,
    or -s). The arguments are $0, $1 ... for a command, and $1, $2 ... for a file or standard input.
    """
    at, command, stdin = 1, False, False
    while at < len(tokens):
        token = tokens[at]
        if token in ("--", "-"):
            at += 1
            break
        if token.startswith("--"):
            at += 2 if token in SHELL_VALUE_LONG else 1
            continue
        if not token.startswith(("-", "+")) or len(token) == 1:
            break
        letters = token[1:]
        command = command or (token[0] == "-" and "c" in letters)
        stdin = stdin or (token[0] == "-" and "s" in letters)
        at += 2 if any(ch in SHELL_VALUE for ch in letters) else 1
    rest = list(tokens[at:])
    if command:
        return ("command", rest[0] if rest else None, rest[1:])
    if stdin or not rest:
        return ("stdin", None, rest)
    return ("file", rest[0], rest[1:])


def language_of(path, text, run_by=None):
    """The language a script file is written in: from the program that runs it, its first line or its name."""
    if run_by:
        return run_by
    first = text.split("\n", 1)[0] if text.startswith("#!") else ""
    if first:
        words = first[2:].split()
        name = os.path.basename(words[0]) if words else ""
        if name == "env" and len(words) > 1:
            name = os.path.basename(words[-1] if words[1].startswith("-") else words[1])
        name = program_name(name)
        if name in SHELL_NAMES:
            return "shell"
        if name in INTERPRETERS:
            return INTERPRETERS[name].language
        if name in AWK_NAMES:
            return "awk"
    return EXTENSIONS.get(os.path.splitext(path)[1].lower())


def interpreter_script(tokens):
    """(language, script, arguments) for `python3 x.py a b`; None when no script file is given."""
    start = interpreter_start(tokens)
    if start is None or start[0] != "file":
        return None
    return INTERPRETERS[program_name(tokens[0])].language, start[1], start[2]


# --- shell --------------------------------------------------------------------------------------

def shell_text(text):
    """The script with comment lines dropped and its functions taken out: (text, {name: body})."""
    lines = [line for line in text.split("\n") if not line.lstrip().startswith("#")]
    text = "\n".join(lines)
    functions, out, at = {}, [], 0
    start = re.compile(r"(?m)^[ \t]*(?:function[ \t]+)?([A-Za-z_][\w-]*)[ \t]*(?:\(\))?[ \t]*\{")
    for match in start.finditer(text):
        if match.start() < at:
            continue
        if "()" not in match.group(0) and not match.group(0).lstrip().startswith("function"):
            continue
        end = closing_brace(text, match.end())
        if end is None:
            continue
        out.append(text[at:match.start()])
        functions[match.group(1)] = text[match.end():end]
        at = end + 1
    out.append(text[at:])
    return "".join(out), functions


def closing_brace(text, at):
    depth, quote = 1, None
    while at < len(text):
        ch = text[at]
        if quote:
            if ch == quote and text[at - 1] != "\\":
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return at
        at += 1
    return None


# --- Python -------------------------------------------------------------------------------------

PY_DELETES = {("os", "remove"): ["rm"], ("os", "unlink"): ["rm"], ("os", "rmdir"): ["rmdir"],
              ("os", "removedirs"): ["rmdir"], ("shutil", "rmtree"): ["rm", "-r"]}
PY_RUNS = {("os", "system"), ("subprocess", "run"), ("subprocess", "call"), ("subprocess", "check_call"),
           ("subprocess", "check_output"), ("subprocess", "Popen"), ("os", "popen"), ("subprocess", "getoutput"),
           ("subprocess", "getstatusoutput")}
# Other calls that start a program, whose command Rulegate does not read: any of them makes the file unclear.
PY_STARTS = re.compile(r"^(?:exec[lv]p?e?|spawn[lv]p?e?|posix_spawnp?|startfile)$")


# Calls that write a whole file given as the first argument (pandas, numpy, matplotlib): it is replaced.
PY_SAVES = {"to_csv", "to_json", "to_excel", "to_parquet", "to_pickle", "to_feather", "to_hdf", "to_stata",
            "to_orc", "to_xml", "savefig", "savetxt", "savez", "savez_compressed",
            # polars
            "write_csv", "write_parquet", "write_json", "write_ndjson", "write_ipc", "write_excel", "write_avro",
            "sink_csv", "sink_parquet", "sink_ipc", "sink_ndjson"}
PY_SAVE_KEYWORDS = ("path_or_buf", "path", "excel_writer", "fname", "file")
PY_OPEN_MODULES = {"io", "codecs", "gzip", "bz2", "lzma"}
PY_COPIES = {("shutil", "copy"): ["cp"], ("shutil", "copy2"): ["cp"], ("shutil", "copyfile"): ["cp"],
             ("shutil", "copytree"): ["cp", "-r"]}
PY_MOVES = {("os", "rename"), ("os", "replace"), ("os", "renames"), ("shutil", "move")}
# Function names that delete, move or run something: code that picks one of them by a name worked out
# when it runs (getattr(os, 're' + 'move')) is read as code Rulegate cannot follow.
PY_RISKY_NAMES = {"remove", "unlink", "rmdir", "removedirs", "rmtree", "rename", "replace", "renames", "move",
                  "truncate", "system", "popen", "run", "call", "check_call", "check_output", "Popen", "getoutput",
                  "getstatusoutput", "write_text", "write_bytes", "open", "copy", "copy2", "copyfile", "copytree"}
# Modules whose functions delete, move or run things.
PY_RISKY_MODULES = {"os", "shutil", "subprocess", "pty", "pathlib", "sys", "os.path", "importlib", "builtins"}
# SQL that drops, empties or rewrites a whole table: for a database of data no rule lets be deleted, a delete.
# A WHERE that holds for every row (1=1, true, 'a'='a', id=id) leaves out no row: it is no WHERE.
ALWAYS_TRUE_WHERE = (r"\bWHERE\s+\(?\s*(?:(?P<n>\d+)\s*=\s*(?P=n)|TRUE|1|NOT\s+FALSE|'(?P<s>[^']*)'\s*=\s*'(?P=s)'"
                     r"|(?P<c>[A-Za-z_][\w.]*)\s*=\s*(?P=c))\s*\)?\s*(?:;|\Z|--|RETURNING\b)")
DESTRUCTIVE_SQL = re.compile(r"\b(?:DROP|TRUNCATE)\b|\b(?:DELETE\s+FROM|UPDATE)\b(?:(?![^;]*\bWHERE\b)|[^;]*?"
                             + ALWAYS_TRUE_WHERE + ")", re.I)


def write_over(path):
    """The shell line for code that writes new text over a whole file. Like `cmd > f` with a command that prints
    something, it is an edit of an ordinary file and, for data a rule keeps from being deleted, its delete.
    Emptying a file (os.truncate) stays `: > f`."""
    return f"printf %s new-text > {shlex.quote(path)}"


def is_write_over(words):
    """True for the words of a write_over line."""
    return words[:3] == ["printf", "%s", "new-text"] and len(words) == 5 and words[3] == ">"


@dataclass
class Effects:
    """What a piece of code does to files: shell `lines` that do the same, `unclear` when a delete or a
    command cannot be read, `write_unclear` when it writes to a file whose path cannot be worked out,
    and the modules it `imports` as (level, module, names) for Python or relative paths for JavaScript."""
    lines: list
    unclear: str = None
    write_unclear: str = None
    imports: list = None
    writes: list = None  # shell lines for the files it writes, moves or copies (apart from its deletes)
    dynamic: str = None  # why the code calls a function it names only when it runs (getattr, __import__)
    databases: list = None  # (database file, SQL or None when not known) for each SQLite database it changes
    # Writes to a path known only in part, as (shape, what): the path's shape has its known text and
    # ANY_TEXT (or UNDER) where a part is worked out when the code runs (open(f'out/{i}.json', 'w')).
    # Each is also in write_unclear; `unshaped` is the first such write whose path has no shape at all.
    shaped: list = None
    unshaped: str = None


# In the shape of a path: any text here (a name worked out when the code runs) ...
ANY_TEXT = "*"
# ... and the folder before it, or any path inside it (the first folder os.walk gives, then each below it).
UNDER = "\x01"


def python_script_commands(code, args=()):
    effects = python_effects(code, args)
    return effects.lines, effects.unclear


PY_TRACKED = ("os", "shutil", "subprocess", "sys", "pathlib", "os.path", "pty", "fileinput", "importlib", "glob",
              "sqlite3", "sqlalchemy")
LISTED_LIMIT = 200  # files a loop over a folder (Path('tests').glob('*.py')) is read for at most


def listed(folder, pattern, how, cwd):
    """The paths a loop over a folder named in the code goes through, read from the disk: Path(folder).glob(pattern),
    .rglob(pattern), .iterdir(), glob.glob(pattern) (folder None) or os.listdir(folder) (names only). None when the
    folder is not known here or holds too many."""
    if cwd is None:
        return None
    import glob as globlib
    from pathlib import Path
    base = os.path.join(cwd, folder or "")
    try:
        if how == "listdir":
            names = sorted(os.listdir(base))
            return set(names) if len(names) <= LISTED_LIMIT else None
        if how == "glob.glob":
            found = sorted(globlib.glob(os.path.join(cwd, pattern), recursive=True))
        elif how == "iterdir":
            found = sorted(str(p) for p in Path(base).iterdir())
        else:
            found = []
            for p in (Path(base).rglob(pattern) if how == "rglob" else Path(base).glob(pattern)):
                found.append(str(p))
                if len(found) > LISTED_LIMIT:
                    return None
    except (OSError, ValueError, NotImplementedError):
        return None
    if len(found) > LISTED_LIMIT:
        return None
    return {os.path.relpath(p, cwd) for p in found}


def python_effects(code, args=(), script=None, cwd=None):
    """Read a Python file: its deletes, the commands it runs, the files it writes and its imports.

    `script` is the file's own path (for __file__), or None for code given on the command line. `cwd` is the
    folder it runs in, for loops over a folder the code names."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return Effects([], "the file is not Python Rulegate can parse" if DELETE_WORDS.search(code) else None,
                       "the file is not Python Rulegate can parse" if re.search(r"\bopen\s*\(|\.to_\w+\(|write", code)
                       else None, [])
    imported = {}  # local name -> (module, attribute): from os import remove gives remove -> (os, remove)
    modules = {"os": "os", "shutil": "shutil", "subprocess": "subprocess", "sys": "sys", "pathlib": "pathlib", "pty": "pty"}
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in PY_TRACKED or a.name in PY_OPEN_MODULES:
                    modules[a.asname or a.name] = a.name
                imports.append((0, a.name, []))
        elif isinstance(node, ast.ImportFrom):
            if node.module in PY_TRACKED and not node.level:
                for a in node.names:
                    imported[a.asname or a.name] = (node.module, a.name)
            imports.append((node.level or 0, node.module or "", [a.name for a in node.names]))

    values = {}  # name -> set of texts it may hold; None when one of its values cannot be worked out
    paths = set()  # names that hold a pathlib path
    handles = set()  # names that hold an open file (with open(...) as f), not a path
    unclear, write_unclear = [], []
    shapes = {}  # name -> the shape of a path it holds when its text is not known (see Effects.shaped)
    shaped, shaped_at = [], set()  # the shapes, and which reasons in write_unclear they stand for

    def is_path_maker(func):
        if isinstance(func, ast.Name):
            return func.id == "Path" or imported.get(func.id) == ("pathlib", "Path")
        return (isinstance(func, ast.Attribute) and func.attr in ("Path", "PurePath", "PosixPath")
                and isinstance(func.value, ast.Name) and modules.get(func.value.id) == "pathlib")

    def is_path(node):
        """True when an expression is a pathlib path (Path('x'), p / 'y', p.parent)."""
        if isinstance(node, ast.Call):
            if is_path_maker(node.func):
                return True
            return (isinstance(node.func, ast.Attribute) and node.func.attr in
                    ("resolve", "absolute", "with_suffix", "with_name", "with_stem", "joinpath", "expanduser", "cwd", "home")
                    and (is_path(node.func.value) or is_path_maker(node.func.value)))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return is_path(node.left)
        if isinstance(node, ast.Attribute) and node.attr in ("parent",):
            return is_path(node.value)
        return isinstance(node, ast.Name) and node.id in paths

    def one(found):
        return next(iter(found)) if found is not None and len(found) == 1 else None

    def resolve(node):
        """The texts an expression may be, or None when that cannot be worked out."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):
            if node.id == "__file__" and script:
                return {script}
            if node.id not in values and imported.get(node.id) == ("sys", "executable"):
                return {"python3"}  # from sys import executable
            return values.get(node.id) if node.id in values else None
        if (isinstance(node, ast.Attribute) and node.attr == "executable" and isinstance(node.value, ast.Name)
                and modules.get(node.value.id) == "sys"):
            return {"python3"}  # the Python running the file: running it runs python
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
                and isinstance(node.value.value, ast.Name) and modules.get(node.value.value.id) == "sys"
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int)):
            at = node.slice.value
            return {args[at - 1]} if 1 <= at <= len(args) else None
        if isinstance(node, ast.Call) and is_path_maker(node.func) and len(node.args) == 1 and not node.keywords:
            return resolve(node.args[0])
        if isinstance(node, ast.Call) and is_path_maker(node.func) and len(node.args) > 1 and not node.keywords:
            parts = [one(resolve(a)) for a in node.args]
            return {os.path.join(*parts)} if all(p is not None for p in parts) else None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str" and len(node.args) == 1:
            return resolve(node.args[0])
        if isinstance(node, ast.Call) and not node.keywords and dotted(node.func) == ("os", "getcwd"):
            return {"."}
        if isinstance(node, ast.Call) and len(node.args) >= 1 and not node.keywords and dotted(node.func) == ("os.path", "join"):
            return joined([resolve(a) for a in node.args], os.path.join)
        if isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords and dotted(node.func) in (
                ("os.path", "dirname"), ("os.path", "abspath"), ("os.path", "realpath"), ("os.path", "normpath"),
                ("os.path", "expanduser")):
            found = one(resolve(node.args[0]))
            if found is None:
                return None
            return {os.path.dirname(found) if dotted(node.func)[1] == "dirname" else os.path.normpath(found)}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and is_path(node.func.value):
            base = one(resolve(node.func.value))
            if node.func.attr in ("resolve", "absolute", "expanduser") and not node.args and base is not None:
                return {os.path.normpath(base)}
            if node.func.attr == "joinpath" and base is not None:
                parts = [one(resolve(a)) for a in node.args]
                return {os.path.join(base, *parts)} if all(p is not None for p in parts) else None
            if node.func.attr in ("with_suffix", "with_name") and base is not None and len(node.args) == 1:
                given = one(resolve(node.args[0]))
                if given is None:
                    return None
                if node.func.attr == "with_name":
                    return {os.path.join(os.path.dirname(base), given)}
                return {os.path.splitext(base)[0] + given}
            if node.func.attr == "cwd":
                return {"."}
            return None
        if isinstance(node, ast.Attribute) and node.attr == "parent" and is_path(node.value):
            base = one(resolve(node.value))
            return {os.path.dirname(os.path.normpath(base)) or "."} if base is not None else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
            return joined([resolve(node.left), resolve(node.right)],
                          os.path.join if isinstance(node.op, ast.Div) else (lambda a, b: a + b))
        if isinstance(node, ast.JoinedStr):
            text = ""
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    text += part.value
                elif isinstance(part, ast.FormattedValue) and part.format_spec is None and part.conversion in (-1, 115):
                    found = one(resolve(part.value))
                    if found is None:
                        return None
                    text += found
                else:
                    return None
            return {text}
        if isinstance(node, ast.IfExp):
            a, b = resolve(node.body), resolve(node.orelse)
            return a | b if a is not None and b is not None else None
        return None

    def joined(parts, how):
        """Every way the parts may be put together (a loop variable may hold several names), or None."""
        if any(p is None for p in parts):
            return None
        result = [()]
        for p in parts:
            result = [r + (x,) for r in result for x in sorted(p)]
            if len(result) > LISTED_LIMIT:
                return None
        out = set()
        for r in result:
            try:
                out.add(how(*r))
            except TypeError:
                return None
        return out

    def shape(node):
        """The shape of a path an expression gives: its known text, with ANY_TEXT where a part is not known."""
        found = resolve(node)
        if found is not None and len(found) == 1:
            return next(iter(found)).replace(ANY_TEXT, "?")
        if isinstance(node, ast.Name):
            return shapes.get(node.id, ANY_TEXT)
        if isinstance(node, ast.JoinedStr):
            text = ""
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    text += part.value
                elif isinstance(part, ast.FormattedValue):
                    text += shape(part.value) if part.format_spec is None else ANY_TEXT
                else:
                    text += ANY_TEXT
            return text
        if isinstance(node, ast.Call) and node.args and not node.keywords and (
                dotted(node.func) == ("os.path", "join") or (is_path_maker(node.func))):
            return os.path.join(*[shape(a) for a in node.args])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str" and len(node.args) == 1:
            return shape(node.args[0])
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return os.path.join(shape(node.left), shape(node.right))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return shape(node.left) + shape(node.right)
        return ANY_TEXT

    def dotted(func):
        if isinstance(func, ast.Name) and func.id in imported:
            return imported[func.id]
        if isinstance(func, ast.Attribute):
            base = func.value
            if isinstance(base, ast.Name) and base.id in modules:
                return (modules[base.id], func.attr)
            if (isinstance(base, ast.Attribute) and base.attr == "path" and isinstance(base.value, ast.Name)
                    and modules.get(base.value.id) == "os"):
                return ("os.path", func.attr)
        return None

    def bind(name, found):
        if name in values and values[name] is None:
            return
        values[name] = None if found is None else (values.get(name) or set()) | found

    # Names: plain assignments and loop variables first, then function parameters from the calls
    # that give them a value (a parameter given only names worked out above is filled in too).
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                if isinstance(target, ast.Name):
                    if is_path(node.value):
                        paths.add(target.id)
                    bind(target.id, resolve(node.value))
                    if values.get(target.id) is None and (target.id not in shapes or shapes[target.id] != ANY_TEXT):
                        given = shape(node.value)
                        # A name given different shapes in different places holds any path.
                        shapes[target.id] = given if shapes.get(target.id, given) == given else ANY_TEXT
        elif (isinstance(node, (ast.For, ast.AsyncFor)) and isinstance(node.target, ast.Tuple) and node.target.elts
              and isinstance(node.iter, ast.Call) and dotted(node.iter.func) == ("os", "walk") and node.iter.args):
            # for root, dirs, files in os.walk('tests'): root is tests, then each folder inside it.
            top = one(resolve(node.iter.args[0]))
            first = node.target.elts[0]
            if isinstance(first, ast.Name):
                shapes[first.id] = (top.rstrip("/") + UNDER) if top else ANY_TEXT
        elif isinstance(node, (ast.For, ast.AsyncFor)) and isinstance(node.target, ast.Name):
            items = node.iter.elts if isinstance(node.iter, (ast.List, ast.Tuple, ast.Set)) else None
            if (isinstance(node.iter, ast.Call) and isinstance(node.iter.func, ast.Attribute)
                    and node.iter.func.attr in ("glob", "rglob", "iterdir") and is_path(node.iter.func.value)):
                paths.add(node.target.id)
                folder = one(resolve(node.iter.func.value))
                pattern = one(resolve(node.iter.args[0])) if node.iter.args else None
                how = node.iter.func.attr
                if folder is not None and (pattern is not None or how == "iterdir"):
                    bind(node.target.id, listed(folder, pattern, how, cwd))
                    continue
            elif isinstance(node.iter, ast.Call) and dotted(node.iter.func) in (("os", "listdir"), ("glob", "glob"),
                                                                                ("glob", "iglob")):
                given = one(resolve(node.iter.args[0])) if node.iter.args else None
                how = "listdir" if dotted(node.iter.func)[0] == "os" else "glob.glob"
                if given is not None:
                    bind(node.target.id, listed(given if how == "listdir" else None, given, how, cwd))
                    continue
            found = set()
            for item in items or []:
                one_item = resolve(item)
                if one_item is None:
                    found = None
                    break
                found |= one_item
            bind(node.target.id, found if items is not None else None)
        elif isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name):
            bind(node.optional_vars.id, None)
            handles.add(node.optional_vars.id)
    for name, fn in functions.items():
        params = [a.arg for a in fn.args.args]
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name:
                for param, given in zip(params, node.args):
                    bind(param, resolve(given))
                for kw in node.keywords:
                    if kw.arg in params:
                        bind(kw.arg, resolve(kw.value))
    for fn in functions.values():
        for a in fn.args.args:
            values.setdefault(a.arg, None)  # a parameter no call gives a known value

    def write_line(found, line, what, node=None):
        """Lines that write each path in `found`, or a reason the path is not known (and the shape of the
        path the expression `node` gives, when it has a known part)."""
        if found is None:
            write_unclear.append(f"{what} writes to a path worked out when the file runs")
            form = shape(node) if node is not None else ANY_TEXT
            if not form.startswith((ANY_TEXT, UNDER)):
                shaped.append((form, what))
                shaped_at.add(len(write_unclear) - 1)
            return []
        return [line(p) for p in sorted(found)]

    def opened(call, mode_at, path):
        """open(path, mode): `: > f` for w or x (the file is emptied), `: >> f` for a or +; nothing for a read."""
        mode = call.args[mode_at] if len(call.args) > mode_at else next(
            (k.value for k in call.keywords if k.arg == "mode"), None)
        if mode is None:
            return []
        if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
            write_unclear.append("open() with a mode worked out when the file runs")
            return []
        if "w" in mode.value or "x" in mode.value or ("+" in mode.value and "a" not in mode.value and rewinds):
            # Opened to write (or r+ with a seek or a truncate, which writes the file over in place).
            return write_line(resolve(path) if path is not None else None, write_over, "open()", path)
        if "a" in mode.value or "+" in mode.value:
            return write_line(resolve(path) if path is not None else None, lambda p: f": >> {shlex.quote(p)}", "open()",
                              path)
        return []

    def two(node, what):
        """(source texts, destination texts) of a copy or a move; None for one that cannot be worked out."""
        src = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg in ("src", "source")), None)
        dst = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg in ("dst", "target")), None)
        return (resolve(src) if src is not None else None), (resolve(dst) if dst is not None else None)

    rewinds = bool(re.search(r"\.(?:seek|truncate)\s*\(|\bftruncate\b", code))
    lines, writes, dynamic, databases, connects = [], [], [], [], []
    sql = []  # the SQL texts the code runs (None for one worked out when it runs)

    def builtin(func, name):
        return isinstance(func, ast.Name) and func.id == name and name not in imported and name not in functions

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        which = dotted(node.func)
        func = node.func
        if builtin(func, "getattr") and len(node.args) >= 2:
            owner = node.args[0]
            names = resolve(node.args[1])
            risky_owner = (isinstance(owner, ast.Name) and modules.get(owner.id) in PY_RISKY_MODULES) or is_path(owner)
            if risky_owner and (names is None or names & PY_RISKY_NAMES):
                dynamic.append("getattr() picks a function by a name worked out when the file runs")
            continue
        if (builtin(func, "__import__") or which == ("importlib", "import_module")) and node.args:
            names = resolve(node.args[0])
            if not isinstance(node.args[0], ast.Constant) or names is None or names & PY_RISKY_MODULES:
                dynamic.append("it imports a module by a name worked out when the file runs")
            continue
        if which in (("sqlite3", "connect"), ("sqlalchemy", "create_engine")) or (
                isinstance(func, ast.Name) and func.id in ("connect", "create_engine")
                and imported.get(func.id, (None,))[0] in ("sqlite3", "sqlalchemy")):
            given = node.args[0] if node.args else next((k.value for k in node.keywords
                                                          if k.arg in ("database", "url")), None)
            found = resolve(given) if given is not None else None
            if found is None:
                connects.append(None)
            else:
                for name in found:
                    if name.startswith("sqlite:"):
                        name = re.sub(r"^sqlite:/{3}", "", name.split("?")[0])
                    if name and name != ":memory:" and "://" not in name:
                        connects.append(name)
            continue
        if isinstance(func, ast.Attribute) and func.attr in ("execute", "executescript", "executemany", "exec_driver_sql"):
            given = node.args[0] if node.args else None
            if isinstance(given, ast.Call) and isinstance(given.func, (ast.Name, ast.Attribute)) and \
                    (getattr(given.func, "id", None) or getattr(given.func, "attr", None)) == "text" and given.args:
                given = given.args[0]  # sqlalchemy.text("...")
            texts = resolve(given) if given is not None else None
            sql += [None] if texts is None else sorted(texts)
            continue
        if which in (("fileinput", "input"), ("fileinput", "FileInput")):
            inplace = next((k.value for k in node.keywords if k.arg == "inplace"), None)
            if inplace is None or (isinstance(inplace, ast.Constant) and not inplace.value):
                continue
            given = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "files"), None)
            items = given.elts if isinstance(given, (ast.List, ast.Tuple)) else [given] if given is not None else []
            found = set()
            for item in items:
                one_item = resolve(item)
                if one_item is None:
                    found = None
                    break
                found |= one_item
            if given is None:
                found = set(args) or None  # fileinput.input() with no files reads the script's arguments
            writes += write_line(found, write_over, "fileinput.input(inplace=True)")
            continue
        if which == ("os", "open") and node.args:
            flags = {n.attr if isinstance(n, ast.Attribute) else n.id for n in ast.walk(node.args[1])
                     if isinstance(n, (ast.Attribute, ast.Name))} if len(node.args) > 1 else set()
            if len(node.args) > 1 and not flags & {"O_TRUNC", "O_WRONLY", "O_RDWR", "O_APPEND", "O_RDONLY", "O_CREAT"}:
                write_unclear.append("os.open() with flags worked out when the file runs")
            elif "O_APPEND" in flags:
                writes += write_line(resolve(node.args[0]), lambda p: f": >> {shlex.quote(p)}", "os.open()")
            elif flags & {"O_TRUNC", "O_WRONLY", "O_RDWR"}:
                writes += write_line(resolve(node.args[0]), write_over, "os.open()")
            continue
        if which in PY_DELETES:
            found = resolve(node.args[0]) if node.args else None
            if found is None:
                unclear.append(f"{which[0]}.{which[1]} on a path worked out when the file runs")
            else:
                lines += [shlex.join(PY_DELETES[which] + ["--", p]) for p in found]
        elif which in PY_RUNS:
            given = node.args[0] if node.args else None
            if isinstance(given, (ast.List, ast.Tuple)):
                parts = [resolve(e) for e in given.elts]
                if all(p is not None and len(p) == 1 for p in parts):
                    lines.append(shlex.join(next(iter(p)) for p in parts))
                else:
                    unclear.append(f"{which[0]}.{which[1]} runs a command worked out when the file runs")
            else:
                found = resolve(given) if given is not None else None
                if found is None:
                    unclear.append(f"{which[0]}.{which[1]} runs a command worked out when the file runs")
                else:
                    lines += sorted(found)
        elif which and which[0] in ("os", "subprocess", "pty") and (PY_STARTS.match(which[1]) or which[1] == "spawn"):
            unclear.append(f"{which[0]}.{which[1]} starts a program Rulegate does not read")
        elif (isinstance(func, ast.Name) and func.id == "open" and "open" not in imported) or (
                which and which[1] == "open" and which[0] in PY_OPEN_MODULES):
            writes += opened(node, 1, node.args[0] if node.args else next(
                (k.value for k in node.keywords if k.arg == "file"), None))
        elif which in PY_MOVES:
            src, dst = two(node, f"{which[0]}.{which[1]}")
            if src is not None and dst is not None:
                writes += [shlex.join(["mv", "--", s, d]) for s in sorted(src) for d in sorted(dst)]
            else:
                writes += [shlex.join(["rm", "--", s]) for s in sorted(src or [])]  # the file leaves its place
                writes += [write_over(d) for d in sorted(dst or [])]
                write_unclear.append(f"{which[0]}.{which[1]} moves a file whose path is worked out when the file runs")
        elif which in PY_COPIES:
            src, dst = two(node, f"{which[0]}.{which[1]}")
            if src is not None and dst is not None:
                writes += [shlex.join(PY_COPIES[which] + ["--", s, d]) for s in sorted(src) for d in sorted(dst)]
            else:
                writes += [shlex.join(["cat", "--", s]) for s in sorted(src or [])]
                writes += [write_over(d) for d in sorted(dst or [])]
                write_unclear.append(f"{which[0]}.{which[1]} copies to a path worked out when the file runs")
        elif which in (("os", "makedirs"), ("os", "mkdir")) or (
                isinstance(func, ast.Attribute) and func.attr == "mkdir" and is_path(func.value)):
            # A folder it makes is a write of that folder: the session's own afterwards.
            given = func.value if which is None else (node.args[0] if node.args else None)
            found = resolve(given) if given is not None else None
            writes += [shlex.join(["mkdir", "-p", "--", p]) for p in sorted(found or [])]
        elif which == ("os", "truncate"):
            writes += write_line(resolve(node.args[0]) if node.args else None, lambda p: f": > {shlex.quote(p)}",
                                "os.truncate")
        elif isinstance(func, ast.Attribute) and func.attr in ("unlink", "rmdir") and not node.args:
            base = func.value
            if isinstance(base, ast.Name) and base.id in modules:
                continue  # os.unlink() with no path is not a delete of anything
            found = resolve(base)
            if found is None:
                unclear.append(f".{func.attr}() on a path worked out when the file runs")
            else:
                lines += [shlex.join((["rm"] if func.attr == "unlink" else ["rmdir"]) + ["--", p]) for p in found]
        elif isinstance(func, ast.Attribute) and func.attr in ("write_text", "write_bytes"):
            writes += write_line(resolve(func.value), write_over, f".{func.attr}()", func.value)
        elif isinstance(func, ast.Attribute) and func.attr == "touch" and is_path(func.value):
            writes += write_line(resolve(func.value), lambda p: shlex.join(["touch", "--", p]), ".touch()", func.value)
        elif isinstance(func, ast.Attribute) and func.attr == "open" and is_path(func.value):
            writes += opened(node, 0, func.value)
        elif isinstance(func, ast.Attribute) and func.attr in ("rename", "replace") and is_path(func.value):
            src = resolve(func.value)
            dst = resolve(node.args[0]) if node.args else None
            if src is not None and dst is not None:
                writes += [shlex.join(["mv", "--", s, d]) for s in sorted(src) for d in sorted(dst)]
            else:
                writes += [shlex.join(["rm", "--", s]) for s in sorted(src or [])]
                writes += [write_over(d) for d in sorted(dst or [])]
                write_unclear.append(f".{func.attr}() moves a file whose path is worked out when the file runs")
        elif isinstance(func, ast.Attribute) and func.attr in PY_SAVES:
            given = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg in PY_SAVE_KEYWORDS), None)
            if given is None or (isinstance(given, ast.Constant) and given.value is None):
                continue  # df.to_csv() with no file gives the text back
            if (isinstance(given, ast.Name) and given.id in handles) or (
                    isinstance(given, ast.Attribute) and given.attr in ("stdout", "stderr")):
                continue  # an open file (read above where it is opened) or the terminal
            append = any(k.arg == "mode" and isinstance(k.value, ast.Constant) and "a" in str(k.value.value)
                         for k in node.keywords)
            writes += write_line(resolve(given), (lambda p: f": >> {shlex.quote(p)}") if append else write_over,
                                f".{func.attr}()", given)
    for name in connects:
        if name is None:
            write_unclear.append("it opens a database whose path is worked out when the file runs")
            continue
        for text in sql or []:
            databases.append((name, text))
    # The tree is read level by level, not in the order the code runs: moves and copies are read after the
    # writes, so a file the code writes and then moves into place (os.replace(tmp, path)) is known as its own.
    writes = ([w for w in writes if not w.startswith(("mv ", "cp "))]
              + [w for w in writes if w.startswith(("mv ", "cp "))])
    return Effects(widest(lines), unclear[0] if unclear else None, write_unclear[0] if write_unclear else None, imports,
                   writes, dynamic[0] if dynamic else None, databases, shaped,
                   next((r for i, r in enumerate(write_unclear) if i not in shaped_at), None))


# --- Node, Ruby, Perl -------------------------------------------------------------------------------

DELETE_WORDS = re.compile(r"\b(?:rmSync|unlinkSync|rmdirSync|rm|unlink|rmdir|rmtree|remove|removedirs|remove_tree|"
                          r"rm_rf|rm_r|rm_f|remove_dir|remove_entry|remove_entry_secure|delete|system|exec|execSync|spawn|"
                          r"spawnSync)\b")
_ARG = r"(?P<arg>'[^'\n]*'|\"[^\"\n$`{]*\"|`[^`$\n]*`|[\w$.\[\]]+)"
NODE_CALL = re.compile(r"(?:\b|(?<=\.))(?P<call>Deno\.removeSync|Deno\.remove|rmSync|unlinkSync|rmdirSync|rm|unlink|rmdir|"
                       r"execSync|exec|spawnSync|spawn)\s*\(\s*" + _ARG + r"(?P<rest>\s*(?:,[^)]*)?)\)")
RUBY_CALL = re.compile(r"\b(?P<call>FileUtils\.(?:rm_rf|rm_r|rm_f|rm|remove_dir|remove_entry_secure|remove_entry|rmdir|remove)|"
                       r"File\.(?:delete|unlink)|Dir\.(?:rmdir|delete|unlink)|system)\s*\(?\s*" + _ARG + r"(?=\s*(?:[,)]|$))", re.M)
PERL_CALL = re.compile(r"\b(?P<call>unlink|rmdir|remove_tree|rmtree|system)\b\s*\(?\s*" + _ARG + r"(?=\s*(?:[,);}]|$))", re.M)
# Every call of a delete or a run, read or not: one the patterns above cannot read makes the file unclear.
ANY_CALL = {
    "node": re.compile(r"\b(?:Deno\.removeSync|Deno\.remove|rmSync|unlinkSync|rmdirSync|rm|unlink|rmdir|execSync|exec|"
                       r"spawnSync|spawn|execFileSync|execFile|fork|Deno\.Command|Deno\.run|Bun\.spawnSync|"
                       r"Bun\.spawn)\s*\(|\bBun\.\$|(?<![\w.])\$`"),
    "ruby": re.compile(r"\b(?:FileUtils\.(?:rm_rf|rm_r|rm_f|rm|remove_dir|remove_entry_secure|remove_entry|rmdir|remove)|"
                       r"File\.(?:delete|unlink)|Dir\.(?:rmdir|delete|unlink)|system|exec|spawn|IO\.popen|Open3)\b|"
                       r"%x|`"),
    "perl": re.compile(r"\b(?:unlink|rmdir|remove_tree|rmtree|system|exec|qx)\b|`"),
}
ASSIGN = {
    "node": re.compile(r"\b(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*=\s*" + _ARG + r"\s*[;\n]"),
    "ruby": re.compile(r"(?m)^\s*(?P<name>[a-z_]\w*)\s*=\s*" + _ARG + r"\s*$"),
    "perl": re.compile(r"\bmy\s+(?P<name>\$\w+)\s*=\s*" + _ARG + r"\s*;"),
}
WORDS = {
    "node": {"rmSync": None, "rm": None, "Deno.removeSync": None, "Deno.remove": None, "unlinkSync": ["rm"],
             "unlink": ["rm"], "rmdirSync": ["rmdir"], "rmdir": ["rmdir"]},
    "ruby": {"FileUtils.rm_rf": ["rm", "-r"], "FileUtils.rm_r": ["rm", "-r"], "FileUtils.remove_dir": ["rm", "-r"],
             "FileUtils.remove_entry": ["rm", "-r"], "FileUtils.remove_entry_secure": ["rm", "-r"], "FileUtils.rm": ["rm"],
             "FileUtils.rm_f": ["rm"], "FileUtils.remove": ["rm"], "FileUtils.rmdir": ["rmdir"], "File.delete": ["rm"],
             "File.unlink": ["rm"], "Dir.rmdir": ["rmdir"], "Dir.delete": ["rmdir"], "Dir.unlink": ["rmdir"]},
    "perl": {"unlink": ["rm"], "rmdir": ["rmdir"], "remove_tree": ["rm", "-r"], "rmtree": ["rm", "-r"]},
}
RUNS = {"node": {"execSync", "exec", "spawnSync", "spawn"}, "ruby": {"system"}, "perl": {"system"}}


_NODE_LIT = r"""(?:'[^'\\\n]*'|"[^"\\\n]*")"""
NODE_PATH_CALL = re.compile(r"""(?:\bpath|require\(\s*['"](?:node:)?path['"]\s*\))\.(?P<how>join|resolve)\(\s*(?P<parts>"""
                            + _NODE_LIT + r"(?:\s*,\s*" + _NODE_LIT + r")*)\s*,?\s*\)")
NODE_TEMPLATE = re.compile(r"`((?:[^`\\$]|\$\{\s*" + _NODE_LIT + r"\s*\})*)`")
# Calls that write a file (fs, fs/promises, fs-extra). Short names only count as a method (fs.rename).
NODE_WRITE = re.compile(r"(?:(?<=\.)(?P<method>writeFile|appendFile|rename|copyFile|cp|truncate|outputFile|move|copy|"
                        r"writeJson|outputJson|emptyDir|createWriteStream)|\b(?P<sync>writeFileSync|appendFileSync|"
                        r"renameSync|copyFileSync|cpSync|truncateSync|outputFileSync|moveSync|copySync|writeJsonSync|"
                        r"outputJsonSync|emptyDirSync|createWriteStream))\s*\(")
NODE_IMPORT = re.compile(r"""(?:\brequire\s*\(\s*|\bimport\s*\(\s*|\bimport\s+(?:[\w${},*\s]+\s+from\s+)?|"""
                         r"""\bexport\s+[\w${},*\s]+\s+from\s+)['"](?P<path>\.{1,2}/[^'"\n]+)['"]""")


def node_literals(code, script=None):
    """The code with __dirname, path.join('a', 'b') and `${'a'}/b` turned into the text they make, so the
    readers below see a plain string where the code builds one from parts that are known."""
    here = os.path.dirname(script) if script else "."
    code = re.sub(r"\b__dirname\b", lambda m: repr(here), code)
    code = re.sub(r"\b__filename\b", lambda m: repr(script or "."), code)
    code = re.sub(r"\bimport\.meta\.dirname\b", lambda m: repr(here), code)
    for _ in range(5):
        changed = NODE_PATH_CALL.sub(lambda m: repr(os.path.normpath(os.path.join(
            *[p[1:-1] for p in re.findall(_NODE_LIT, m.group("parts"))]))), code)
        changed = NODE_TEMPLATE.sub(lambda m: repr(re.sub(r"\$\{\s*(" + _NODE_LIT + r")\s*\}",
                                                          lambda x: x.group(1)[1:-1], m.group(1))), changed)
        if changed == code:
            break
        code = changed
    return code


def call_arguments(code, at):
    """The top-level arguments of the call whose ( is at `at`, as texts; None when it does not close."""
    depth, parts, start, quote = 0, [], at + 1, None
    for i in range(at, min(len(code), at + 2000)):
        ch = code[i]
        if quote:
            if ch == "\\":
                continue
            if ch == quote and code[i - 1] != "\\":
                quote = None
            continue
        if ch in "'\"`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                parts.append(code[start:i].strip())
                return [p for p in parts if p]
        elif ch == "," and depth == 1:
            parts.append(code[start:i].strip())
            start = i + 1
    return None


def text_script_commands(language, code, args=(), script=None):
    effects = text_effects(language, code, args, script)
    return effects.lines, effects.unclear


def text_effects(language, code, args=(), script=None):
    if language == "node":
        code = node_literals(code, script)
    names = {}
    for match in ASSIGN[language].finditer(code):
        names.setdefault(match.group("name"), set()).add(match.group("arg"))

    def resolve(arg, seen=()):
        if arg[0] in "'\"`":
            return {arg[1:-1]}
        argv = (re.fullmatch(r"process\.argv\[(\d)\]", arg) if language == "node" else
                re.fullmatch(r"ARGV\[(\d)\]", arg) if language == "ruby" else re.fullmatch(r"\$ARGV\[(\d)\]", arg))
        if argv:
            at = int(argv.group(1)) - (2 if language == "node" else 0)
            return {args[at]} if 0 <= at < len(args) else None
        if language == "perl" and arg == "shift":
            return {args[0]} if args else None
        if arg in names and arg not in seen:
            out = set()
            for given in names[arg]:
                one = resolve(given, seen + (arg,))
                if one is None:
                    return None
                out |= one
            return out
        return None

    if language == "perl":
        for match in re.finditer(r"\bmy\s+(\$\w+)\s*=\s*shift\b", code):
            names.setdefault(match.group(1), set()).add("shift")
    loaded = language != "node" or re.search(r"""['"](?:node:)?(?:fs|fs/promises|child_process)['"]|\b(?:Deno|Bun)\.""", code)
    # Without the file or process module, rm() or exec() in JavaScript are the script's own functions
    # (Deno and Bun give their own file and process calls to every script).
    found = list((NODE_CALL if language == "node" else RUBY_CALL if language == "ruby" else PERL_CALL).finditer(code)) if loaded else []
    lines, unclear = [], None
    # Lines that load a module name its calls (use File::Path qw(remove_tree)) without making them.
    calls = re.sub(r"(?m)^\s*(?:use|require|import)\b.*$", "", code)
    if loaded and len(found) < len(ANY_CALL[language].findall(calls)):
        unclear = "a delete or a command on a path worked out when the file runs"
    for match in found:
        call = match.group("call")
        paths = resolve(match.group("arg"))
        if call in RUNS[language]:
            if paths is None:
                unclear = unclear or f"{call} runs a command worked out when the file runs"
            else:
                lines += sorted(paths)
            continue
        if paths is None:
            unclear = unclear or f"{call} on a path worked out when the file runs"
            continue
        words = WORDS[language][call]
        if words is None:  # fs.rm / fs.rmSync: a folder only with recursive: true
            words = ["rm", "-r"] if re.search(r"recursive\s*:\s*true", match.group("rest")) else ["rm"]
        lines += [shlex.join(words + ["--", p]) for p in paths]
    write_unclear, imports, writes = None, [], []
    if language == "node":
        imports = [m.group("path") for m in NODE_IMPORT.finditer(code)]
        if loaded or re.search(r"""['"](?:node:)?fs/promises['"]|['"]fs-extra['"]""", code):
            for match in NODE_WRITE.finditer(code):
                call = match.group("method") or match.group("sync")
                given = call_arguments(code, match.end() - 1)
                found = [resolve(a) if a and a[0] in "'\"`" or re.fullmatch(r"[\w$.\[\]]+", a or "") else None
                         for a in (given or [])[:2]]
                base = call.removesuffix("Sync")
                first = found[0] if found else None
                if base in ("rename", "move", "copyFile", "cp", "copy"):
                    second = found[1] if len(found) > 1 else None
                    if first is not None and second is not None:
                        how = ["mv"] if base in ("rename", "move") else (
                            ["cp", "-r"] if base in ("cp", "copy") and re.search(r"recursive\s*:\s*true", " ".join(given[2:])) else ["cp"])
                        writes += [shlex.join(how + ["--", a, b]) for a in sorted(first) for b in sorted(second)]
                        continue
                    if base in ("rename", "move"):
                        writes += [shlex.join(["rm", "--", a]) for a in sorted(first or [])]
                    else:
                        writes += [shlex.join(["cat", "--", a]) for a in sorted(first or [])]
                    writes += [write_over(b) for b in sorted(second or [])]
                    write_unclear = write_unclear or f"{call} works on a path worked out when the file runs"
                    continue
                if first is None:
                    write_unclear = write_unclear or f"{call} writes to a path worked out when the file runs"
                    continue
                if base == "emptyDir":
                    writes += [shlex.join(["rm", "-r", "--", p]) for p in sorted(first)]
                elif base == "appendFile" or (base == "createWriteStream" and re.search(
                        r"flags\s*:\s*['\"]a", " ".join(given[1:]))):
                    writes += [f": >> {shlex.quote(p)}" for p in sorted(first)]
                elif base == "truncate":
                    writes += [f": > {shlex.quote(p)}" for p in sorted(first)]  # emptied (or cut short)
                else:
                    writes += [write_over(p) for p in sorted(first)]
    return Effects(widest(lines), unclear, write_unclear, imports, writes)


def widest(lines):
    """One line per deleted path, the widest way (rm -r over rm over rmdir); other lines kept in order."""
    best, other = {}, []
    for line in lines:
        words = shlex.split(line)
        if words and words[0] in ("rm", "rmdir") and words[-2:-1] == ["--"]:
            score = 2 if "-r" in words else (1 if words[0] == "rm" else 0)
            path = words[-1]
            if path not in best or score > best[path][0]:
                best[path] = (score, line)
        elif line not in other:
            other.append(line)
    return [line for _, line in best.values()] + other


# --- AppleScript (osascript) ------------------------------------------------------------------------

_DQ = r'"((?:[^"\\]|\\.)*)"'
# `do shell script "..."` with nothing joined to the text after it (& would add to the command).
OSA_SHELL = re.compile(r"do\s+shell\s+script\s+" + _DQ + r"(?=[ \t]*(?:$|\)|with\b|without\b|as\b|--|#))", re.M | re.I)
OSA_SHELL_JS = re.compile(r"""doShellScript\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*[,)]""")
OSA_ANY = re.compile(r"do\s+shell\s+script|doShellScript", re.I)
# What AppleScript can do to files without a shell: Finder and System Events delete, move and empty the trash.
OSA_FILES = re.compile(r"\b(?:delete|trash|erase|remove|move|duplicate|keystroke|key\s+code|run\s+script)\b", re.I)


def unescape(text):
    return re.sub(r"\\(.)", r"\1", text)


def applescript_commands(code, args=()):
    lines = [unescape(m.group(1)) for m in OSA_SHELL.finditer(code)]
    lines += [unescape(m.group(1) if m.group(1) is not None else m.group(2)) for m in OSA_SHELL_JS.finditer(code)]
    unclear = None
    if len(lines) < len(OSA_ANY.findall(code)):
        unclear = "it runs a shell command put together when it runs"
    elif OSA_FILES.search(code):
        unclear = "it asks an application to delete or move files"
    return lines, unclear


# --- awk ----------------------------------------------------------------------------------------------

AWK_NAMES = {"awk", "gawk", "mawk", "nawk"}
AWK_SYSTEM = re.compile(r"\bsystem\s*\(\s*" + _DQ + r"\s*\)")
AWK_GETLINE = re.compile(_DQ + r"\s*\|\s*getline")
AWK_WRITE = re.compile(r"\bprintf?\b[^;}\n]*?(?<![>=<!])(>>?)\s*" + _DQ)
AWK_ANY_WRITE = re.compile(r"\bprintf?\b[^;}\n]*?(?<![>=<!])>")
# A string or a regular expression in awk: what is in one is not a call or a pipe.
AWK_TEXT = re.compile(r'"(?:[^"\\\n]|\\.)*"|(?:(?<=^)|(?<=[\s(,~!{;&|]))/(?:[^/\\\n]|\\.)+/')


def awk_commands(code, args=()):
    """The commands an awk program runs (system("..."), "..." | getline) and the files it writes (print > "x")."""
    lines = [unescape(m.group(1)) for m in AWK_SYSTEM.finditer(code)]
    lines += [unescape(m.group(1)) for m in AWK_GETLINE.finditer(code)]
    writes = list(AWK_WRITE.finditer(code))
    lines += [shlex.join(["touch", "--", unescape(m.group(2))]) for m in writes]  # print > "f" writes f
    bare = AWK_TEXT.sub('""', code)
    unclear = None
    if len(re.findall(r"\bsystem\s*\(", bare)) > len(AWK_SYSTEM.findall(code)):
        unclear = "system() runs a command put together when it runs"
    elif len(re.findall(r"(?<!\|)\|&?(?!\|)", bare)) > len(AWK_GETLINE.findall(code)):
        unclear = "it sends output to, or reads it from, a command put together when it runs"
    elif len(AWK_ANY_WRITE.findall(bare)) > len(writes):
        unclear = "it writes to a file whose name is worked out when it runs"
    return lines, unclear


def awk_program(tokens):
    """(program text or None, the file it is read from or None, the words after it) for an awk command."""
    rest, files = list(tokens[1:]), []
    while rest and rest[0].startswith("-") and rest[0] != "-":
        option = rest.pop(0)
        if option == "--":
            break
        name, eq, inline = option.partition("=")
        if name in ("-f", "--file", "-E", "--exec"):
            files.append(inline if eq else (rest.pop(0) if rest else ""))
        elif option.startswith("-f") and len(option) > 2:
            files.append(option[2:])
        elif name in ("-F", "-v", "--field-separator", "--assign", "-i", "--include", "-l", "--load", "-W") and not eq:
            if len(option) == 2 or option.startswith("--"):
                rest.pop(0) if rest else None
    if files:
        return None, files[0], rest
    return (rest[0], None, rest[1:]) if rest else (None, None, [])


def commands_for(language, code, args=(), script=None):
    """(shell lines, unclear) for a script in a language Rulegate reads."""
    effects = code_effects(language, code, args, script)
    return effects.lines, effects.unclear


def code_effects(language, code, args=(), script=None, cwd=None):
    """What code in a language Rulegate reads does (Effects). `script` is the file it is in, if any, and `cwd`
    the folder it runs in."""
    if language == "python":
        return python_effects(code, args, script, cwd)
    if language in ("node", "ruby", "perl"):
        return text_effects(language, code, args, script)
    if language == "applescript":
        return Effects(*applescript_commands(code, args))
    if language == "awk":
        return Effects(*awk_commands(code, args))
    return Effects([], f"Rulegate cannot read {language}")


# --- task runners -------------------------------------------------------------------------------
#
# `make clean`, `npm run clean` and `just clean` run commands written in another file. The readers
# here turn the target into the shell text it runs, for the classifier to read as any command.
# A value only known when the runner runs (an environment variable, a $(shell ...)) becomes
# RUNNER_VALUE, a shell variable that is never set, so a delete of it, or a program named by it, is
# asked about like any other word known only at run time.

RUNNER_VALUE = "${RULEGATE_RUNNER_VALUE}"
TARGET_LIMIT = 200  # targets one run may make before it is too much to read


@dataclass
class Plan:
    """What a task runner runs: commands it runs as it reads its file (`parse`), then the shell text of
    the targets in order (`script`), and why part of it cannot be read (`unclear`)."""
    script: str = ""
    parse: list = None
    unclear: str = ""

    def __post_init__(self):
        self.parse = [] if self.parse is None else self.parse


def chain(lines):
    """Recipe lines as one shell text: each in its own shell, the next only when it worked.

    `lines` holds (text, goes on after a failure). Each line is put in a subshell, so a `cd` in one
    does not move the next, as each recipe line is a shell of its own.
    """
    out = ""
    for at, (text, ignore) in enumerate(lines):
        if at:
            out += " ; " if lines[at - 1][1] else " && "
        out += "(\n" + text + "\n)"
    return out


# Values make has before it reads the file; any other variable a Makefile does not set comes from the
# environment and is not known.
MAKE_DEFAULTS = {"RM": "rm -f", "CC": "cc", "CXX": "c++", "CPP": "$(CC) -E", "AR": "ar", "AS": "as", "LEX": "lex",
                 "YACC": "yacc", "ARFLAGS": "rv", "SHELL": "/bin/sh", "MAKEFLAGS": "", "MAKELEVEL": "0", "CFLAGS": "",
                 "CXXFLAGS": "", "CPPFLAGS": "", "LDFLAGS": "", "LDLIBS": "", "TARGET_ARCH": "", "OUTPUT_OPTION": "-o $@"}
MAKE_TEXT_FUNCTIONS = {"subst", "patsubst", "strip", "addprefix", "addsuffix", "notdir", "dir", "basename", "suffix",
                       "firstword", "lastword", "sort", "words", "filter", "filter-out", "wildcard", "shell", "call",
                       "info", "warning", "error", "if", "or", "and", "foreach", "eval", "value", "origin", "flavor",
                       "file", "abspath", "realpath", "join", "word", "wordlist", "findstring", "let", "intcmp", "guile"}
MAKE_ASSIGN = re.compile(r"^(?P<name>[^\s:#=$()]+|\$[({][^)}]*[)}])\s*(?P<op>:::=|::=|:=|\?=|\+=|!=|=)(?P<value>.*)$", re.S)


def _close(text, at):
    """The index of the bracket closing the one opened at text[at] ('(' or '{'), or -1."""
    pair = {"(": ")", "{": "}"}[text[at]]
    depth = 0
    for i in range(at, len(text)):
        if text[i] == text[at]:
            depth += 1
        elif text[i] == pair:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _split_args(text):
    """The comma-separated arguments of a make function, commas inside brackets kept."""
    args, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(text[start:i])
            start = i + 1
    args.append(text[start:])
    return args


def _pattern_match(pattern, word):
    """The stem when `word` matches a make pattern with one %, else None."""
    if "%" not in pattern:
        return "" if pattern == word else None
    head, _, tail = pattern.partition("%")
    if word.startswith(head) and word.endswith(tail) and len(word) >= len(head) + len(tail):
        return word[len(head):len(word) - len(tail)]
    return None


class Makefile:
    """A Makefile read far enough to know the commands a target runs.

    Variables (=, :=, ?=, +=, and those set on the command line), the automatic variables, includes,
    explicit, double-colon, static pattern and pattern rules, prerequisites, $(MAKE) and the common text
    functions are followed. What depends on the environment is not known: a variable set differently
    in the branches of a conditional, one the file does not set, a $(shell ...) or an $(eval ...).
    """

    def __init__(self, read, exists, overrides=(), cwd="."):
        self.read, self.exists, self.cwd = read, exists, cwd
        self.vars = {}       # name -> (value, recursive)
        self.unsure = set()  # names set inside a conditional or for one target only
        self.overrides = dict(overrides)
        self.rules = {}      # target -> {"prereqs": [...], "recipes": [[line, ...], ...], "double": bool}
        self.patterns = []   # (target pattern, prerequisite patterns, recipe lines)
        self.order = []      # targets in the order the file names them
        self.parse = []      # commands run while the file is read
        self.unclear = ""
        self.oneshell = False
        self.depth = 0

    # --- values ---

    def value(self, name, auto, depth):
        if name in auto:
            return auto[name]
        if len(name) == 2 and name[0] in "@<^+*?|" and name[1] in "DF" and name[0] in auto:
            words = auto[name[0]].split()
            part = (lambda w: os.path.dirname(w) or ".") if name[1] == "D" else os.path.basename
            return " ".join(part(w) for w in words)
        if name in self.overrides:
            return self.expand(self.overrides[name], auto, depth + 1)
        if name in self.unsure:
            return RUNNER_VALUE
        if name in self.vars:
            text, recursive = self.vars[name]
            return self.expand(text, auto, depth + 1) if recursive else text
        if name == "CURDIR":
            return self.cwd
        if name == "MAKE":
            return " ".join(["make"] + [shlex.quote(f"{k}={v}") for k, v in self.overrides.items()])
        if name in MAKE_DEFAULTS:
            return self.expand(MAKE_DEFAULTS[name], auto, depth + 1)
        return RUNNER_VALUE

    def expand(self, text, auto=None, depth=0):
        auto = auto or {}
        if depth > 30:
            self.unclear = self.unclear or "a variable refers to itself too deeply"
            return RUNNER_VALUE
        out, at = [], 0
        while at < len(text):
            ch = text[at]
            if ch != "$" or at + 1 >= len(text):
                out.append(ch)
                at += 1
                continue
            nxt = text[at + 1]
            if nxt == "$":
                out.append("$")
                at += 2
                continue
            if nxt not in "({":
                out.append(self.value(nxt, auto, depth))
                at += 2
                continue
            end = _close(text, at + 1)
            if end < 0:
                out.append(text[at:])
                break
            out.append(self.reference(text[at + 2:end], auto, depth))
            at = end + 1
        return "".join(out)

    def reference(self, inner, auto, depth):
        head = re.match(r"([a-z-]+)[ \t]", inner)
        if head and head.group(1) in MAKE_TEXT_FUNCTIONS:
            return self.function(head.group(1), inner[head.end():], auto, depth)
        name = self.expand(inner, auto, depth + 1)
        if ":" in name and "=" in name.split(":", 1)[1]:
            # $(VAR:.c=.o): each word's ending replaced
            var, _, rule = name.partition(":")
            old, _, new = rule.partition("=")
            words = self.value(var, auto, depth).split()
            old, new = (old, new) if "%" in old else ("%" + old, "%" + new)
            return " ".join(new.replace("%", s) if (s := _pattern_match(old, w)) is not None else w for w in words)
        return self.value(name, auto, depth)

    def function(self, name, rest, auto, depth):
        if name == "shell":
            self.parse.append(self.expand(rest, auto, depth + 1))
            return RUNNER_VALUE
        if name in ("info", "warning", "error"):
            return ""
        if name == "eval":
            self.unclear = self.unclear or "an $(eval ...) adds rules or variables while make runs"
            return ""
        if name == "call":
            args = [self.expand(a, auto, depth + 1) for a in _split_args(rest)]
            bound = {**auto, **{str(i): a for i, a in enumerate(args)}}
            text, recursive = self.vars.get(args[0].strip(), ("", True))
            return self.expand(text, bound, depth + 1) if args[0].strip() not in self.unsure else RUNNER_VALUE
        args = [self.expand(a, auto, depth + 1) for a in _split_args(rest)]
        if any(RUNNER_VALUE in a for a in args):
            return RUNNER_VALUE
        words = lambda text: text.split()  # noqa: E731
        if name == "wildcard":
            found = []
            for pattern in words(args[0]):
                import glob as globlib
                matches = sorted(globlib.glob(os.path.join(self.cwd, pattern)))
                found += [os.path.relpath(m, self.cwd) if not os.path.isabs(pattern) else m for m in matches]
            return " ".join(found)
        if name == "subst" and len(args) == 3:
            return args[2].replace(args[0], args[1])
        if name == "patsubst" and len(args) == 3:
            return " ".join(args[1].replace("%", s, 1) if (s := _pattern_match(args[0], w)) is not None else w
                            for w in words(args[2]))
        if name == "strip":
            return " ".join(words(args[0]))
        if name in ("addprefix", "addsuffix") and len(args) == 2:
            return " ".join((args[0] + w) if name == "addprefix" else (w + args[0]) for w in words(args[1]))
        if name == "notdir":
            return " ".join(os.path.basename(w) for w in words(args[0]))
        if name == "dir":
            return " ".join((os.path.dirname(w) or ".") + "/" for w in words(args[0]))
        if name == "basename":
            return " ".join(os.path.splitext(w)[0] for w in words(args[0]))
        if name == "firstword":
            return (words(args[0]) or [""])[0]
        if name == "lastword":
            return (words(args[0]) or [""])[-1]
        if name == "sort":
            return " ".join(sorted(set(words(args[0]))))
        if name in ("filter", "filter-out") and len(args) == 2:
            pats = words(args[0])
            keep = name == "filter"
            return " ".join(w for w in words(args[1]) if any(_pattern_match(p, w) is not None for p in pats) == keep)
        return RUNNER_VALUE

    # --- reading the file ---

    def load(self, text, name="Makefile"):
        self.depth += 1
        if self.depth > 10:
            self.unclear = self.unclear or "the Makefiles include each other too deeply"
            return
        lines = text.replace("\r\n", "\n").split("\n")
        prefix = "\t"
        at, rule, conditions, define = 0, None, 0, None
        while at < len(lines):
            line = lines[at]
            at += 1
            if define is not None:
                if re.match(r"^\s*endef\b", line):
                    self.assign(define[0], "\n".join(define[2]), define[1], conditions)
                    define = None
                else:
                    define[2].append(line)
                continue
            if line.startswith(prefix) and rule is not None:
                recipe = line[len(prefix):]
                while recipe.endswith("\\") and at < len(lines):
                    nxt = lines[at]
                    at += 1
                    recipe = recipe[:-1] + " " + (nxt[1:] if nxt.startswith(prefix) else nxt)
                for found in rule:
                    found.append(recipe)
                continue
            while line.endswith("\\") and at < len(lines):
                line = line[:-1] + " " + lines[at].lstrip()
                at += 1
            code = re.sub(r"(?<!\\)#.*", "", line).rstrip()
            stripped = code.strip()
            if not stripped:
                continue
            word = stripped.split()[0]
            if word in ("ifeq", "ifneq", "ifdef", "ifndef"):
                conditions += 1
                rule = None
                continue
            if word == "else":
                rule = None
                continue
            if word == "endif":
                conditions = max(0, conditions - 1)
                rule = None
                continue
            if word in ("define",) or (word in ("override", "export") and stripped.split()[1:2] == ["define"]):
                parts = stripped.split()
                parts = parts[parts.index("define") + 1:]
                if parts:
                    op = parts[1] if len(parts) > 1 else "="
                    define = (self.expand(parts[0]), op, [])
                rule = None
                continue
            if word in ("include", "-include", "sinclude"):
                for path in self.expand(stripped[len(word):]).split():
                    included = self.read(path)
                    if included is None:
                        if word == "include":
                            self.unclear = self.unclear or f"it includes {path}, which Rulegate cannot read"
                        continue
                    self.load(included, path)
                rule = None
                continue
            if word in ("vpath", "unexport", "undefine") or (word in ("export", "override", "private") and
                                                              len(stripped.split()) == 1):
                continue
            body = re.sub(r"^(?:(?:override|export|private)\s+)+", "", stripped)
            assign = MAKE_ASSIGN.match(body)
            if assign:
                self.assign(self.expand(assign.group("name")), assign.group("value").strip(), assign.group("op"),
                            conditions, overriding=stripped.startswith("override"))
                rule = None
                continue
            if word in (".RECIPEPREFIX",) or ".RECIPEPREFIX" in stripped.split("=")[0]:
                self.unclear = self.unclear or "it changes the recipe prefix"
                continue
            rule = self.rule(code, conditions)
            if rule is None and ":" not in code:
                if RUNNER_VALUE in self.expand(code) or "$(" in code:
                    self.unclear = self.unclear or f"a line Rulegate cannot read ({stripped[:60]})"
        self.depth -= 1

    def assign(self, name, value, op, conditions, overriding=False):
        if name in self.overrides and not overriding:
            return
        if conditions or name in self.unsure:
            # Set in a branch: which value it has depends on what the branch tests.
            if name in self.vars or conditions:
                self.unsure.add(name)
        if op == "!=":
            self.parse.append(self.expand(value))
            self.vars[name] = (RUNNER_VALUE, False)
        elif op in (":=", "::=", ":::="):
            self.vars[name] = (self.expand(value), False)
        elif op == "?=":
            if name not in self.vars:
                self.vars[name] = (value, True)
        elif op == "+=":
            old, recursive = self.vars.get(name, ("", True))
            self.vars[name] = ((old + " " + (value if recursive else self.expand(value))).strip(), recursive)
        else:
            self.vars[name] = (value, True)
        if name == "SHELL":
            shell = os.path.basename(self.expand(self.vars[name][0]).split()[0]) if self.expand(self.vars[name][0]).split() else ""
            if program_name(shell) not in SHELL_NAMES:
                self.unclear = self.unclear or f"its recipes run in {shell or 'an unknown program'}, not a shell Rulegate reads"

    def rule(self, line, conditions):
        """Read `targets: prerequisites [; recipe]`. Returns the recipe lists that the lines after it go
        into, or None for a line that is no rule."""
        depth, colon = 0, -1
        for i, ch in enumerate(line):
            if ch in "({":
                depth += 1
            elif ch in ")}":
                depth -= 1
            elif ch == ":" and depth == 0:
                colon = i
                break
        if colon < 0:
            return None
        double = line[colon + 1:colon + 2] == ":"
        rest = line[colon + (2 if double else 1):]
        targets = self.expand(line[:colon]).split()
        if not targets:
            return None
        recipe = None
        if ";" in rest:
            rest, recipe = rest.split(";", 1)
        assign = MAKE_ASSIGN.match(re.sub(r"^(?:(?:override|export|private)\s+)+", "", rest.strip()))
        if assign:
            # A target-specific variable: it holds another value for these targets only.
            self.unsure.add(self.expand(assign.group("name")))
            return None
        static = None
        if ":" in rest:
            static, rest = rest.split(":", 1)
        prereqs = [w for w in self.expand(rest).split() if w != "|"]
        if ".ONESHELL" in targets:
            self.oneshell = True
        lists = []
        for target in targets:
            own = prereqs
            if static is not None:
                stem = _pattern_match(static.strip(), target)
                own = [p.replace("%", stem or "") for p in prereqs]
            elif "%" in target:
                self.patterns.append((target, own, []))
                lists.append(self.patterns[-1][2])
                continue
            entry = self.rules.setdefault(target, {"prereqs": [], "recipes": [[]]})
            entry["prereqs"] += [p for p in own if p not in entry["prereqs"]]
            if double and entry["recipes"][-1]:
                entry["recipes"].append([])  # each double-colon rule has its own recipe
            if target not in self.order:
                self.order.append(target)
            lists.append(entry["recipes"][-1])
        if recipe is not None:
            for found in lists:
                found.append(recipe.strip())
        return lists

    # --- what a target runs ---

    def default_goal(self):
        if "DEFAULT_GOAL" in self.vars or ".DEFAULT_GOAL" in self.vars:
            name = ".DEFAULT_GOAL" if ".DEFAULT_GOAL" in self.vars else "DEFAULT_GOAL"
            return self.expand(self.vars[name][0]).split()
        for target in self.order:
            if not target.startswith(".") or "/" in target:
                return [target]
        return []

    def lines_for(self, goals, dry_run=False):
        """(recipe lines in the order make runs them, each as (text, goes on after a failure)), from the goals."""
        lines, made = [], set()

        def make(target, depth):
            if target in made:
                return
            made.add(target)
            if depth > 30 or len(made) > TARGET_LIMIT:
                self.unclear = self.unclear or "the targets depend on each other too deeply to read"
                return
            entry = self.rules.get(target)
            prereqs, recipes, stem = (entry["prereqs"], entry["recipes"], "") if entry else ([], [], "")
            if not any(recipes):
                for pattern, deps, recipe in self.patterns:
                    found = _pattern_match(pattern, target)
                    if found is None or not recipe:
                        continue
                    own = [d.replace("%", found) for d in deps]
                    if all(self.exists(d) or d in self.rules for d in own):
                        prereqs, recipes, stem = prereqs + own, [recipe], found
                        break
                else:
                    if not entry and ".DEFAULT" in self.rules and not self.exists(target):
                        recipes = self.rules[".DEFAULT"]["recipes"]
            for prereq in prereqs:
                make(prereq, depth + 1)
            unique = list(dict.fromkeys(prereqs))
            auto = {"@": target, "<": prereqs[0] if prereqs else "", "^": " ".join(unique), "+": " ".join(prereqs),
                    "?": " ".join(unique), "*": stem or os.path.splitext(target)[0], "|": ""}
            for recipe in recipes:
                own = []
                for raw in recipe:
                    text, ignore, always = raw.lstrip(), False, False
                    while text[:1] in ("@", "-", "+") or text[:1].isspace():
                        ignore |= text[0] == "-"
                        always |= text[0] == "+"
                        text = text[1:]
                    if dry_run and not (always or "$(MAKE)" in text or "${MAKE}" in text):
                        continue
                    own.append((self.expand(text, auto), ignore))
                if self.oneshell and own:
                    own = [("\n".join(t for t, _ in own), any(i for _, i in own))]
                lines.extend(own)

        for goal in goals:
            make(goal, 0)
        return lines


def make_plan(text, goals, read, exists, overrides=(), cwd=".", dry_run=False, keep_going=False):
    """The Plan for `make GOALS` with the Makefile `text`. `read(path)` gives an included file's text or
    None; `exists(path)` says whether a file is there."""
    makefile = Makefile(read, exists, overrides, cwd)
    makefile.load(text)
    goals = list(goals) or makefile.default_goal()
    lines = makefile.lines_for(goals, dry_run)
    if keep_going:
        lines = [(t, True) for t, _ in lines]
    return Plan(chain(lines), makefile.parse, makefile.unclear)


# --- package.json scripts ---------------------------------------------------------------------

def package_plan(text, name, args=(), around=True):
    """The Plan for `npm run NAME ARGS`: its pre script, the script with the arguments, its post script.
    None when the file holds no script by that name (npm then stops with an error, running nothing)."""
    try:
        data = __import__("json").loads(text)
    except ValueError:
        return None
    found = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(found, dict) or not isinstance(found.get(name), str):
        return None
    lines = []
    if around and isinstance(found.get("pre" + name), str):
        lines.append((found["pre" + name], False))
    lines.append((found[name] + "".join(" " + shlex.quote(a) for a in args), False))
    if around and isinstance(found.get("post" + name), str):
        lines.append((found["post" + name], False))
    return Plan(chain(lines))


# --- justfile ------------------------------------------------------------------------------------

JUST_RECIPE = re.compile(r"^(?P<quiet>@)?(?P<name>[A-Za-z_][\w-]*)(?P<params>(?:\s+[^\s:=]+(?:=(?:'[^']*'|\"[^\"]*\"|[^\s:]+))?)*)"
                         r"\s*:(?!=)(?P<deps>.*)$")
JUST_ASSIGN = re.compile(r"^(?:export\s+)?(?P<name>[A-Za-z_][\w-]*)\s*:=\s*(?P<value>.*)$")


def just_value(text, known):
    """The value of a just expression: a string, a variable, or several joined with +; None when unknown."""
    parts, out = [p.strip() for p in re.split(r"\s+\+\s+", text.strip())], []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in "'\"" and "{{" not in part:
            out.append(part[1:-1])
        elif re.fullmatch(r"[A-Za-z_][\w-]*", part) and known.get(part) is not None:
            out.append(known[part])
        else:
            return None
    return "".join(out)


def just_plan(text, words, overrides=(), dry_run=False):
    """The Plan for `just WORDS` with the justfile `text`: recipes and their arguments, dependencies first."""
    lines = text.replace("\r\n", "\n").split("\n")
    known, recipes, order, plan = dict(overrides), {}, [], Plan()
    at = 0
    while at < len(lines):
        line = lines[at]
        at += 1
        stripped = line.strip()
        if not stripped or line[0] in " \t" or stripped.startswith(("#", "[")):
            continue
        if stripped.startswith(("import", "mod ", "mod?")):
            plan.unclear = plan.unclear or "it imports another justfile, which Rulegate does not read"
            continue
        if stripped.startswith("set "):
            if re.match(r"set\s+(?:shell|windows-shell|script-interpreter|working-directory)\b", stripped):
                plan.unclear = plan.unclear or f"it changes how recipes run ({stripped[:60]})"
            continue
        if stripped.startswith("alias "):
            match = re.match(r"alias\s+([\w-]+)\s*:=\s*([\w-]+)", stripped)
            if match:
                recipes[match.group(1)] = ("alias", match.group(2))
            continue
        assign = JUST_ASSIGN.match(stripped)
        if assign:
            name, value = assign.group("name"), assign.group("value")
            if name in dict(overrides):
                continue
            if "`" in value:
                for command in re.findall(r"`([^`]*)`", value):
                    plan.parse.append(command)
            known[name] = just_value(value, known)
            continue
        recipe = JUST_RECIPE.match(stripped)
        if not recipe:
            continue
        body = []
        while at < len(lines) and (not lines[at].strip() or lines[at][:1] in " \t"):
            body.append(lines[at].strip())
            at += 1
        while body and not body[-1]:
            body.pop()
        params = recipe.group("params").split()
        recipes[recipe.group("name")] = ("recipe", params, recipe.group("deps"), body)
        order.append(recipe.group("name"))

    out = []

    def run(name, args, depth):
        found = recipes.get(name)
        if found and found[0] == "alias":
            found = recipes.get(found[1])
        if not found or depth > 20:
            return False
        _, params, deps, body = found
        bound = dict(known)
        rest = list(args)
        for param in params:
            variadic = param[:1] in "+*"
            pname, _, default = param.lstrip("+*$").partition("=")
            if variadic:
                bound[pname] = " ".join(shlex.quote(a) for a in rest)
                rest = []
            elif rest:
                bound[pname] = rest.pop(0)
            else:
                bound[pname] = just_value(default, bound) if default else None
        before, _, after = deps.partition("&&")
        for dep in re.findall(r"\(([^)]*)\)|([\w-]+)", before):
            words = (dep[0] or dep[1]).split()
            if words:
                run(words[0], [just_value(w, bound) or RUNNER_VALUE for w in words[1:]], depth + 1)

        def fill(text):
            return re.sub(r"\{\{(.*?)\}\}", lambda m: (just_value(m.group(1), bound) if just_value(m.group(1), bound)
                                                         is not None else RUNNER_VALUE), text.replace("{{{{", "\0"))\
                .replace("\0", "{{")

        if body and body[0].startswith("#!"):
            language = language_of("recipe", body[0] + "\n")
            script = "\n".join(fill(b) for b in body)
            if language == "shell":
                out.append((script, False))
            else:
                plan.unclear = plan.unclear or f"recipe {name} is a {language or 'program'} script, which Rulegate does not read here"
        else:
            for raw in body:
                if not raw or raw.startswith("#"):
                    continue
                text, ignore = raw, False
                while text[:1] in ("@", "-"):
                    ignore |= text[0] == "-"
                    text = text[1:]
                if not dry_run:
                    out.append((fill(text), ignore))
        for dep in re.findall(r"\(([^)]*)\)|([\w-]+)", after):
            words = (dep[0] or dep[1]).split()
            if words:
                run(words[0], [just_value(w, bound) or RUNNER_VALUE for w in words[1:]], depth + 1)
        return True

    words = list(words) or order[:1]
    while words:
        name = words.pop(0)
        found = recipes.get(name)
        if found and found[0] == "alias":
            found = recipes.get(found[1])
        if not found:
            break  # just stops before running anything when a recipe is not there; what came before has run
        count = len(found[1])
        variadic = any(p[:1] in "+*" for p in found[1])
        args = words if variadic else words[:count]
        words = [] if variadic else words[count:]
        run(name, args, 0)
    plan.script = chain(out)
    return plan
