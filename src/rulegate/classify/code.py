"""Python, node, perl, ruby, go and vim code given to an interpreter: the files it changes, and whether it only reads."""

from __future__ import annotations

import re
import shlex

from .. import scripts

# What these Python calls do to the path they are given, as the shell command that does the same.
PYTHON_FILE_CALLS = {
    ("os", "remove"): ["rm"], ("os", "unlink"): ["rm"], ("os", "rmdir"): ["rmdir"],
    ("shutil", "rmtree"): ["rm", "-r"], ("Path", "unlink"): ["rm"], ("Path", "rmdir"): ["rmdir"],
}
SUBPROCESS_RUNS = {("subprocess", name) for name in ("run", "call", "check_call", "check_output", "Popen")}
# Calls that only look at a path: they change nothing, so code may test with them.
PYTHON_LOOKS = {("os.path", "isdir"), ("os.path", "isfile"), ("os.path", "exists"), ("os.path", "islink"),
                ("Path", "exists"), ("Path", "is_dir"), ("Path", "is_file")}


# Calls that delete files in the languages CODE_READERS knows. Code that makes one of them on a path
# Rulegate cannot read (a variable, a loop) asks instead of passing as an ordinary command.
DELETE_CALL = re.compile(r"\b(?:rmSync|unlinkSync|rmdirSync|rm|unlink|rmdir|rmtree|remove|removedirs|"
                         r"remove_tree|rm_rf|rm_r|rm_f|remove_dir|remove_entry|delete)\s*(?:\(|[$@]\w)")


# Methods of a file open() returns that change nothing beyond what opening it did.
FILE_METHODS = {"close", "read", "readline", "readlines", "write", "writelines", "flush"}


def python_file_commands(code: str, args: list[str] = ()) -> list[str] | None:
    """The shell lines that do what a short piece of Python does, or None if it does anything else.

    Only code made of imports of os, shutil, pathlib, subprocess and sys, names given a text or one of
    the words after the code (sys.argv[1]), calls that delete or look at a path given that way, open() of such
    a path (mode w empties it, as `: >` does), and commands run with os.system or subprocess is read:
    `import shutil; shutil.rmtree('dist')` is `rm -r dist`, `os.system('rm -rf dist')` is that line.
    Both sides of an if count, as either may run. Anything else (a loop, a path built at run time,
    another call) returns None, and the code stays unknown.
    """
    import ast

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return None
    names, commands, runs = {}, [], []

    def text(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and node.id in names:
            return names[node.id]
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
                and isinstance(node.value.value, ast.Name) and node.value.value.id == "sys"
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int)
                and 1 <= node.slice.value <= len(args)):
            return args[node.slice.value - 1]  # python -c CODE a b: sys.argv[1] is a
        return None

    def owner(func):
        """("os", "remove") for os.remove, ("os.path", "isdir") for os.path.isdir, ("Path", "unlink") for
        Path('x').unlink, with the path for the last."""
        if not isinstance(func, ast.Attribute):
            return None, None
        base = func.value
        if isinstance(base, ast.Name) and base.id in ("os", "shutil", "subprocess"):
            return (base.id, func.attr), None
        if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) and (base.value.id, base.attr) == ("os", "path"):
            return ("os.path", func.attr), None
        if isinstance(base, ast.Call) and not base.keywords and len(base.args) == 1:
            maker = base.func
            if (isinstance(maker, ast.Name) and maker.id == "Path") or (
                    isinstance(maker, ast.Attribute) and maker.attr == "Path" and isinstance(maker.value, ast.Name)
                    and maker.value.id == "pathlib"):
                return ("Path", func.attr), text(base.args[0])
        return None, None

    def constant(node):
        return isinstance(node, ast.Constant) and isinstance(node.value, (str, int, bool, type(None)))

    def opened(node, method=None):
        """The shell line that does to a file what open(path, mode) does: `: > f` for w when nothing is
        written (open(p, 'w').close() empties the file), new text written over it for w with a write, `: >> f`
        for a or +, and `cat f` for reading; None when the path or mode is not known."""
        if not node.args or len(node.args) > 2 or text(node.args[0]) is None:
            return None
        modes = [a for a in node.args[1:]] + [k.value for k in node.keywords if k.arg == "mode"]
        if any(k.arg not in ("mode", "encoding", "errors", "newline") or not constant(k.value) for k in node.keywords):
            return None
        if not all(isinstance(m, ast.Constant) and isinstance(m.value, str) for m in modes):
            return None
        mode, path = (modes[0].value if modes else "r"), shlex.quote(text(node.args[0]))
        if "w" in mode or "x" in mode:
            return scripts.write_over(text(node.args[0])) if method in ("write", "writelines") else f": > {path}"
        if "a" in mode or "+" in mode:
            return f": >> {path}"
        return f"cat -- {path}"

    def call(node):
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        if (isinstance(func, ast.Attribute) and func.attr in FILE_METHODS and isinstance(func.value, ast.Call)
                and isinstance(func.value.func, ast.Name) and func.value.func.id == "open"):
            # open(p, "w").close(), open(p).read(): what happens to the file is what open does.
            if node.keywords or not all(constant(a) for a in node.args):
                return False
            method = func.attr
            node, func = func.value, func.value.func
        else:
            method = None
        if isinstance(func, ast.Name) and func.id == "open":
            line = opened(node, method)
            if line is None:
                return False
            runs.append(line)
            return True
        which, path = owner(node.func)
        if which is None:
            return False
        if which == ("os", "system") or which in SUBPROCESS_RUNS:
            # A command the code runs is read as that command.
            given = node.args[0] if len(node.args) == 1 else None
            flags = {k.arg: k.value for k in node.keywords}
            if given is None or any(k not in ("shell", "check", "capture_output", "text") for k in flags):
                return False
            if any(not (isinstance(v, ast.Constant) and isinstance(v.value, bool)) for v in flags.values()):
                return False
            shell = which == ("os", "system") or (flags.get("shell") is not None and flags["shell"].value)
            if shell:
                line = text(given)
            elif isinstance(given, (ast.List, ast.Tuple)) and all(text(e) is not None for e in given.elts):
                line = shlex.join(text(e) for e in given.elts)
            else:
                return False
            if line is None:
                return False
            runs.append(line)
            return True
        if which[0] != "Path":
            if len(node.args) != 1 or (node.keywords and which != ("shutil", "rmtree")):
                return False
            if any(k.arg != "ignore_errors" for k in node.keywords):
                return False
            path = text(node.args[0])
        elif node.args or node.keywords:
            if not (which == ("Path", "unlink") and not node.args and all(k.arg == "missing_ok" for k in node.keywords)):
                return False
        if path is None or path.startswith("-"):
            return False
        if which in PYTHON_LOOKS:
            return True
        if which in PYTHON_FILE_CALLS:
            commands.append(PYTHON_FILE_CALLS[which] + ["--", path])
            return True
        return False

    def expression(node):
        if isinstance(node, ast.IfExp):
            return expression(node.test) and expression(node.body) and expression(node.orelse)
        if isinstance(node, ast.BoolOp):
            return all(expression(v) for v in node.values)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return expression(node.operand)
        return call(node)

    def statements(body):
        for node in body:
            if isinstance(node, ast.Import):
                if any(a.name not in ("os", "shutil", "pathlib", "subprocess", "sys") or a.asname for a in node.names):
                    return False
            elif isinstance(node, ast.ImportFrom):
                if node.module != "pathlib" or any(a.name != "Path" or a.asname for a in node.names):
                    return False
            elif isinstance(node, ast.Assign):
                value = text(node.value)
                if value is None or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
                    return False
                if node.targets[0].id in ("os", "shutil", "pathlib", "subprocess", "sys", "Path") or node.targets[0].id in names:
                    return False  # a name given two values could hold either one
                names[node.targets[0].id] = value
            elif isinstance(node, ast.Expr):
                if not expression(node.value):
                    return False
            elif isinstance(node, ast.If):
                if not (expression(node.test) and statements(node.body) and statements(node.orelse)):
                    return False
            else:
                return False
        return True

    if not statements(tree.body) or not (commands or runs):
        return None
    # The two sides of an if are either-or, so a path is deleted once, the widest way: rm -r over rm over rmdir.
    width = {"rmdir": 0, "rm": 1}
    widest = {}
    for words in commands:
        path, how = words[-1], words[:-2]
        score = 2 if "-r" in how else width[how[0]]
        if path not in widest or score > widest[path][0]:
            widest[path] = (score, words)
    return [shlex.join(words) for _, words in widest.values()] + runs


# --- code that only reads ------------------------------------------------------------------------------
#
# A one-liner that Rulegate can show reads files and changes nothing (print(open('x').read()),
# require('./package.json').name) is read as the reads of the files it names. Anything it cannot show
# that of is code that may change the files it names.

PY_SAFE_MODULES = {"json", "os", "sys", "pathlib", "re", "math", "collections", "itertools", "functools", "platform",
                   "pprint", "textwrap", "string", "datetime", "time", "csv", "tomllib", "base64", "hashlib",
                   "statistics", "decimal", "fractions", "uuid", "shlex", "glob", "fnmatch", "operator", "typing",
                   "keyword", "unicodedata", "difflib", "struct", "binascii", "zlib", "calendar", "heapq", "bisect",
                   "copy", "html", "locale", "sysconfig", "token", "ast", "pandas", "polars"}
PY_SAFE_CALLS = {"print", "len", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "sorted", "reversed",
                 "sum", "min", "max", "abs", "round", "range", "enumerate", "zip", "map", "filter", "any", "all",
                 "repr", "type", "isinstance", "chr", "ord", "hex", "oct", "bin", "format", "divmod", "pow", "hash",
                 "iter", "next", "slice", "frozenset", "bytes", "dir", "ascii", "callable", "issubclass", "id", "Path",
                 "PurePath", "Counter", "defaultdict", "OrderedDict", "namedtuple", "deque", "Decimal", "Fraction"}
# Methods that change nothing outside the program: reading a file, looking at the disk, and text and data work.
PY_READ_METHODS = {
    "read", "readline", "readlines", "read_text", "read_bytes", "keys", "values", "items", "get", "split", "rsplit",
    "strip", "lstrip", "rstrip", "splitlines", "join", "format", "upper", "lower", "title", "capitalize", "casefold",
    "replace", "startswith", "endswith", "count", "index", "find", "rfind", "encode", "decode", "load", "loads",
    "dumps", "listdir", "getcwd", "exists", "isfile", "isdir", "islink", "getsize", "getmtime", "basename", "dirname",
    "abspath", "realpath", "relpath", "splitext", "normpath", "expanduser", "stat", "lstat", "iterdir", "glob",
    "rglob", "walk", "scandir", "is_file", "is_dir", "is_symlink", "resolve", "absolute", "match", "search",
    "findall", "finditer", "fullmatch", "sub", "subn", "compile", "escape", "group", "groups", "sqrt", "floor", "ceil",
    "log", "exp", "now", "today", "utcnow", "fromtimestamp", "strftime", "isoformat", "system", "python_version",
    "machine", "platform", "release", "node", "copy", "deepcopy", "append", "extend", "add", "update", "sort", "pop",
    "setdefault", "most_common", "hexdigest", "digest", "sha256", "sha1", "md5", "b64encode", "b64decode", "reader",
    "DictReader", "pformat", "pprint", "dedent", "indent", "fill", "wrap", "ljust", "rjust", "center", "zfill",
    "partition", "rpartition", "isdigit", "isalpha", "isalnum", "isspace", "fnmatch", "joinpath", "with_suffix",
    "with_name", "relative_to", "parts", "open", "cwd", "home", "parse", "dump", "literal_eval", "get_paths",
    "get_path", "unified_diff", "ndiff", "get_close_matches", "unpack", "crc32", "monthrange", "nlargest",
    "nsmallest", "insort", "bisect", "union", "intersection", "difference", "issubset", "issuperset", "flatten",
    "chain", "groupby", "product", "permutations", "combinations", "accumulate", "islice", "reduce", "itemgetter",
    "attrgetter", "mean", "median", "stdev", "date", "timedelta", "datetime", "strptime", "timestamp", "monotonic",
    "perf_counter", "ctime", "localtime", "gmtime", "fsdecode", "fsencode", "commonpath", "commonprefix",
    "samefile", "getatime", "getctime", "isabs", "ismount", "lexists", "splitdrive", "expandvars",
    # pandas and polars: loading a table from a file is a read of it; looking at the table changes nothing
    # (to_csv, write_csv and the other savers are not here: they write files).
    "read_csv", "read_parquet", "read_json", "read_excel", "read_table", "read_feather", "read_fwf", "read_ipc",
    "read_ndjson", "read_orc", "scan_csv", "scan_parquet", "scan_ndjson", "scan_ipc", "describe", "head", "tail",
    "info", "collect", "value_counts", "nunique", "unique", "isna", "isnull", "notna", "notnull", "dropna",
    "fillna", "sort_values", "sort_index", "select", "agg", "aggregate", "transpose", "corr", "cov", "quantile",
    "to_dict", "to_list", "tolist", "to_numpy", "to_dicts", "height", "width", "schema", "null_count", "drop",
    "astype", "cast", "reset_index", "set_index", "merge", "concat", "pivot", "melt", "sample", "std",
    "var", "cumsum", "diff", "explode", "duplicated", "drop_duplicates", "shift", "clip", "abs", "between", "isin", "loc", "iloc", "lazy", "with_columns", "col", "lit",
    "len", "shape", "columns", "dtypes", "memory_usage"}
PY_BANNED = {"eval", "exec", "compile", "getattr", "setattr", "delattr", "globals", "locals", "vars", "breakpoint",
             "input", "memoryview", "environ", "getenv", "putenv", "popen", "spawn", "fork", "kill", "chdir",
             "builtins", "modules", "settrace", "setprofile", "exit", "stdout", "stderr", "stdin"}


def python_reads(code: str, args: list = ()) -> list[str] | None:
    """The texts a piece of Python names (each may be a file it reads), when the code surely changes no file
    and runs no program: imports of a few modules that only work on data, open() for reading, and calls that
    only read or look (PY_READ_METHODS). None for any other code."""
    import ast

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return None
    imported = set()
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in PY_SAFE_MODULES:
                    return None
                imported.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "").split(".")[0] not in PY_SAFE_MODULES:
                return None
            for alias in node.names:
                if alias.name.startswith("_") or alias.name in PY_BANNED or alias.name == "*":
                    return None
                imported.add(alias.asname or alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Global, ast.Nonlocal,
                               ast.Delete, ast.AsyncWith, ast.AsyncFor, ast.Await, ast.Yield, ast.YieldFrom)):
            return None
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in PY_BANNED or not isinstance(node.ctx, ast.Load):
                return None
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in PY_BANNED:
                return None
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                if func.id == "open":
                    mode = node.args[1] if len(node.args) > 1 else next(
                        (k.value for k in node.keywords if k.arg == "mode"), None)
                    if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                                                 and set(mode.value) <= set("rbt")):
                        return None
                    if any(k.arg not in ("mode", "encoding", "errors", "newline") for k in node.keywords):
                        return None
                elif func.id not in PY_SAFE_CALLS and func.id not in imported:
                    return None
                elif func.id == "print" and any(k.arg == "file" for k in node.keywords):
                    return None
            elif isinstance(func, ast.Attribute):
                if func.attr not in PY_READ_METHODS and not (
                        func.attr in PY_SAFE_CALLS and isinstance(func.value, ast.Name) and func.value.id in imported):
                    return None  # pathlib.Path('src') and collections.Counter() are the calls Path() and Counter()
                if func.attr == "open":  # Path('x').open(mode)
                    mode = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "mode"), None)
                    if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                                                 and set(mode.value) <= set("rbt")):
                        return None
                if func.attr == "replace" and len(node.args) < 2:
                    return None  # Path.replace(target) moves a file; str.replace(old, new) does not
                if func.attr == "system" and not (isinstance(func.value, ast.Name) and func.value.id == "platform"):
                    return None  # os.system runs a command; platform.system() names the system
            else:
                return None
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append(node.value)
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
              and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int)
              and 1 <= node.slice.value <= len(args)):
            found.append(args[node.slice.value - 1])
    return found + list(args)


NODE_BANNED = re.compile(r"\b(?:write\w*|append\w*|unlink\w*|rm\w*|rmdir\w*|rename\w*|copy\w*|cp\w*|mkdir\w*|mkdtemp\w*|"
                         r"chmod\w*|chown\w*|lchown\w*|truncate\w*|ftruncate\w*|symlink\w*|link\w*|utimes\w*|lutimes\w*|"
                         r"open\w*|createWriteStream|exec\w*|spawn\w*|fork|eval|Function|child_process|vm|env|binding|"
                         r"dlopen|import|globalThis|global|constructor|prototype|__proto__|Reflect|Proxy|fetch|http|https|"
                         r"net|dgram|tls|worker_threads|cluster|setTimeout|setInterval|setImmediate|Deno|Bun|kill|exit|"
                         r"chdir|umask|promises|cache|module|exports|watch\w*|cpSync|emit|on|send)\b")
NODE_STRING = re.compile(r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*\"""")
NODE_SAFE_MODULES = {"fs", "node:fs", "path", "node:path", "os", "node:os", "util", "node:util"}


def node_reads(code: str, args: list = ()) -> list[str] | None:
    """The texts a piece of JavaScript names, when it surely changes no file and runs nothing: no template
    text, no call or name that writes, deletes, runs or loads code (NODE_BANNED), no setting of a property,
    and require() only of fs, path, os, util or a .json file. None for any other code."""
    if "`" in code:
        return None
    strings = [m.group(0)[1:-1] for m in NODE_STRING.finditer(code)]
    bare = NODE_STRING.sub('""', code)
    if NODE_BANNED.search(bare) or re.search(r"[\w\]\)]\s*(?:\.\s*\w+|\[[^\]]*\])\s*(?:[-+*/%&|^]|\*\*|<<|>>>?|\?\?|&&|\|\|)?=(?!=)", bare):
        return None
    if re.search(r"\+\+|--", bare):
        return None
    required = re.findall(r"""\brequire\s*\(\s*(['"])((?:(?!\1).)*)\1\s*\)""", code)
    if len(required) != len(re.findall(r"\brequire\b", bare)):
        return None
    for _, name in required:
        if name not in NODE_SAFE_MODULES and not name.endswith(".json"):
            return None
    return strings + [a for a in args]


PERL_RUBY_BANNED = re.compile(r"\b(?:system|exec|spawn|fork|qx|open|sysopen|unlink|rename|rmdir|mkdir|chmod|chown|"
                              r"truncate|link|symlink|utime|eval|do|require|use|load|syscall|kill|pipe|binmode|"
                              r"File|FileUtils|Dir|IO|Kernel|send|__send__|instance_eval|class_eval|define_method|"
                              r"ObjectSpace|Open3|Process|ENV|write|syswrite|select|socket|STDOUT|STDERR|reopen|"
                              r"remove_tree|rmtree|copy|move|glob|chdir|dbmopen|tie|unshift)\b|`|%x|\$0")


def perl_ruby_reads(code: str, args: list[str] = ()) -> list[str] | None:
    """Perl or Ruby that only reads the lines it is given and prints (perl -ne 'print if /x/'): the words after
    it, which are the files it reads. None when the code may do anything else."""
    if PERL_RUBY_BANNED.search(code):
        return None
    return list(args)


READ_ONLY_READERS = {"python": python_reads, "node": node_reads, "perl": perl_ruby_reads, "ruby": perl_ruby_reads}
# Code that writes to a file, in the languages Rulegate reads: a write call, or an open() to write.
WRITE_CALL = re.compile(r"\b(?:write\w*|Write\w*|append\w*|truncate\w*|ftruncate\w*|createWriteStream|syswrite|"
                        r"rename\w*|copyFile\w*|cpSync|move|replace|print\s*\{?\s*\$?[A-Z]\w*\}?\s)|"
                        r"\bopen\s*\(?[^;\n]*?['\"]\s*(?:\+?[<>]|>>|[wax]|r\+)[bt+]*\s*['\"]|"
                        r"\bopen\s*\(?[^;\n]*?,\s*['\"][>+]|\$_\s*=")


def in_place(tokens: list[str], language: str) -> bool:
    """True when perl or ruby is told to write what it prints back over the files it reads (-i, -pi, -i.bak)."""
    if language not in ("perl", "ruby"):
        return False
    for token in tokens[1:]:
        if token == "--" or not token.startswith("-") or token.startswith("--"):
            if token in ("-e", "-E") or not token.startswith("-"):
                break
            continue
        letters = token[1:]
        for letter in letters:
            if letter == "i":
                return True
            if letter in "eEIMmlrC0":
                break
    return False


# A path in a string of JavaScript or Perl: plain characters only, so nothing in it is worked out at run time.
_QUOTED_PATH = r"""(?:(?P<quote>['"])(?P<path>[\w./+@%,:-]+)(?P=quote)|(?P<argv>process\.argv\[(?P<at>[0-9])\]|ARGV\[(?P<ruby_at>[0-9])\]))"""
NODE_FS = re.compile(r"""(?:require\(\s*['"](?:node:)?fs['"]\s*\)|fs)\.(?P<call>rmSync|unlinkSync|rmdirSync)\(\s*""" + _QUOTED_PATH
                     + r"""\s*(?:,\s*\{(?P<options>[\s\w:,]*)\})?\s*\)""")
NODE_FS_IMPORT = re.compile(r"""(?:const|let|var)\s+fs\s*=\s*require\(\s*['"](?:node:)?fs['"]\s*\)""")
PERL_DELETE = re.compile(r"(?P<call>unlink|rmdir)\s*\(?\s*" + _QUOTED_PATH + r"\s*\)?")


def quoted_path(match: re.Match, args: list[str], first: int) -> str | None:
    """The path a _QUOTED_PATH match names: written out, or the word after the code it points to."""
    if match.group("path"):
        return match.group("path")
    at = match.group("at") if match.group("at") is not None else match.group("ruby_at")
    at = int(at) - first
    return args[at] if 0 <= at < len(args) else None


def node_file_commands(code: str, args: list[str] = ()) -> list[str] | None:
    """`node -e "require('fs').rmSync('dist', {recursive: true})"` is `rm -r dist`; None for any other code.

    Each statement must be one of these calls on a path written out in the code, or `const fs =
    require('fs')`; anything else leaves the code unknown.
    """
    lines, has_fs = [], False
    for statement in [part.strip() for part in code.split(";") if part.strip()]:
        if NODE_FS_IMPORT.fullmatch(statement):
            has_fs = True
            continue
        match = NODE_FS.fullmatch(statement)
        if not match or (statement.startswith("fs.") and not has_fs):
            return None
        call, path, options = match.group("call"), quoted_path(match, args, 1), match.group("options") or ""
        if path is None or (match.group("argv") and not match.group("at")):
            return None
        settings = {}
        for part in [p.strip() for p in options.split(",") if p.strip()]:
            key, _, value = part.partition(":")
            if key.strip() not in ("recursive", "force") or value.strip() not in ("true", "false"):
                return None
            settings[key.strip()] = value.strip() == "true"
        if call == "rmSync":
            words = ["rm", "-r"] if settings.get("recursive") else ["rm"]
        elif settings:
            return None
        else:
            words = ["rm"] if call == "unlinkSync" else ["rmdir"]
        lines.append(shlex.join(words + ["--", path]))
    return lines or None


def perl_file_commands(code: str, args: list[str] = ()) -> list[str] | None:
    """`perl -e 'unlink "a.txt"'` is `rm a.txt`; None for any other code."""
    lines = []
    for statement in [part.strip() for part in code.split(";") if part.strip()]:
        match = PERL_DELETE.fullmatch(statement)
        if not match or match.group("argv"):
            return None
        lines.append(shlex.join(["rm" if match.group("call") == "unlink" else "rmdir", "--", match.group("path")]))
    return lines or None


# What comes before the ! of an ex command that runs a shell command: nothing (!CMD), a range (%!CMD
# filters the lines through it), :r !CMD or :w !CMD; with leading colons and `silent`.
VIM_SHELL_HEAD = re.compile(r"^[\s:]*(?:sil(?:ent)?!?\s*)?(?:[%.$\d,'<>+\-]*|r(?:ead)?\s*|w(?:rite)?\s+)$")


def vim_shell_commands(command: str) -> tuple[list[str], list[str]]:
    """(shell commands, other ex commands) in one ex line split at `|`; after the ! of a shell command
    the rest of the line, bars and all, is the shell's."""
    shells, others, current = [], [], ""
    for i, ch in enumerate(command):
        if ch == "!" and VIM_SHELL_HEAD.match(current):
            rest = command[i + 1:].strip()
            if rest:
                shells.append(rest)
            return shells, others
        if ch == "|":
            if current.strip():
                others.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        others.append(current)
    return shells, others


GO_CALLS = re.compile(r"\b(?P<pkg>os|ioutil|exec|syscall|filepath|unix)\.(?P<call>[A-Z]\w*)\s*\(")
GO_LITERAL = r'"((?:[^"\\\n]|\\.)*)"|`([^`]*)`'
GO_READS = {"Getenv", "LookupEnv", "Exit", "Getwd", "Hostname", "Stat", "Lstat", "ReadFile", "ReadDir", "Open",
            "Environ", "Getpid", "Getuid", "Executable", "UserHomeDir", "TempDir", "IsNotExist", "IsExist",
            "Join", "Base", "Dir", "Ext", "Abs", "Rel", "Clean", "Split", "Match", "Glob", "ToSlash", "FromSlash",
            "MkdirTemp", "CreateTemp", "TempFile", "Setenv", "Unsetenv", "Getppid", "Readlink", "Expand", "ExpandEnv",
            "IsPermission", "Walk", "WalkDir", "EvalSymlinks", "IsAbs", "SplitList", "ReadAll", "NopCloser",
            "LookPath", "DirFS", "SameFile"}
GO_FILE_CALLS = {"RemoveAll": ["rm", "-r", "--"], "Remove": ["rm", "--"], "WriteFile": None, "Create": None,
                 "Truncate": None, "Rename": ["mv", "--"]}


def go_commands(source: str) -> tuple[list[str], str | None]:
    """(shell lines, unclear) for Go code: os.RemoveAll("x") is rm -r x, os.WriteFile("x", ...) and
    os.Create("x") write over x, os.Rename("a", "b") is mv a b. Any other call that changes files or runs a
    program, or one of those on a path that is not written out, makes the code unclear."""
    lines, unclear = [], None
    for match in GO_CALLS.finditer(source):
        pkg, call = match.group("pkg"), match.group("call")
        if call in GO_READS and pkg in ("os", "filepath", "ioutil", "exec"):
            continue
        if pkg in ("os", "ioutil") and call in GO_FILE_CALLS:
            given = scripts.call_arguments(source, match.end() - 1) or []
            texts = []
            for arg in given[:2 if call == "Rename" else 1]:
                literal = re.fullmatch(GO_LITERAL, arg)
                texts.append(None if literal is None else (literal.group(1) if literal.group(1) is not None
                                                           else literal.group(2)))
            if not texts or None in texts:
                unclear = unclear or f"{pkg}.{call} on a path worked out when it runs"
                continue
            words = GO_FILE_CALLS[call]
            lines.append(shlex.join(words + texts) if words else f": > {shlex.quote(texts[0])}")
            continue
        unclear = unclear or f"{pkg}.{call} changes files or runs a program Rulegate does not read"
    return lines, unclear


RUBY_DELETE = re.compile(r"(?:FileUtils\.)?(?P<call>rm_rf|rm_r|rm_f|rm|remove_dir|remove_entry|rmdir)\s*\(?\s*"
                         + _QUOTED_PATH + r"\s*\)?|File\.(?P<file>delete|unlink)\s*\(?\s*" + _QUOTED_PATH.replace("?P<", "?P<f_")
                         .replace("(?P=quote)", "(?P=f_quote)") + r"\s*\)?")
RUBY_WORDS = {"rm_rf": ["rm", "-r"], "rm_r": ["rm", "-r"], "remove_dir": ["rm", "-r"], "remove_entry": ["rm", "-r"],
              "rm_f": ["rm"], "rm": ["rm"], "rmdir": ["rmdir"]}


def ruby_file_commands(code: str, args: list[str] = ()) -> list[str] | None:
    """`ruby -rfileutils -e 'FileUtils.rm_rf("dist")'` is `rm -r dist`; None for any other code."""
    lines = []
    for statement in [part.strip() for part in code.split(";") if part.strip()]:
        if statement in ("require 'fileutils'", 'require "fileutils"'):
            continue
        match = RUBY_DELETE.fullmatch(statement)
        if not match:
            return None
        if match.group("file"):
            words = ["rm"]
            path = match.group("f_path")
            if path is None and match.group("f_ruby_at") is not None and int(match.group("f_ruby_at")) < len(args):
                path = args[int(match.group("f_ruby_at"))]
        else:
            words = RUBY_WORDS[match.group("call")]
            path = match.group("path")
            if path is None and match.group("ruby_at") is not None and int(match.group("ruby_at")) < len(args):
                path = args[int(match.group("ruby_at"))]
        if path is None or path.startswith("-"):
            return None
        lines.append(shlex.join(words + ["--", path]))
    return lines or None


# Readers of code given on the command line, by program: each returns the shell lines that do the same.
CODE_READERS = {"python": python_file_commands, "node": node_file_commands, "perl": perl_file_commands,
                "ruby": ruby_file_commands}
