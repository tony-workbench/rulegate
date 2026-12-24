"""Read a shell command the way a shell does: fill in what is known, then read each simple command."""

from __future__ import annotations

import os
import re
import shlex

from .. import queries, scripts
from .paths import LISTED_FILES, expand
from .programs import (
    ASSIGNMENT, COMPRESSORS, INTERPRETERS, LIVE, LIVE_QUOTED, PACKAGE_RUNNERS, PROCSUB, SHELLS, VARIABLE, git_sub,
    kubectl_words, runs_its_input, strip_wrappers, take_global_options, target_folder_last, unwrap, xargs_command,
    xargs_options, xargs_replace,
)
from .rewrites import overwritten_files, prints_nothing, reads_nothing, replaced_files, sed_runs_commands
from .syntax import (
    closing_bracket, drop_comments, echoed_words, heredoc_substitutions, printed_text, quote_folder_substitutions,
    quoted_substitutions, split_commands, substitute_known, take_redirects,
)
from .tools import (
    DATABASE_CLIENTS, DEPENDENCY_LIST, REMOTE_PLACE, SQL_CLIENTS, archive_sources, cluster_command, codegen_outputs,
    compose_config_env, database_tool_drops, export_destinations, fetches_from_internet, git_mv_as_mv, known_link,
    makes_link, only_asks_about_itself, shell_checks_only, through_link, uploaded_files,
)

# Words of the shell's own that start or end a block; the command after them is what runs.
# Words that start and end a command made of other commands: a group, a loop, an if or a case.
GROUP_OPENERS = {"{", "for", "while", "until", "if", "case", "select"}
GROUP_CLOSERS = {"}", "done", "fi", "esac"}
SHELL_KEYWORDS = {"do", "done", "then", "else", "elif", "if", "fi", "while", "until", "!", "{", "}", "esac"}

# A $ the shell expands (marked LIVE or LIVE_QUOTED, see programs.py) and the name after it.
EXPANSION = re.compile("([" + LIVE + LIVE_QUOTED + r"])(?:\$(?:\{([A-Za-z_][A-Za-z0-9_]*|[0-9])\}|([A-Za-z_][A-Za-z0-9_]*|[0-9]))"
                       r"|)")
# What a variable may hold and still be split into plain words: no quotes, operators or expansions.
SHELL_SYNTAX = re.compile(r"""[;&|<>()$`'"\\\n]""")

REPLACING_REDIRECTS = {">", ">|", "&>"}  # these empty the file first; >> adds to it

HEREDOC = re.compile(r"RULEGATEHEREDOC(\d+)")

# `git rev-parse` options that print a folder of the repository (Classifier.folder_printed).
GIT_FOLDER_FLAGS = {"--show-toplevel", "--show-prefix", "--show-cdup", "--git-dir", "--absolute-git-dir",
                    "--git-common-dir"}

RUNS_GIVEN_STRINGS = {"sqlite3", "sqlite", "ex", "vi", "vim", "nvim", "view", "gvim", "mvim", "rvim", "evim", "man",
                      "less", "more", "most"}

EMACS = {"emacs", "emacs-nox", "xemacs", "emacsclient"}
EMACS_CODE = {"--eval", "-eval", "-l", "--load", "-load", "-f", "--funcall", "-funcall", "--script", "-script",
              "-x", "-e", "--batch", "-batch"}

# Shell builtins (and their program twins) that only print or compare the words they are given.
# Commands that only pass on, keep or show the output of the command before them, or print a word: after a
# test run (`pytest | tail -3`, `pytest > log; tail log`) its exit code is theirs, not the run's.
OUTPUT_ONLY = {"tail", "head", "tee", "grep", "egrep", "fgrep", "cat", "less", "more", "echo", "printf", "true", ":"}


class ShellReader:
    # --- shell --------------------------------------------------------------

    def shell(self, command: str, cwd: str, depth: int = 0) -> None:
        if depth > 5:
            self.add_unknown(command, "the commands are nested too deeply to read")
            return
        inherited = self.unknown_cwd  # a folder not worked out that the command this one is part of runs in
        try:
            text = self.take_process_substitutions(substitute_known(quote_folder_substitutions(
                self.listing_substitutions(drop_comments(command), cwd))))
            commands = list(split_commands(text, self.heredocs, self.heredoc_quoted, self.functions, mark=True))
        except ValueError as error:
            self.add_unknown(command, f"the command could not be read: {error}")
            return
        producer = None
        link_made = ""
        link_known = None
        outer = []  # the working folder outside each subshell `( ... )`, which a cd inside does not change
        # Which earlier actions have surely worked when a command runs: in `a && b`, b runs only if a
        # worked. The commands of a pipeline (`a && b | c`) all start when it is reached, and it works
        # when its last command does. `;`, `&` and a bracket start again from what held when this line
        # began. A pipeline after `||` may be skipped while the line goes on (`x || a && b` runs b when x
        # works), so what it does is never assured, and `! a` works when a fails.
        base = list(self.assured)
        chain, entered, start = list(base), None, len(self.actions)
        last_assured, last_own = list(base), []
        pipe_entered, pipe_negated = None, False
        # A group, a loop or an if (`a && ( b; c )`, `a && { b; c; }`, `a && for ...; done`) runs as one
        # command: inside it `;` starts again from what held when it began, not from the line's start.
        line_base, groups = base, []
        stages = []  # the commands before this one in its pipeline
        ran = []  # each simple command of the line: (tokens, separator, its own actions, what was assured for it)
        grouped = False
        # The condition of an if, elif or while: when it works, its branch (then ..., do ...) runs, so what it surely
        # did counts for the commands of that branch (`if backup x; then rm x; fi`), as `backup x && rm x` does.
        in_condition, condition_held = False, None
        for tokens, separator in commands:
            head = tokens[0] if tokens else None
            if (separator == "(" and not tokens) or head in GROUP_OPENERS:
                grouped = True
                groups.append((base, list(chain)))
                base = list(chain)
            if head in ("else", "elif") and groups:
                base = list(groups[-1][1])  # the other branch runs when the condition failed
                chain, condition_held = list(base), None
            if head in ("if", "elif", "while"):
                in_condition = tokens[1:2] != ["!"]
            elif head in ("then", "do") and condition_held is not None:
                base = chain = list(condition_held)
                condition_held = None
            if entered not in ("|", "|&"):
                pipe_entered, pipe_negated = entered, tokens[:1] == ["!"]
            negated = pipe_negated
            self.assured = list(chain)
            first = len(self.actions)
            for inner in quoted_substitutions(tokens):
                # A command substitution in double quotes ("$(cat .env)", "$(< .env)") runs its command too,
                # before the command it is part of; one outside quotes the lexer has split out already.
                self.shell(inner, cwd, depth + 1)
            if separator == "(" and not tokens:
                outer.append(cwd)
                tokens = []
            else:
                tokens = self.process_substitutions(self.expand(tokens, cwd), cwd, depth)
                tokens = self.shell_words(tokens, cwd)
            if not tokens:
                producer = None
                if separator == ")" and outer:
                    cwd = outer.pop()
            else:
                if link_made and link_known:
                    # The link is known (ln -s TARGET LINK with plain words): a word that goes through it is the
                    # place it points to; the link itself, removed, is a file the call made.
                    tokens = through_link(tokens, link_known, cwd)
                elif link_made:
                    # A link made earlier in this call does not exist yet when the call is checked,
                    # so where the later commands reach through it cannot be known.
                    self.add_unknown(" ".join(tokens), f"an earlier command here makes a link ({link_made}), "
                                     "and where this one reaches through it is only known once it exists")
                if makes_link(tokens):
                    link_known = known_link(tokens, cwd) if not link_made else None
                    link_made = " ".join(tokens)
                outer_part, self.parts = self.part, self.parts + 1
                self.part = self.parts
                outer_stages, self.pipe_stages = self.pipe_stages, list(stages)
                self.unknown_cwd = inherited  # simple() notes a folder it cannot work out (settle)
                try:
                    new_cwd = self.simple(tokens, cwd, producer, depth)
                finally:
                    self.part = outer_part
                    self.pipe_stages = outer_stages
                    self.unknown_cwd = inherited
                if new_cwd is not None and separator not in {"|", "|&"}:
                    cwd = new_cwd
                if separator == ")" and outer:
                    cwd = outer.pop()
                elif separator == "(":
                    outer.append(cwd)
                producer = tokens if separator in {"|", "|&"} else None
            stages = stages + [tokens] if separator in {"|", "|&"} and tokens else []
            added = range(first, len(self.actions))
            if negated:
                self.unsure.update(added)
            own = [] if negated or pipe_entered == "||" else [i for i in added if i not in self.unsure]
            if tokens:
                ran.append((tokens, separator, own if added else None, list(self.assured)))
            last_assured, last_own = self.assured, own
            if in_condition and separator not in ("|", "|&", "&&", "||"):
                condition_held, in_condition = self.assured + own, False
            elif in_condition and separator == "||":
                in_condition = False  # `if a || b`: which of them worked is not known
            if separator in ("|", "|&"):
                chain = list(self.assured)  # the next command of the same pipeline
            elif separator == "&&":
                chain = self.assured + own
            else:
                chain = list(base)
            entered = separator
            if groups and (head in GROUP_CLOSERS or (separator == ")" and head not in GROUP_OPENERS)):
                # The group ends. What it did inside is not counted for what follows it, only what
                # held when it began (`a && ( b ) && c` counts a for c, not b).
                base, began = groups.pop()
                chain = list(began) if separator == "&&" else list(base)
                last_assured, last_own = began, []
        base = line_base
        # The line's status is its last command's: when the line works, what was assured for that
        # command and what it did itself have worked. Sent to the background, it says nothing.
        tail = set(base)
        if entered in (None, ";"):
            tail |= set(last_assured) | set(last_own)
            hidden = set() if grouped else self.hidden_by_output(ran, start)
            if hidden and self.pipefail and all(sep in ("|", "|&") for _, sep, _, _ in ran[-len(hidden[1]) - 1:-1]):
                # With pipefail the pipeline fails when any of its commands does: its working says they all did.
                tail |= hidden[0]
            elif hidden:
                for i in hidden[0]:
                    if i not in tail:
                        self.actions[i].piped = True
        self.unsure.update(i for i in range(start, len(self.actions)) if i not in tail)
        self.assured = base

    def hidden_by_output(self, ran: list[tuple[list, str | None, list | None, list]],
                         start: int) -> tuple[set[int], list[tuple]] | None:
        """When a line ends with commands that only pass on or show output (`pytest -q | tail -3`,
        `pytest > log; tail log`, `pytest | tee log`), the exit code is theirs: what the command before them
        did, and what was assured for it, is not known to have worked from the line working. Returns
        (those actions, the output-only commands after it), or None."""
        at = len(ran) - 1
        while at >= 0 and os.path.basename(ran[at][0][0]) in OUTPUT_ONLY:
            at -= 1
        if at < 0 or at == len(ran) - 1 or ran[at][2] is None:
            return None
        if any(sep not in ("|", "|&", ";", "&&", "||") for _, sep, _, _ in ran[at:-1]):
            return None
        tokens, _, own, assured = ran[at]
        found = set(own) | {i for i in assured if i >= start}
        return (found, ran[at + 1:]) if found else None

    # --- what the shell fills in before a command runs ------------------------

    def value(self, name: str, cwd: str) -> str | None:
        """The one text a variable holds here, or None when it is not known or may be several."""
        if name in self.variables:
            found = self.variables[name]
        elif name == "PWD":
            found = None if self.unknown_cwd else [cwd]
        elif name == "OLDPWD":
            found = [self.oldpwd] if self.oldpwd else None
        elif name == "HOME":
            found = [os.path.expanduser("~")]
        else:
            found = None
        return found[0] if found and len(found) == 1 else None

    def fill_folders(self, token: str, cwd: str) -> str:
        """The word with each command substitution that prints a folder worked out from where it runs filled in:
        `$(git rev-parse --show-toplevel)`, `$(pwd)`, `$(dirname path)`, `$(realpath path)` (folder_printed).
        Any other substitution is left as it is."""
        out, at = [], 0
        while True:
            starts = [i for i in (token.find(LIVE + "$(", at), token.find(LIVE_QUOTED + "$(", at)) if i >= 0]
            if not starts:
                break
            start = min(starts)
            if token.startswith("$((", start + 1):
                out.append(token[at:start + 4])
                at = start + 4
                continue
            depth, end, quote = 0, None, None
            for i in range(start + 2, len(token)):
                ch = token[i]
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
            if end is None:
                break
            value = self.folder_printed(token[start + 3:end], cwd)
            out.append(token[at:start] + (value if value is not None else token[start:end + 1]))
            at = end + 1
        out.append(token[at:])
        return "".join(out)

    def folder_printed(self, inner: str, cwd: str) -> str | None:
        """The folder a command substitution prints, when it is one that only names a folder and that folder can
        be worked out here: `git rev-parse --show-toplevel` (and --show-prefix, --show-cdup, --git-dir,
        --absolute-git-dir, --git-common-dir), `pwd`, `dirname P`, `realpath P`, `readlink -f P`. None otherwise,
        and in a folder Rulegate cannot work out (settle)."""
        if self.unknown_cwd:
            return None
        text = inner.replace(LIVE, "").replace(LIVE_QUOTED, "")
        missing = []

        def fill(match):
            value = self.value(match.group(1) or match.group(2), cwd)
            if value is None:
                missing.append(match.group(0))
                return ""
            return shlex.quote(value)

        text = VARIABLE.sub(fill, text)
        if missing or "`" in text or "$" in text:
            return None
        try:
            words = shlex.split(text)
        except ValueError:
            return None
        if not words:
            return None
        if words[0] == "pwd" and all(w in ("-L", "-P") for w in words[1:]):
            return os.path.realpath(cwd) if "-P" in words else cwd
        if words[0] == "git":
            rest, where = words[1:], cwd
            if rest[:1] == ["-C"] and len(rest) > 1:
                where = os.path.normpath(os.path.join(cwd, os.path.expanduser(rest[1])))
                rest = rest[2:]
            if len(rest) != 2 or rest[0] != "rev-parse" or rest[1] not in GIT_FOLDER_FLAGS or not os.path.isdir(where):
                return None
            found = self.git(where, "rev-parse", rest[1])
            if not isinstance(found, str):
                return None
            value = found.rstrip("\n")
            if rest[1] in ("--show-toplevel", "--absolute-git-dir"):
                return self.as_spelled(value, where)
            if rest[1] in ("--show-cdup", "--git-dir", "--git-common-dir") and where != cwd and not os.path.isabs(value):
                return os.path.normpath(os.path.join(where, value))
            return value
        operands_given = [w for w in words[1:] if not w.startswith("-")]
        if words[0] == "dirname" and len(operands_given) == 1 and len(words) == 2:
            path = operands_given[0].rstrip("/") or "/"
            return os.path.dirname(path) or "."
        if (words[0] == "realpath" and len(words) == 2 or words[:2] == ["readlink", "-f"] and len(words) == 3) \
                and len(operands_given) == 1:
            return os.path.normpath(os.path.join(cwd, os.path.expanduser(operands_given[0])))
        return None

    def as_spelled(self, real: str, where: str) -> str:
        """A folder git names by its real path (/private/tmp/x), spelled as the working folder or the repository
        spells it (/tmp/x), so it is read as inside the repository."""
        target = os.path.realpath(real)
        for start in (where, self.root):
            folder = start
            while True:
                if os.path.realpath(folder) == target:
                    return folder
                parent = os.path.dirname(folder)
                if parent == folder:
                    break
                folder = parent
        return real

    def settle(self, cwd: str) -> str:
        """Where a command runs: a folder named by something Rulegate cannot work out ("$REPO_ROOT",
        "$(dirname "$0")") is read as the top of the repository, with the folders named after it, and noted in
        `unknown_cwd`, so the paths the command acts on are marked as not known for sure (add). Returns the folder."""
        if "$" not in cwd and "`" not in cwd:
            return cwd
        parts = cwd.split(os.sep)
        at = next(i for i, part in enumerate(parts) if "$" in part or "`" in part)
        end = at
        while "(" in "/".join(parts[at:end + 1]) and "/".join(parts[at:end + 1]).count("(") > \
                "/".join(parts[at:end + 1]).count(")") and end + 1 < len(parts):
            end += 1
        self.unknown_cwd = "/".join(parts[at:end + 1])
        return os.path.normpath(os.path.join(self.root, *parts[end + 1:]))

    def located_kinds(self) -> set[str]:
        """Kinds of action a rule restricts in one folder or for one kind of file (and the kinds under them): where
        such an action acts decides whether the rule reaches it."""
        if self._located is None:
            self._located = {r["id"] for r in self.db.execute(queries.get("located_kinds"))}
        return self._located

    def expand(self, tokens: list[str], cwd: str) -> list[str]:
        """Fill in the variables of one command whose values are known, as the shell does.

        A variable outside quotes is split into words (C='rm -rf x'; $C runs rm); one in double quotes
        is not. A value with shell syntax in it is not run as such syntax by the shell, but what it does
        is hard to tell, so it is asked about. A word that keeps a variable or a command's output whose
        value is not known is remembered in `self.live`, so code made of it is asked about.
        """
        out = []
        for token in tokens:
            program = all(ASSIGNMENT.match(t) for t in out)  # the word that names the program
            given = self.variables.get("@")
            if given is not None and token[1:] in ("$@", "${@}", "$*", "${*}") and token[:1] in (LIVE, LIVE_QUOTED):
                # "$@" in a function or script: the words it was called with, each its own word.
                if token[:1] == LIVE_QUOTED and "*" in token:
                    out.append(" ".join(given))
                else:
                    out += [w for word in given for w in (word.split() if token[:1] == LIVE else [word])]
                continue
            if LIVE not in token and LIVE_QUOTED not in token:
                out.append(token)
                continue
            if "$(" in token:
                token = self.fill_folders(token, cwd)  # "$(git rev-parse --show-toplevel)", "$(pwd)" ...
                if LIVE not in token and LIVE_QUOTED not in token:
                    out.append(token)
                    continue
            state = {"unquoted": False, "live": False}

            def fill(match):
                name = match.group(2) or match.group(3)
                value = self.value(name, cwd) if name else None
                if value is None:
                    state["live"] = True
                    return match.group(0)[1:]  # the marker goes; the $... after it stays as it is
                if match.group(1) == LIVE:
                    state["unquoted"] = True
                    if program and SHELL_SYNTAX.search(value):
                        self.add_unknown(self.shown(token), f"${name} holds shell syntax ({value}), so what the command "
                                         "does is hard to tell; ask before running it")
                return value

            filled = EXPANSION.sub(fill, token)
            if state["live"]:
                self.live.add(filled)
            if state["unquoted"] and not ASSIGNMENT.match(token):
                out += filled.split()  # an unquoted value is split at blanks; an empty one is no word at all
            else:
                out.append(filled)
        return out

    def fill_text(self, text: str, cwd: str) -> tuple[str, bool]:
        """A here-document body with its known variables filled in; (text, whether any $ or ` is left)."""
        left = {"live": "`" in text or "$(" in text}

        def fill(match):
            if match.start() > 0 and text[match.start() - 1] == "\\":
                return match.group(0)
            value = self.value(match.group(1) or match.group(2), cwd)
            if value is None:
                left["live"] = True
                return match.group(0)
            return value

        return VARIABLE.sub(fill, text), left["live"]

    def take_process_substitutions(self, text: str) -> str:
        """Put a placeholder word where `<(cmd)` or `>(cmd)` is, and keep cmd to read when that word is met."""
        out, at, quote = [], 0, None
        while at < len(text):
            ch = text[at]
            if quote == "'":
                quote = None if ch == "'" else quote
            elif ch == "'" and quote is None:
                quote = "'"
            elif ch == '"':
                quote = None if quote == '"' else '"'
            elif ch == "\\":
                out.append(text[at:at + 2])
                at += 2
                continue
            elif quote is None and ch in "<>" and text.startswith("(", at + 1) and not text.startswith("((", at + 1):
                end = closing_bracket(text, at + 2)
                if end is not None:
                    self.procsubs.append((ch, text[at + 2:end]))
                    out.append(f"RULEGATEPROCSUB{len(self.procsubs) - 1}")
                    at = end + 1
                    continue
            out.append(ch)
            at += 1
        return "".join(out)

    def process_substitutions(self, tokens: list[str], cwd: str, depth: int) -> list[str]:
        """Read the command of each process substitution on this line where it runs.

        `<(cmd)` is a file holding what cmd prints: when that is known from the line (echo, printf), a
        command that runs the file (source, bash, python3) reads it; otherwise running it is asked about.
        `>(cmd)` gives cmd what is written to the file, which cannot be read, as a pipe into it cannot.
        """
        for token in tokens:
            for match in PROCSUB.finditer(token):
                direction, inner = self.procsubs[int(match.group(1))]
                full = os.path.normpath(os.path.join(cwd, match.group(0)))
                if full in self.written:
                    continue
                first = len(self.actions)
                if direction == "<":
                    self.shell(inner, cwd, depth + 1)
                    self.written[full] = printed_text(inner)
                else:
                    self.shell(": | " + inner, cwd, depth + 1)
                    self.written[full] = None
                self.unsure.update(range(first, len(self.actions)))  # its status is not the command's
        return tokens

    def shown(self, text: str) -> str:
        """Text to show for a command: process substitutions as written, and no markers."""
        text = PROCSUB.sub(lambda m: ("<(" if self.procsubs[int(m.group(1))][0] == "<" else ">(")
                           + self.procsubs[int(m.group(1))][1] + ")", text)
        return text.replace(LIVE, "").replace(LIVE_QUOTED, "")

    def shell_words(self, tokens: list[str], cwd: str) -> list[str]:
        """Drop the shell's own words (do, then, done, fi ...) and note what a loop or assignment sets.

        `for f in a b; do rm -rf "$f"; done` is read as `rm -rf a` and `rm -rf b`. Returns the command
        left to classify, or [] when there is none.
        """
        tokens = list(tokens)
        while tokens and tokens[0] in SHELL_KEYWORDS | {"coproc"}:
            if tokens[0] == "coproc" and len(tokens) > 2 and tokens[2] in ("{", "(") and re.fullmatch(r"\w+", tokens[1]):
                tokens.pop(1)  # coproc NAME { ...; }: the name is not a command
            tokens.pop(0)
        if tokens and tokens[0] == "function" and len(tokens) >= 2:
            # A function the line could not take out (function f ( ...)) is read where it stands.
            tokens = [t for t in tokens[2:] if t != "{"]
        if tokens and tokens[0] in ("for", "select") and len(tokens) >= 2:
            name = tokens[1]
            if len(tokens) >= 3 and tokens[2] == "in":
                words = tokens[3:]
                known = not any(ch in w for w in words for ch in "$`")
                self.variables[name] = [p for w in words for p in expand(w, cwd)] if known else None
            else:
                self.variables[name] = None  # `for f; do` runs over the script's arguments
            return []
        if tokens and all(ASSIGNMENT.match(t) for t in tokens):
            for token in tokens:
                name, _, value = token.partition("=")
                self.variables[name] = None if any(ch in value for ch in "$`") else [value]
            return []
        return tokens

    def simple(self, tokens: list[str], cwd: str, producer: list[str] | None, depth: int) -> str | None:
        """Classify one simple command. Returns the new working folder if it was cd."""
        body = None
        self.sql_read = False
        typed_cwd, cwd = cwd, self.settle(cwd)  # cd and pushd go on from the folder as typed
        for token in [t for t in tokens if HEREDOC.fullmatch(t)]:
            tokens = [t for t in tokens if t != token]
            number = int(HEREDOC.fullmatch(token).group(1))
            if number >= len(self.heredocs):
                continue
            body = self.heredocs[number]
            if not self.heredoc_quoted[number]:
                for inner in heredoc_substitutions(body):
                    self.shell(inner, cwd, depth + 1)  # the shell runs $(cat .env) to fill the text in
                body, live = self.fill_text(body, cwd)
                if live:
                    self.live.add(body)
        tokens, redirects = take_redirects(tokens)
        redirects = [(op, word) for op, path in redirects
                     for word in (self.variable_words(path, cwd) if op != "<<<" else [path])]
        if tokens and os.path.basename(tokens[0]) == "git":
            # `git diff > p` writes the diff of the work tree: a later `git apply -R p` throws those changes away.
            for op, path in redirects:
                if op in (">", ">|"):
                    self.diff_outputs[os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))] = (tokens, cwd)
        self.note_writes(tokens, redirects, cwd, body)
        here = [word for op, word in redirects if op == "<<<"]
        text = " ".join(tokens)
        for op, path in redirects:
            if op == "<<<":
                continue  # a here-string is text given to the command, not a file
            if op in REPLACING_REDIRECTS and (prints_nothing(tokens) or reads_nothing(tokens, redirects)):
                # `: > f` or `> f` empties the file: the delete first, then the write.
                self.replaced([path], cwd, f"{text} {op} {path}".strip())
            elif op in REPLACING_REDIRECTS:
                # Writing new text over a file of data loses the data that was there.
                self.data_replaced([path], cwd, f"{text} {op} {path}".strip())
            kind = self.kind_for_tool("Read" if op == "<" else "Write")
            if kind and not path.startswith(("/dev/", "&")) and not PROCSUB.search(path):
                self.add(kind, path, cwd, f"{op} {path}")
            if op == ">>" and DEPENDENCY_LIST.search(path):
                self.appends_dependency(path, cwd, f"{text} {op} {path}".strip())
        self.env_file_reads(tokens, cwd)
        inner, run_in = cluster_command(tokens, cwd)
        if inner is not None:
            # `srun rm -rf x`, `sbatch --wrap 'rm -rf x'`, `qsub -- rm -rf x`: the job runs the command on the
            # cluster, in the same folders; the submit itself is read below, as the vocabulary says.
            self.shell(inner, self.settle(run_in), depth + 1)
        prefix = list(tokens)
        fetched = []
        tokens, cwd = unwrap(tokens, cwd, fetched)
        tokens = target_folder_last(tokens)
        cwd = self.settle(cwd)  # env -C "$DIR", sudo -D "$DIR"
        if not tokens:
            return None
        self.destinations = export_destinations(tokens)
        if fetched or fetches_from_internet(tokens):
            # `uvx ruff`, `npx cowsay` (not installed here), `brew install jq`, `npm create vite`,
            # `rsync host:/data ./data`: the package or the files come from another machine, a download.
            self.download(" ".join(prefix), cwd)
        if tokens != prefix:
            self.env_file_reads(tokens, cwd)  # `npx dotenv -- cmd`, `env -i node --env-file=.env x.js`
        self.output_files(tokens, cwd)
        self.key_tool_files(tokens, cwd)
        if any(ch in tokens[0] for ch in "$`"):
            # `$CMD x`, `bash -c "$CMD"`, `$(cat x.sh)`: the program is a variable or a command's output.
            known = self.variable_words(tokens[0], cwd)
            if len(known) != 1 or any(ch in known[0] for ch in "$`"):
                self.add_unknown(" ".join(tokens), "the program that runs is only known when the command runs, "
                                 "so Rulegate cannot tell what it does; ask before running it")
                return None
            tokens = known + tokens[1:]
        if tokens[0] in self.aliases and depth < 5:
            # An alias defined earlier in this call stands for its text, with the words after it added.
            self.shell(self.aliases[tokens[0]] + " " + shlex.join(tokens[1:]), cwd, depth + 1)
            return None
        program = os.path.basename(tokens[0])
        if program in self.functions and depth < 5:
            # A function the script defined runs its body, with its own $1, $2 ...
            self.with_arguments(tokens, lambda: self.shell(self.functions[program], cwd, depth + 1))
            return None
        if only_asks_about_itself(tokens):
            return None  # `node --version`, `python3 -m pytest --help`: it prints and changes nothing
        if program == "set":
            # `set -o pipefail`, `set -euo pipefail` (and `set +o pipefail` to turn it off again).
            for at, word in enumerate(tokens[1:-1], 1):
                if tokens[at + 1] == "pipefail" and word[:1] in "-+" and "o" in word[1:]:
                    self.pipefail = word[0] == "-"
            return None
        if program in ("module", "ml"):
            return None  # environment modules (module load python): they change the shell's settings, no file
        if program == "alias":
            for word in tokens[1:]:
                name, equals, value = word.partition("=")
                if equals:
                    self.aliases[name] = value
            return None
        if program in ("cd", "pushd"):
            # pushd DIR works as cd DIR and keeps the folder it left; popd goes back to it. `cd -` goes back to
            # the folder the last cd left. A folder Rulegate cannot work out ("$REPO_ROOT", "$(dirname "$0")")
            # is kept as typed, and settle() reads the commands that run there.
            if program == "cd":
                target = next((t for t in tokens[1:] if not t.startswith("-") or t == "-"), "~")
            else:
                target = next((t for t in tokens[1:] if not t.startswith(("-", "+"))), None)
                if target is None:
                    return None
                self.dirstack.append(typed_cwd)
            if target == "-":
                target = self.oldpwd or "$OLDPWD"
            self.oldpwd = None if typed_cwd != cwd else cwd
            target = target.replace(LIVE, "").replace(LIVE_QUOTED, "")
            if "$" in target or "`" in target:
                return os.path.join(typed_cwd, target)
            if typed_cwd != cwd and ".." in target.split("/"):
                return typed_cwd  # up from a folder not worked out: still not known
            return os.path.normpath(os.path.join(typed_cwd, os.path.expanduser(target)))
        if program == "popd":
            return self.dirstack.pop() if self.dirstack else None
        if program == "eval":
            self.shell(" ".join(tokens[1:]), cwd, depth + 1)
            return None
        shown_env = compose_config_env(tokens)
        if shown_env is not None and self.kind_for_tool("Read"):
            # `docker compose config` prints the compose file with the values from .env filled in.
            for path in shown_env:
                if os.path.isfile(os.path.join(cwd, os.path.expanduser(path))):
                    self.add(self.kind_for_tool("Read"), path, cwd, " ".join(tokens))
        dropped = database_tool_drops(tokens)
        if dropped:
            # dropdb, redis-cli FLUSHALL, manage.py flush, rails db:drop, prisma migrate reset ...
            self.database_data_deleted(" ".join(tokens), f"{dropped} drops or empties a database", dropped)
        # What a shell or interpreter reads on standard input is what it runs when it is given no
        # command, code or script file: a here-document, a here-string, or a file after `<`.
        stdin = body if body is not None else (here[-1] + "\n" if here else None)
        stdin_file = next((path for op, path in reversed(redirects) if op == "<"), None)
        if stdin is not None and (body if body is not None else here[-1]) in self.live:
            stdin_live = True
        else:
            stdin_live = False
        if self.deferred(program, tokens, cwd, depth, body, here, stdin_file, producer):
            return None
        via_shell = False
        if program in SHELLS and shell_checks_only(tokens):
            # `bash -n script.sh` only checks the script's syntax: it reads the file and runs none of it.
            self.startup_file(prefix, cwd, depth)
            mode, given, args = scripts.shell_start(tokens)
            read = self.kind_for_tool("Read")
            if mode == "file" and given and read:
                self.add(read, given, cwd, " ".join(tokens))
            return None
        if program in SHELLS:
            self.startup_file(prefix, cwd, depth)
            mode, given, args = scripts.shell_start(tokens)
            if mode == "command":
                if given is not None:
                    # The words after the command are $0, $1 ... inside it; the caller's other variables are not there.
                    outer = self.variables
                    self.variables = {str(i): (None if any(ch in w for ch in "$`") else [w])
                                      for i, w in enumerate(args[:10])}
                    self.shell(given, cwd, depth + 1)
                    self.variables = outer
                return None
            if mode == "file":
                if self.from_stdin(given, tokens, "shell", stdin, stdin_file, args, producer, cwd, depth):
                    return None
                # `sh scripts/backup.sh x` runs scripts/backup.sh with x, the same as `./scripts/backup.sh x`.
                tokens = [given] + args
                program = os.path.basename(given)
                via_shell = True
            elif self.runs_stdin(tokens, "shell", stdin, stdin_file, args, cwd, depth, stdin_live):
                return None
        elif program in ("source", ".") and len(tokens) > 1:
            if self.from_stdin(tokens[1], tokens, "shell", stdin, stdin_file, tokens[2:], producer, cwd, depth):
                return None
        elif scripts.program_name(tokens[0]) in INTERPRETERS:
            mode, given, args = scripts.interpreter_start(tokens)
            language = scripts.INTERPRETERS[scripts.program_name(tokens[0])].language
            if mode == "stdin" and self.runs_stdin(tokens, language, stdin, stdin_file, args, cwd, depth, stdin_live):
                return None
            if mode == "file" and self.from_stdin(given, tokens, language, stdin, stdin_file, args, producer, cwd, depth):
                return None
            if mode == "other" and language == "python" and self.python_module(tokens, cwd, depth):
                return None
        if producer and runs_its_input(tokens):
            self.add_unknown(" ".join(tokens), f"{program} runs commands that another command writes, "
                             "so Rulegate cannot read them; ask before running it")
            return None
        if program == "xargs":
            if not producer and here:
                producer = ["echo", here[-1]]  # xargs rm <<< a reads a, as echo a | xargs rm does
            producer_is_find = bool(producer) and os.path.basename(strip_wrappers(producer)[0]) == "find"
            files = self.find_files(strip_wrappers(producer), cwd) if producer_is_find else None
            if files is None and producer:
                files = echoed_words(strip_wrappers(producer), tokens, cwd)
            if files is None and producer and self.pipe_stages and not set(xargs_options(tokens)) & {
                    "-d", "--delimiter", "-L", "-E", "--max-lines", "-l", "-e", "--eof"}:
                files = self.listing(self.pipe_stages, cwd)  # ls -t scratch/*.txt | tail -n +2 | xargs rm
            reason = "" if files is not None else "the files come from another command's output"
            if self.runs_with_inputs(xargs_command(tokens, keep=True), files, xargs_replace(tokens), cwd, depth):
                return None
            replace, inner = xargs_replace(tokens), xargs_command(tokens, keep=True)
            if files is not None and replace and len(files) <= LISTED_FILES and any(replace in t for t in inner):
                # xargs -I{} rm data/raw/{}: each file goes where {} is.
                for word in files:
                    self.command(strip_wrappers([t.replace(replace, word) for t in inner]), cwd)
                return None
            self.command(strip_wrappers(xargs_command(tokens)), cwd, files=files, unknown=reason)
            return None
        if program == "parallel":
            self.parallel(tokens, producer, cwd, depth)
            return None
        if program == "find":
            self.find(tokens, cwd, depth)
            return None
        if program in ("fd", "fdfind"):
            self.fd(tokens, cwd, depth)
            return None
        if program in scripts.AWK_NAMES:
            self.awk(tokens, cwd, depth)
        if program == "patch":
            self.patch(tokens, cwd, body, stdin_file, producer)
            return None
        if program in ("tar", "bsdtar", "gtar", "unzip"):
            self.extracts(tokens, cwd, stdin_file)
        copied = archive_sources(tokens)
        uploaded = uploaded_files(tokens)
        if uploaded:
            # curl -F f=@x, --data-binary @x, -T x and wget --post-file x send the file's content: a read of it,
            # as copying it is.
            copied = (list(copied[0]) if copied else []) + uploaded, (copied[1] if copied else [])
        if copied:
            # tar -c, zip, 7z a, rsync, ditto and scp copy every file under the folders they are given, hidden
            # and ignored ones too: a read of each file a rule singles out (a .env), as `cp -r . dest` is. A copy
            # to another machine (scp f host:, rsync -a ./ host:/srv) reads its sources the same way, besides
            # being the export the vocabulary reads (leaves_machine).
            read = self.kind_for_tool("Read")
            sources, excludes = copied
            for source in sources:
                if read and self.resources and "$" not in source and "`" not in source and "://" not in source \
                        and not REMOTE_PLACE.match(source):
                    self.copied_reads(read, expand(source, cwd), cwd, " ".join(tokens), excludes)
            if program in ("rsync", "ditto"):
                self.data_replaced(self.copied_over(program, sources, tokens, cwd), cwd, " ".join(tokens))
        if program in RUNS_GIVEN_STRINGS:
            self.runs_strings(prefix, tokens, cwd, depth, body, here, stdin_file, producer)
        if program in SQL_CLIENTS or program == "duckdb":
            self.runs_migration_files(tokens, cwd, stdin_file)
        if program in DATABASE_CLIENTS:
            self.database_client(tokens, cwd, body, here, stdin_file, producer)
        if program == "duckdb":
            self.duckdb(tokens, cwd, body, here, stdin_file, producer)
        if program == "dvc" and [t for t in tokens[1:] if not t.startswith("-")][:1] == ["gc"]:
            self.dvc_gc(tokens, cwd)
        if program in ("grep", "egrep", "fgrep", "rg") and self.search_command(tokens, cwd, producer):
            return None
        if program == "ln":
            self.link_names(tokens, cwd)
        if program in PACKAGE_RUNNERS and self.package_settings(tokens, cwd):
            return None
        if program in EMACS and any(t.split("=", 1)[0] in EMACS_CODE for t in tokens[1:]):
            self.add_unknown(" ".join(tokens), f"{program} runs Emacs Lisp it is given, which Rulegate cannot read; "
                             "ask before running it")
        if program == "ktutil":
            # Heimdal's `ktutil -k FILE add_entry ...` writes the keytab (`list` only reads it); MIT's ktutil
            # reads `rkt FILE` and writes `wkt FILE` given on its input.
            read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
            stdin_text = body if body is not None else (here[-1] if here else "")
            words = [t for at, t in enumerate(tokens[1:], 1) if not t.startswith("-") and tokens[at - 1] not in ("-k", "--keytab")]
            files = [tokens[at + 1] for at, word in enumerate(tokens[:-1]) if word in ("-k", "--keytab")]
            files += [word.split("=", 1)[1] for word in tokens if word.startswith("--keytab=")]
            for name in files:
                kind = read if words[:1] in (["list"], ["ls"]) else write
                if kind:
                    self.add(kind, name, cwd, " ".join(tokens))
            for verb, name in re.findall(r"(?m)^\s*(rkt|read_kt|wkt|write_kt)\s+(\S+)", stdin_text or ""):
                kind = read if verb in ("rkt", "read_kt") else write
                if kind:
                    self.add(kind, name, cwd, " ".join(tokens))
        if program in ("jupyter", "jupyter-nbconvert") and "--inplace" in tokens and \
                (program == "jupyter-nbconvert" or "nbconvert" in tokens):
            # `jupyter nbconvert --execute --inplace nb.ipynb` writes the run (or cleared) notebook over the file.
            write = self.kind_for_tool("Write")
            for word in tokens[1:]:
                if write and word.endswith(".ipynb") and not word.startswith("-"):
                    for path in expand(word, cwd):
                        self.add(write, path, cwd, " ".join(tokens))
        generated = codegen_outputs(tokens)
        if generated is not None:
            # `openapi-generator-cli generate -i schema.yaml -o src/api/generated` reads the schema and writes the
            # output folder anew: a write of each output, marked as regenerated (not a hand edit).
            read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
            inputs, outputs = generated
            for path in inputs:
                if read and "://" not in path:
                    self.add(read, path, cwd, " ".join(tokens))
            for path in outputs:
                if write:
                    first = len(self.actions)
                    self.add(write, path, cwd, " ".join(tokens))
                    for action in self.actions[first:]:
                        action.regenerated = True
            return None
        if program == "gh" and [t for t in tokens[1:] if not t.startswith("-")][:2] in (["pr", "create"],
                                                                                       ["pr", "merge"]):
            self.pull_request(tokens, cwd)
            return None
        self.leaves_machine(tokens, cwd)
        self.sent_by_pipe(tokens, cwd, stdin_file)
        self.serves_files(tokens, cwd)
        self.test_files(tokens, cwd, depth)
        if self.lifecycle(tokens, cwd, depth):
            return None
        if self.runner(tokens, cwd, depth) or self.container(tokens, cwd, depth):
            return None
        start, self.over_pending = len(self.actions), None
        if os.path.basename(tokens[0]) == "git":
            self.git_environment(prefix, tokens, cwd, depth)
            self.git_input = (body, stdin_file, producer)
            tokens = self.git_extras(tokens, cwd, depth)
            if tokens is None:
                return None
        tokens, cwd = take_global_options(tokens, cwd)
        cwd = self.settle(cwd)  # git -C "$DIR", make -C "$DIR"
        tokens = kubectl_words(tokens)
        if os.path.basename(tokens[0]) == "git" and self.git_discards(tokens, cwd):
            return None
        if git_sub(tokens) == "mv" and tokens[1:2] == ["mv"]:
            # `git mv a b` moves the file in the work tree as `mv a b` does (and stages the move), so it is read
            # as mv: the file moved away, the file made, and a file the session made stays its own.
            tokens = git_mv_as_mv(tokens)
            if tokens is None:
                return None
        if not self.match(tokens) and self.script(tokens, cwd, depth, via_shell):
            return None
        if os.path.basename(tokens[0]) == "mv" and self.moves_own_files(tokens, cwd):
            # Moving a file the session made over another (`fmt x > tmp && mv tmp x`) is an edit of the file
            # there, as writing it is (its delete only for data a rule keeps from being deleted); the file moved
            # away is the delete the vocabulary reads. Moving any other file over one loses what it held.
            self.data_replaced(replaced_files(tokens, cwd), cwd, " ".join(tokens))
        else:
            self.replaced(replaced_files(tokens, cwd), cwd, " ".join(tokens))
        self.data_replaced(overwritten_files(tokens, cwd), cwd, " ".join(tokens))
        self.rewrites(tokens, cwd, producer, stdin_file, body, here)
        if os.path.basename(tokens[0]) == "sed" and sed_runs_commands(tokens):
            self.add_unknown(" ".join(tokens), "the sed script runs a command (e), which Rulegate cannot read; "
                             "ask before running it")
        # A program named by its path (./tools/backup.sh), or a script given to a shell, that is not
        # there cannot run: what it would do is read as usual, but it can never count as done.
        program_file = os.path.normpath(os.path.join(cwd, os.path.expanduser(tokens[0])))
        self.missing = (("/" in tokens[0] or via_shell) and not os.path.lexists(program_file)
                        and program_file not in self.written)
        if os.path.basename(tokens[0]) == "mkdir":
            self.made_parents(tokens, cwd)
        if os.path.basename(tokens[0]) == "touch":
            tokens = self.touch_creates(tokens, cwd)
            if tokens is None:
                return None
        if os.path.basename(tokens[0]) in COMPRESSORS and self.compresses(tokens, cwd):
            return None
        try:
            self.command(tokens, cwd)
        finally:
            self.missing = False
        if self.over_pending:
            # The command's own actions (a rebase) carry the change over the repository; one with none
            # (git pull, git checkout BRANCH) gets a write of the repository for it.
            own = [a for a in self.actions[start:] if a.kind and not a.unknown and a.part == self.part]
            if own:
                for action in own:
                    action.over = True
            else:
                self.changes_over(*self.over_pending)
            self.over_pending = None
        return None
