"""Read what a task runner would run.

`make clean`, `npm run clean` and `just clean` run commands written in another file. The readers
here turn the target into the shell text it runs, for the classifier to read as any command.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass

from .scripts import SHELL_NAMES, language_of, program_name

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


def chain(lines: list[tuple[str, bool]]) -> str:
    """Recipe lines as one shell text: each in its own shell, the next only when it worked.

    `lines` holds (text, goes on after a failure). Each line is put in a subshell, so a `cd` in one
    does not move the next, as each recipe line is a shell of its own.
    """
    out = ""
    for at, (text, _) in enumerate(lines):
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

    def __init__(self, read: Callable, exists: Callable, overrides: dict = (), cwd: str = ".") -> None:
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

    def value(self, name: str, auto: dict[str, str], depth: int) -> str:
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

    def expand(self, text: str, auto: dict[str, str] | None = None, depth: int = 0) -> str:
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

    def reference(self, inner: str, auto: dict[str, str], depth: int) -> str:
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

    def function(self, name: str, rest: str, auto: dict[str, str], depth: int) -> str:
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

    def load(self, text: str, name: str = "Makefile") -> None:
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

    def assign(self, name: str, value: str, op: str, conditions: int, overriding: bool = False) -> None:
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

    def rule(self, line: str, conditions: int) -> list[list] | None:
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

    def default_goal(self) -> list[str]:
        if "DEFAULT_GOAL" in self.vars or ".DEFAULT_GOAL" in self.vars:
            name = ".DEFAULT_GOAL" if ".DEFAULT_GOAL" in self.vars else "DEFAULT_GOAL"
            return self.expand(self.vars[name][0]).split()
        for target in self.order:
            if not target.startswith(".") or "/" in target:
                return [target]
        return []

    def lines_for(self, goals: list[str], dry_run: bool = False) -> list[tuple[str, bool]]:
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


def make_plan(text: str, goals: list[str], read: Callable, exists: Callable, overrides: dict = (), cwd: str = ".",
              dry_run: bool = False, keep_going: bool = False) -> Plan:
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

def package_plan(text: str, name: str, args: list[str] = (), around: bool = True) -> Plan | None:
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


def just_value(text: str, known: dict[str, str]) -> str | None:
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


def just_plan(text: str, words: list[str], overrides: dict = (), dry_run: bool = False) -> Plan:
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
