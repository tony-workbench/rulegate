"""Git commands: what they throw away, take out of the stash, show, configure, run and push."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from collections import Counter

from .paths import holds_no_files, matching, relative, scratch_path
from .programs import ASSIGNMENT, strip_wrappers, take_global_options
from .rewrites import patch_effects
from .tools import GIT_READS, names_revision

# git's own commands: a word that is not one of them may be an alias.
GIT_BUILTINS = {"add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bundle", "cat-file",
                "check-attr", "check-ignore", "check-mailmap", "check-ref-format", "checkout", "checkout-index",
                "cherry", "cherry-pick", "citool", "clean", "clone", "column", "commit", "commit-graph", "commit-tree",
                "config", "count-objects", "credential", "describe", "diff", "diff-files", "diff-index", "diff-tree",
                "difftool", "fast-export", "fast-import", "fetch", "filter-branch", "for-each-ref", "format-patch",
                "fsck", "gc", "grep", "gui", "hash-object", "help", "init", "instaweb", "interpret-trailers", "log",
                "ls-files", "ls-remote", "ls-tree", "maintenance", "merge", "merge-base", "merge-file", "mergetool",
                "mktag", "mktree", "mv", "notes", "pull", "push", "range-diff", "read-tree", "rebase", "reflog",
                "remote", "repack", "replace", "request-pull", "rerere", "reset", "restore", "rev-list", "rev-parse",
                "revert", "rm", "send-email", "shortlog", "show", "show-branch", "show-ref", "sparse-checkout",
                "stash", "status", "submodule", "switch", "symbolic-ref", "tag", "update-index", "update-ref",
                "verify-commit", "verify-tag", "version", "whatchanged", "worktree", "write-tree", "lfs",
                "filter-repo", "init-db", "prune", "var", "stripspace", "hook"}
# git commands that change files in the work tree that only git knows before they run.
GIT_CHANGES = {"pull", "merge", "rebase", "cherry-pick", "revert", "am", "apply", "checkout", "switch", "stash",
               "reset", "bisect", "worktree", "submodule", "sparse-checkout", "read-tree", "checkout-index"}
GIT_HOOKS = {"applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
             "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge",
             "pre-push", "pre-receive", "update", "proc-receive", "post-receive", "post-update",
             "reference-transaction", "push-to-checkout", "pre-auto-gc", "post-rewrite", "sendemail-validate",
             "fsmonitor-watchman", "p4-changelist", "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
             "post-index-change"}
# git settings that name a program git runs.
GIT_RUNS_SETTING = re.compile(r"^(?:core\.(?:fsmonitor|sshcommand|pager|editor|askpass)|sequence\.editor"
                              r"|diff\.external|diff\.[^.]+\.(?:command|textconv)|merge\.[^.]+\.driver"
                              r"|filter\.[^.]+\.(?:clean|smudge|process)|credential(?:\.[^.]+)*\.helper"
                              r"|gpg(?:\.[^.]+)*\.program|pager\.[^.]+|uploadpack\.packobjectshook)$")
# Variables that name a program git (or the pager and editor it starts) runs.
GIT_ENV_RUNS = {"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_EXTERNAL_DIFF", "GIT_SSH_COMMAND", "GIT_SSH", "GIT_ASKPASS",
                "SSH_ASKPASS", "GIT_PAGER", "PAGER", "EDITOR", "VISUAL", "GIT_PROXY_COMMAND", "LESSOPEN", "LESSCLOSE"}

# Options of git add and git commit that take the next word as their value.
GIT_STAGE_VALUES = {"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message", "--author",
                    "--date", "--fixup", "--squash", "-t", "--template", "--cleanup", "--chmod", "-S", "--gpg-sign",
                    "--trailer", "--pathspec-from-file"}

# Options that make git log, show, diff and stash show print the lines that changed (Classifier.git_output_reads),
# options that make them print no lines (names or counts only), and options left out of the words git is asked to
# list the files with (they write a file, run a program, or change what is printed).
GIT_PATCH_FLAGS = {"-p", "-u", "--patch", "--patch-with-stat", "--patch-with-raw", "-c", "--cc", "--dd", "--word-diff",
                   "--color-words", "-W", "--function-context", "--unified", "-U", "--remerge-diff"}
GIT_NO_PATCH_FLAGS = {"--stat", "--name-only", "--name-status", "--shortstat", "--numstat", "--summary", "-s",
                      "--no-patch", "--raw", "--dirstat", "--compact-summary", "--quiet"}
GIT_LISTING_DROPS = ("--output", "--ext-diff", "--textconv", "-O", "--format", "--pretty", "--color", "--stdout")


class GitCommands:
    # --- git commands that throw away uncommitted work ----------------------------

    def git_discards(self, tokens: list[str], cwd: str) -> bool:
        """Read what a git command throws away, as the delete of each file it loses changes to. Returns
        True when the command changes nothing at all (git clean -n), so nothing else is read for it.

        `git checkout -- PATH`, `git restore PATH`, `git reset --hard`, `git checkout -f`, `git switch
        --discard-changes` lose the uncommitted changes of the files they reset; `git stash drop` and
        `git stash clear` lose the changes kept in the stash. Which files those are is read from git.
        """
        words = [t for t in tokens[1:]]
        while words and words[0].startswith("-"):
            words.pop(0)
        if not words:
            return False
        sub, args = words[0], words[1:]
        short = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
        if sub == "clean" and ("--dry-run" in args or "n" in short):
            return True  # lists what it would delete and deletes nothing
        if sub == "clean" and self.git_clean(args, cwd, " ".join(tokens)):
            return True
        delete_kinds = {kind["id"] for kind, _, _ in self.match(["rm", "x"])}
        if any(kind["id"] in delete_kinds for kind, _, _ in self.match(tokens)):
            return False  # the vocabulary already reads it as a delete
        before, dash, after = (args[:args.index("--")], True, args[args.index("--") + 1:]) if "--" in args \
            else (args, False, [])
        named = [a for a in before if not a.startswith("-")]
        whole, tree, paths, stash = False, None, None, None
        if sub == "checkout":
            if any(a in ("-b", "-B", "--orphan", "--detach") for a in before):
                return False
            force = "--force" in before or "f" in short
            if dash:
                tree, paths = (named[0] if named else None), after
            elif named and self.is_commit(named[0], cwd):
                tree, paths = named[0], named[1:]
            else:
                paths = named
            if not paths:
                paths, whole = None, force or "--patch" in before or "p" in short
        elif sub == "restore":
            staged = "--staged" in before or "S" in short
            worktree = "--worktree" in before or "W" in short
            if staged and not worktree:
                return False  # only the staged copy is reset; the file keeps its changes
            source = next((a.split("=", 1)[1] for a in before if a.startswith("--source=")), None)
            source = source or next((before[i + 1] for i, a in enumerate(before[:-1]) if a in ("--source", "-s")), None)
            paths = [a for i, a in enumerate(before) if not a.startswith("-") and (i == 0 or before[i - 1] not in ("--source", "-s"))]
            paths += after
            tree = source or ("HEAD" if staged else None)
            if not paths:
                return False  # git restore with no path stops with an error
        elif sub == "reset":
            whole = "--hard" in before
        elif sub == "checkout-index":
            # It writes the staged copy over each file it names (all with -a): with -f over files that exist,
            # so a file's changes that are not staged are lost.
            if not ("--force" in before or "f" in short) or any(a.startswith("--prefix") for a in before):
                return False  # without -f it leaves files that exist alone; --prefix writes elsewhere
            whole = "--all" in before or "a" in short
            paths = None if whole else (named + after) or None
            tree = "index"
        elif sub == "switch":
            whole = any(a in ("--discard-changes", "--force", "-f") for a in before)
        pushing = False
        if sub == "stash":
            step = args[0] if args and not args[0].startswith("-") else "push"
            if step in ("drop", "clear"):
                stash = step
            elif step in ("push", "save"):
                pushing = True
            elif step in ("pop", "apply"):
                self.stashed = self.stashed[:-1]  # the changes are back in the files
        if not (whole or paths or stash or pushing):
            return False
        text = " ".join(tokens)
        top = self.git(cwd, "rev-parse", "--show-cdup")
        if top is None:
            # git cannot be run here; read the paths as deleted, and anything else as unknown.
            if paths:
                for path in paths:
                    for kind, _, _ in self.match(["rm", "-r", path]):
                        self.add(kind["id"], path, cwd, text)
            else:
                self.add_unknown(text, "git could not be run to see which uncommitted changes this throws away; "
                                 "ask before running it")
            return False
        if top is False:
            return False  # not in a git repository: the command stops with an error
        top = os.path.normpath(os.path.join(cwd, top.strip()))  # as the repository is named here, links kept
        if pushing:
            # `git stash` keeps the changes in the stash and resets the files; a later `git stash drop` or
            # `git stash clear` in the same call loses them, though the stash is empty when the call is checked.
            given = args[1:] if args[:1] == ["push"] else [] if args[:1] == ["save"] else args
            spec = ["--"] + (given[given.index("--") + 1:] if "--" in given else
                             [a for i, a in enumerate(given) if not a.startswith("-")
                              and not (i and given[i - 1] in ("-m", "--message", "--pathspec-from-file"))])
            kept = set((self.git(cwd, "diff", "--name-only", "-z", "--no-relative", "--diff-filter=d", "HEAD", *spec)
                        or "").split("\0"))
            every = "--all" in args or "a" in short
            untracked = every or "--include-untracked" in args or "u" in short
            if untracked:
                kept |= set((self.git(top, "ls-files", "--others", "--exclude-standard", "-z", *spec) or "").split("\0"))
                # Rulegate's own store is a folder git does not track: --all sweeps it into the stash, and
                # --include-untracked does too when it is not ignored. The checks would stop with it gone.
                store = os.path.join(top, ".rulegate")
                if os.path.isdir(store) and (every or self.git(top, "check-ignore", "-q", ".rulegate") is False):
                    kind = self.kind_for_tool("Write")
                    if kind:
                        self.add(kind, store, cwd, text)
            entry = (top, sorted(p for p in kept if p))
            self.stashed.append(entry)
            for path in entry[1]:
                # The stash keeps the changes (git stash pop brings them back), so nothing is lost; but changes
                # someone else made to data no rule lets be deleted leave the files, so the owner is asked, unless
                # the same call puts them back (pop, apply) or drops them (a delete, read as one).
                target, _ = relative(path, top, self.root)
                kinds = [kind["id"] for kind, _, _ in self.match(["rm", path])]
                if any(self.delete_forbidden(k, target) for k in kinds) and not self.own_changes_only(path, top):
                    self.stash_asks.append((entry, text, f"git stash takes the uncommitted changes to {target} out "
                                            "of the files, and a rule keeps that data from being deleted; they come "
                                            "back with git stash pop, so ask the owner first"))
                    break
            return False
        if stash:
            refs = [args[1]] if stash == "drop" and len(args) > 1 else ["stash@{0}"]
            if stash == "clear":
                listed = self.git(cwd, "stash", "list", "--format=%gd")
                refs = (listed or "").split()
            lost, just_stashed = set(), set()
            for ref in refs:
                found = self.git(cwd, "stash", "show", "--name-only", "-z", "--include-untracked", ref)
                if found is None or found is False:
                    found = self.git(cwd, "stash", "show", "--name-only", "-z", ref)
                lost |= set((found or "").split("\0"))
            # Changes stashed earlier in this same call are lost too: the top one for a drop, all for a clear.
            if self.stashed and (stash == "clear" or refs in (["stash@{0}"], ["0"])):
                for where, files in (self.stashed if stash == "clear" else self.stashed[-1:]):
                    lost |= {os.path.relpath(os.path.join(where, f), top) for f in files}
                    just_stashed |= {os.path.relpath(os.path.join(where, f), top) for f in files}
                self.stashed = [] if stash == "clear" else self.stashed[:-1]
        else:
            spec = ["--"] + (paths or [])
            lost = set((self.git(cwd, "diff", "--name-only", "-z", "--no-relative", "--diff-filter=d", *spec) or "").split("\0"))
            if (tree is not None or whole) and tree != "index":
                lost |= set((self.git(cwd, "diff", "--name-only", "-z", "--no-relative", "--diff-filter=d", "HEAD", *spec)
                             or "").split("\0"))
            if tree is not None and tree not in ("HEAD", "@", "index") and paths:
                # Taking files from another commit or branch writes its copy over each file that differs
                # from it: what the file holds now is gone, even when it was committed.
                changed = self.git(cwd, "diff", "--name-only", "-z", "--no-relative", tree, *spec)
                write = self.kind_for_tool("Write")
                # Each file it writes another commit's copy over is edited, as an Edit of it is (a rule that keeps
                # a validated file from being changed meets it); when git cannot say, each file named may be.
                for path in ([os.path.join(top, p) for p in changed.split("\0") if p] if changed else
                             paths if changed is False or changed is None else []):
                    if write:
                        self.add(write, path, cwd, text)
                if changed is False:
                    for path in paths:
                        target, full = relative(path, cwd, self.root)
                        if full and self.resource_kinds(target, full if os.path.isdir(full) else None)[0]:
                            self.add_unknown(text, f"git cannot say what {tree} holds for {self.shown(path)}, so "
                                             "Rulegate cannot tell what it writes over; ask before running it")
                            break
                elif changed:
                    self.data_replaced([p for p in changed.split("\0") if p], top, text)
        own = tree in (None, "HEAD", "@", "index") and not stash
        lost_own = set()
        if stash == "drop" and just_stashed and refs in (["stash@{0}"], ["0"]):
            # `git stash && git stash drop`: what is dropped is what this call put in the stash, which is the
            # files' changes now. Where those are only the session's own, only the session's work is lost.
            lost = lost_own = just_stashed
        owners = False
        for path in sorted(p for p in lost if p):
            kinds = [kind["id"] for kind, _, _ in self.match(["rm", path])]
            target, _ = relative(path, top, self.root)
            if (own or path in lost_own) and not any(self.delete_forbidden(k, target) for k in kinds) and self.own_changes_only(path, top):
                # The file was clean when the session first changed it: only the session's own work is undone.
                # Data no rule lets be deleted is still checked, as someone else may have changed it since.
                continue
            if not scratch_path(target, self.resource_kinds(target, None)[1]):
                owners = True  # build output, caches and scratch are made again: losing them is no reset
            for kind in kinds:
                self.add(kind, path, top, text)
        if owners and sub == "reset" and whole:
            # `git reset --hard` (no commit, or HEAD) moves no branch, but it is a reset as a rule on resetting
            # means it when it throws away the owner's uncommitted work; the delete of each file's changes is
            # judged above. Discarding the work tree another way (checkout ., restore ., stash drop) is not.
            for kind, used, pattern in self.match(["git", "reset", "--hard"]):
                if pattern.get("argv") == ["git", "reset"]:
                    self.command_as(kind, used, pattern, ["git", "reset", "--hard"], cwd, None, "")
        return False

    def git_clean(self, args: list[str], cwd: str, text: str) -> bool:
        """`git clean` deletes only files git does not track: git itself lists which (`git clean -n` with the
        same options and paths), and each one is the delete. Returns False when git cannot list them (the
        command is then read as a delete of the whole folder)."""
        if any(a in ("-i", "--interactive") or (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
               for a in args):
            return False  # it asks which files on the terminal
        keep, at, dash = [], 0, False
        while at < len(args):
            word = args[at]
            if dash or not word.startswith("-"):
                keep.append(word)
            elif word == "--":
                dash = True
                keep.append(word)
            elif word in ("-e", "--exclude") and at + 1 < len(args):
                keep += [word, args[at + 1]]
                at += 1
            elif word.startswith("--exclude=") or word in ("-d", "-x", "-X", "--quiet", "-q"):
                keep.append(word)
            elif word.startswith("--"):
                if word not in ("--force",):
                    return False  # an option this reading does not know
            else:
                letters = word[1:]
                if set(letters) - set("fdxXqe"):
                    return False
                if "e" in letters:
                    if not letters.endswith("e") or at + 1 >= len(args):
                        return False
                    keep += [f"-{letters.replace('f', '').replace('q', '')}", args[at + 1]]
                    at += 1
                else:
                    keep += [f"-{c}" for c in letters if c in "dxX"]
                if letters.count("f") > 1:
                    keep.append("-ff")
            at += 1
        listed = self.git(cwd, "-c", "core.quotepath=off", "clean", "-n", *keep)
        if not isinstance(listed, str):
            return False
        for line in listed.splitlines():
            if not line.startswith("Would remove "):
                continue
            path = line[len("Would remove "):]
            if path.endswith("/") and holds_no_files(os.path.join(cwd, path)):
                continue  # an empty folder (or folders): nothing is lost
            words =["rm", "-r", path] if path.endswith("/") else ["rm", path]
            for kind, _, _ in self.match(words):
                self.add(kind["id"], path.rstrip("/") or ".", cwd, text)
        return True

    def git_extras(self, tokens: list[str], cwd: str, depth: int) -> list[str] | None:
        """What a git command runs besides git itself, and what it changes that no kind lists.

        An alias that starts with ! is a shell command (`git config alias.x '!rm -rf src'; git x`,
        `git -c alias.x=... x`), and another alias is the git command it stands for. Hooks written in
        this call or earlier in the session run as scripts (in .git/hooks, or core.hooksPath). Settings
        that name a program (core.fsmonitor, core.pager ...) run it. `git push origin +main` forces the
        push, `git reset COMMIT` moves the branch, and `git pull`, `git checkout BRANCH`, `git stash pop`
        change files git chooses. Returns the tokens to read on, or None when nothing more is read.
        """
        settings, rest, at_cwd = dict(self.git_settings), list(tokens[1:]), cwd
        while rest and rest[0].startswith("-"):
            option = rest.pop(0)
            name, eq, value = option.partition("=")
            if name == "-c" and rest:
                key, _, val = rest.pop(0).partition("=")
                settings[key.lower()] = val
                if GIT_RUNS_SETTING.match(key.lower()):
                    self.git_setting_runs(key, val, cwd, depth)
            elif name == "-C":
                path = value if eq else (rest.pop(0) if rest else "")
                at_cwd = self.settle(os.path.normpath(os.path.join(at_cwd, os.path.expanduser(path))))
            elif name in ("--git-dir", "--work-tree", "--namespace") and not eq and rest:
                rest.pop(0)
        if not rest:
            return tokens
        sub, args = rest[0], rest[1:]
        text = " ".join(tokens)
        if sub == "config":
            self.git_config(args, at_cwd, depth)
            return tokens
        if sub not in ("help", "version"):
            # Settings this repository keeps that name a program git runs (set by an earlier call).
            kept = self.git(at_cwd, "config", "--local", "--get-regexp", GIT_RUNS_SETTING.pattern.replace("(?:", "("))
            for line in (kept or "").splitlines():
                key, _, value = line.partition(" ")
                if key.lower() not in settings and GIT_RUNS_SETTING.match(key.lower()):
                    self.git_setting_runs(key, value, at_cwd, depth)
        if sub not in GIT_BUILTINS and depth < 5:
            body = settings.get("alias." + sub.lower())
            if body is None:
                found = self.git(at_cwd, "config", "--get", "alias." + sub)
                body = found.strip() if found else None
            if body:
                if body.startswith("!"):
                    self.shell(body[1:] + (" " + shlex.join(args) if args else ""), at_cwd, depth + 1)
                else:
                    self.shell(shlex.join(tokens[:len(tokens) - len(rest)]) + " " + body
                               + (" " + shlex.join(args) if args else ""), cwd, depth + 1)
                return None
        if sub not in GIT_READS and sub not in ("help", "version", "--version"):
            self.git_hooks(settings, at_cwd, depth)
        before_dash = args[:args.index("--")] if "--" in args else args
        if sub == "push" and any(a in ("--dry-run", "-n") for a in before_dash):
            return None  # it only says what it would push
        if sub == "push":
            self.push_carries(at_cwd, text)
        if sub == "rebase" and any(a in ("--abort", "--quit", "--continue", "--skip", "--show-current-patch",
                                         "--edit-todo") for a in before_dash):
            # It ends or goes on with a rebase that was checked when it started; --abort puts the branch back.
            if not any(a in ("--quit", "--show-current-patch", "--edit-todo") for a in before_dash):
                self.changes_over(at_cwd, text)
            return None
        if sub == "replace" and any(not a.startswith("-") or a in ("-d", "--delete", "--edit", "-e", "--graft",
                                                                     "--convert-graft-file", "-f", "--force")
                                    for a in args) and not any(a in ("-l", "--list") for a in args):
            # A replace ref makes git show another commit in place of one: the history git shows is rewritten.
            for kind, _, _ in self.match(["git", "rebase"]):
                self.add(kind["id"], ".", at_cwd, text)
            return None
        if sub in ("show", "cat-file"):
            self.git_object_reads(args, at_cwd, text)
        if sub in ("log", "whatchanged", "show", "diff", "format-patch", "stash", "status", "add"):
            self.git_output_reads(sub, args, at_cwd, text)
        if sub == "bundle" and args[:1] == ["create"]:
            self.git_bundle(args[1:], at_cwd, text)
        if sub == "grep":
            self.git_grep(args, at_cwd, text, depth)
            return None
        if sub in ("add", "stage", "commit"):
            self.git_stages(sub, args, at_cwd, text)
        if sub == "pull" and not any(t in ("--rebase", "-r", "--no-rebase", "--ff-only") or t.startswith("--rebase=")
                                     for t in args):
            # pull.rebase (git -c pull.rebase=true pull, git config pull.rebase true, or the repository's own
            # setting) makes a plain pull rebase the local commits, as --rebase does.
            setting = settings.get("pull.rebase")
            if setting is None:
                found = self.git(at_cwd, "config", "--get", "pull.rebase")
                setting = found.strip() if found else None
            if setting is not None and setting.lower() not in ("false", "no", "off", "0", ""):
                tokens = tokens + ["--rebase"]
        if sub == "pull" and any(t.startswith("--rebase=") for t in tokens):
            # --rebase=false merges; --rebase=true, merges or interactive rebase the local commits, as --rebase does.
            off = any(t in ("--rebase=false", "--rebase=no") for t in tokens)
            tokens = [t for t in tokens if not t.startswith("--rebase=")] + ([] if off else ["--rebase"])
        if sub == "pull" and any(t in ("--rebase", "-r") for t in tokens) and self.nothing_to_rebase(args, at_cwd):
            # A rebase moves the branch's own commits onto what it pulls: with none, it rewrites nothing and is
            # the plain pull (a fast-forward) it then is.
            tokens = [t for t in tokens if t not in ("--rebase", "-r")]
        if sub == "push" and any(a.startswith("+") and len(a) > 1 for a in args if not a.startswith("-")):
            tokens = tokens + ["--force"]  # +REF in a refspec forces that ref
        if sub == "reset":
            before = args[:args.index("--")] if "--" in args else args
            words = [a for a in before if not a.startswith("-")]
            if (not any(a.startswith("-") and a != "-q" and a != "--quiet" for a in before) and "--" not in args
                    and len(words) == 1 and words[0] not in ("HEAD", "@")
                    and (self.is_commit(words[0], at_cwd) or names_revision(words[0], at_cwd))):
                tokens = tokens + ["--mixed"]  # git reset COMMIT moves the branch, as --mixed does
        self.git_changes(sub, args, at_cwd, text)
        if sub in ("commit", "merge", "cherry-pick", "am", "revert", "pull"):
            self.made_commits = True
        return tokens

    def git_stages(self, sub: str, args: list[str], cwd: str, text: str) -> None:
        """`git add` (., -A, -u, paths) and `git commit -a` or with paths put files into the index, to be
        committed. Staging changes no file in the work tree; it is read as a read of each file it would stage
        that a rule singles out by kind (a .env that is neither tracked nor ignored), so `git add -A` meets the
        rule on secrets as `git add .env` does, and staging ordinary files stays an ordinary command."""
        read = self.kind_for_tool("Read")
        if not read or not self.resources:
            return
        before = args[:args.index("--")] if "--" in args else args
        paths, flags, skip = [], set(), False
        for a in before:
            if skip:
                skip = False
            elif a.startswith("--"):
                flags.add(a.split("=", 1)[0])
                skip = a in GIT_STAGE_VALUES
            elif a.startswith("-") and len(a) > 1:
                for at, letter in enumerate(a[1:]):
                    flags.add("-" + letter)
                    if "-" + letter in GIT_STAGE_VALUES:
                        skip = at == len(a) - 2  # -mMSG holds its value; -am takes the next word
                        break
            else:
                paths.append(a)
        paths += args[args.index("--") + 1:] if "--" in args else []
        if "--pathspec-from-file" in flags or {"-p", "--patch", "-i", "--interactive", "-e", "--edit"} & flags \
                and sub != "commit":
            return  # the paths are in a file, or chosen by hand: it stages only what the owner picks
        if sub == "commit":
            if not ({"-a", "--all"} & flags or paths):
                return
            untracked, update = False, True
        else:
            if {"-n", "--dry-run"} & flags:
                return
            update = True
            untracked = not ({"-u", "--update"} & flags)
            if not paths and not ({"-A", "--all", "-u", "--update", "--no-ignore-removal"} & flags):
                return  # `git add` with no paths stages nothing
        spec = ["--", *paths] if paths else []
        found = []
        if untracked:
            others = ["--others"] if {"-f", "--force"} & flags and paths else ["--others", "--exclude-standard"]
            found += (self.git(cwd, "ls-files", "-z", *others, *spec) or "").split("\0")
        if update:
            found += (self.git(cwd, "ls-files", "-z", "--modified", *spec) or "").split("\0")
        for name in dict.fromkeys(f for f in found if f):
            target, full = relative(name, cwd, self.root)
            if matching(target, self.resources):
                self.add(read, name, cwd, text)

    def git_object_reads(self, args: list[str], cwd: str, text: str) -> None:
        """`git show REV:PATH` and `git cat-file -p REV:PATH` print a file as a commit holds it: a read of
        that file (a path after the colon is from the top of the repository, unless it starts with ./)."""
        read = self.kind_for_tool("Read")
        if not read:
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        top = top.strip() if top else cwd
        for arg in args:
            if arg.startswith("-") or ":" not in arg or arg.startswith(":/") or "://" in arg:
                continue
            path = arg.split(":", 1)[1]
            if not path:
                continue
            base = cwd if path.startswith(("./", "../")) else top
            self.add(read, os.path.normpath(os.path.join(base, path)), cwd, text)

    def git_output_reads(self, sub: str, args: list[str], cwd: str, text: str) -> None:
        """`git log -p`, `git show [REV]`, `git diff [REV] [-- PATH]`, `git format-patch --stdout`, `git stash show
        -p`, `git status -v` and `git add -p` print the changes they show, lines of each file included: a read of
        each such file a rule singles out (a .env, patient records). Which files they show is asked of git itself,
        with the same words and --name-only, which prints only the names. Forms that print no lines (--stat,
        --name-only, --name-status, --shortstat ...) read nothing. When git cannot list them, the call is asked about."""
        read = self.kind_for_tool("Read")
        if not read or not self.resources:
            return
        before = args[:args.index("--")] if "--" in args else list(args)
        paths = args[args.index("--") + 1:] if "--" in args else []
        names = {a.split("=", 1)[0] for a in before if a.startswith("--")}
        letters = {"-" + ch for a in before if a.startswith("-") and not a.startswith("--") and not a[1:].isdigit()
                   for ch in a[1:2]}
        flags = names | letters
        patch = bool(flags & GIT_PATCH_FLAGS) or any(re.fullmatch(r"-U\d*", a) for a in before)
        quiet = bool(flags & GIT_NO_PATCH_FLAGS)
        # The words that choose the commits and files, without those that choose what is printed: git is asked
        # for the names alone, with its own options first (git wants them before the revisions).
        kept = [a for a in before if not a.startswith(GIT_LISTING_DROPS) and a not in ("-z", "--graph", "--oneline")
                and a.split("=", 1)[0] not in GIT_PATCH_FLAGS | GIT_NO_PATCH_FLAGS and not re.fullmatch(r"-U\d*", a)]
        tail = ["--", *paths] if "--" in args else []
        lists = []
        if sub in ("log", "whatchanged"):
            if not patch:
                return
            lists.append(["log", "--name-only", "--format=", *kept, *tail])
        elif sub == "show":
            if quiet and not patch:
                return
            if any(":" in a and not a.startswith("-") for a in before):
                return  # REV:PATH prints the file itself (git_object_reads)
            lists.append(["show", "--name-only", "--format=", *kept, *tail])
        elif sub == "diff":
            if quiet and not patch:
                return
            if "--no-index" in flags:
                return  # it compares the two files it names, read as any program's named files are (unlisted)
            lists.append(["diff", "--name-only", "--no-relative", *kept, *tail])
        elif sub == "format-patch":
            if "--stdout" not in flags:
                return
            count = next((a for a in before if re.fullmatch(r"-\d+", a)), None)
            revs = [a for a in before if not a.startswith("-")]
            if count is None and len(revs) == 1 and ".." not in revs[0] and "--root" not in flags:
                revs = [revs[0] + "..HEAD"]  # format-patch REV is the commits since REV
            options = [a for a in kept if a.startswith("-") and a not in ("--stdout", "--root")]
            lists.append(["log", "--name-only", "--format=", *options, *revs, *tail])
        elif sub == "stash":
            if before[:1] != ["show"] or not patch:
                return
            refs = [a for a in before[1:] if not a.startswith("-")]
            if self.stashed and refs in ([], ["stash@{0}"], ["0"]):
                # The stash this call makes: the files it took (Classifier.git_discards).
                top, files = self.stashed[-1]
                for name in files:
                    if matching(relative(os.path.join(top, name), top, self.root)[0], self.resources):
                        self.add(read, os.path.join(top, name), cwd, text)
                return
            if self.git(cwd, "rev-parse", "--verify", "--quiet", "refs/stash") is False:
                return  # no stash: it stops with an error and prints nothing
            lists.append(["stash", "show", "--name-only", *refs])
        elif sub == "status":
            verbose = sum(a.count("v") for a in before if re.fullmatch(r"-v+", a)) + before.count("--verbose")
            if not verbose:
                return
            lists.append(["diff", "--cached", "--name-only", "--no-relative"])
            if verbose > 1:
                lists.append(["diff", "--name-only", "--no-relative"])
        elif sub == "add":
            if not flags & {"-p", "--patch", "-i", "--interactive", "-e", "--edit"}:
                return
            words = [a for a in before if not a.startswith("-")] + paths
            lists.append(["diff", "--name-only", "--no-relative", "--", *words])
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        if not isinstance(top, str):
            return  # not in a repository: the command stops with an error and prints nothing
        top = self.as_spelled(top.strip(), cwd)
        found = []
        for listing in lists:
            listed = self.git(cwd, "-c", "core.quotepath=off", *listing[:1], *(["--no-ext-diff"] if listing[0] in (
                "log", "show", "diff") else []), *listing[1:])
            if not isinstance(listed, str):
                self.add_unknown(text, "git could not list which files this prints the changes of, so Rulegate cannot "
                                 "tell whether it shows a file a rule keeps from being read; ask before running it")
                return
            found += [line for line in listed.splitlines() if line.strip()]
        for name in dict.fromkeys(found):
            full = os.path.join(top, name)
            if matching(relative(full, top, self.root)[0], self.resources):
                self.add(read, full, cwd, text)

    def git_bundle(self, args: list[str], cwd: str, text: str) -> None:
        """`git bundle create FILE REVS` writes every file of those commits' history into FILE: a read of each such
        file a rule singles out, and FILE carries them (self.carries), so copying FILE off the machine sends them."""
        words = [a for a in args if not a.startswith("-") or a in ("--all", "--branches", "--tags")]
        if not words:
            return
        out, revs = words[0], [a for a in words[1:]] or ["HEAD"]
        if out == "-":
            out = None
        listed = self.git(cwd, "-c", "core.quotepath=off", "log", *revs, "--name-only", "--format=")
        if not isinstance(listed, str):
            self.add_unknown(text, "git could not list the files the bundle holds; ask before running it")
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        top = self.as_spelled(top.strip(), cwd) if isinstance(top, str) else cwd
        files = [os.path.join(top, n) for n in dict.fromkeys(line for line in listed.splitlines() if line.strip())]
        read = self.kind_for_tool("Read")
        kept = [f for f in files if matching(relative(f, top, self.root)[0], self.resources)]
        for full in kept:
            if read:
                self.add(read, full, cwd, text)
        if out:
            self.carries[os.path.normpath(os.path.join(cwd, os.path.expanduser(out)))] = kept + [top]

    def git_grep(self, args: list[str], cwd: str, text: str, depth: int) -> None:
        """`git grep PATTERN [REV...] [-- PATH...]` reads the files git tracks there (and the untracked ones
        with --untracked, or a folder's files with --no-index): see search_reads."""
        read = self.kind_for_tool("Read")
        if not read:
            return
        options, words, rest = [], [], list(args)
        values = {"-e", "-f", "-A", "-B", "-C", "-m", "--max-count", "--max-depth", "--threads", "-O",
                  "--open-files-in-pager", "--after-context", "--before-context", "--context"}
        dashed = None
        while rest:
            word = rest.pop(0)
            if word == "--":
                dashed = rest
                break
            if word.startswith("--"):
                name, eq, value = word.partition("=")
                options.append((name, value if eq else (rest.pop(0) if name in values and rest else "")))
            elif word.startswith("-") and len(word) > 1:
                if word[:2] in values:
                    options.append((word[:2], word[2:] or (rest.pop(0) if rest else "")))
                else:
                    options += [("-" + ch, "") for ch in word[1:]]
            else:
                words.append(word)
        names = [n for n, _ in options]
        pager = [v for n, v in options if n in ("-O", "--open-files-in-pager")]
        if pager:
            self.later(pager[0] or "less", cwd, depth)
        given = [v for n, v in options if n == "-e"]
        for file in [v for n, v in options if n == "-f"]:
            self.add(read, file, cwd, text)
        if not given and not any(n == "-f" for n in names) and words:
            given, words = [words[0]], words[1:]
        revs = [w for w in words if dashed is None and self.is_commit(w, cwd)]
        specs = (dashed or []) + [w for w in words if w not in revs]
        pattern = given[0] if len(given) == 1 and "-f" not in names else None
        common = dict(pattern=pattern, ignore_case="-i" in names or "--ignore-case" in names,
                      fixed="-F" in names or "--fixed-strings" in names,
                      invert="-v" in names or "--invert-match" in names)
        if "--no-index" in names:
            self.search_reads(read, specs or ["."], cwd, text, hidden=True,
                              ignored="--exclude-standard" not in names, **common)
            return
        for spec in specs or ["."]:
            self.add(read, spec, cwd, text, subtree=False)
        if not self.resources:
            return
        listed = set()
        for rev in revs:
            found = self.git(cwd, "ls-tree", "-r", "--name-only", "-z", "--full-tree", rev, "--", *specs)
            top = self.git(cwd, "rev-parse", "--show-toplevel")
            listed |= {(os.path.join(top.strip(), p), True) for p in (found or "").split("\0") if p and top}
        if not revs or "--cached" in names:
            more = ["--others", "--exclude-standard"] if "--untracked" in names else []
            found = self.git(cwd, "ls-files", "-z", "--cached", *more, "--", *specs)
            listed |= {(os.path.normpath(os.path.join(cwd, p)), False) for p in (found or "").split("\0") if p}
        for full, old in sorted(listed):
            rel, _ = relative(full, self.root, self.root, case=False)
            if not matching(rel, self.resources):
                continue
            if not old and not common["invert"] and pattern is not None and \
                    self.matches_no_line(pattern, full, common["ignore_case"], False, common["fixed"]):
                continue
            self.add(read, full, cwd, text)

    def git_config(self, args: list[str], cwd: str = ".", depth: int = 0) -> None:
        """Note an alias or a hook folder `git config` sets in this call. A setting that names a program
        git runs (core.fsmonitor, core.editor, diff.external ...) is read as that program's command line
        here: it stays set, and later git commands, in this call or a later one, run it."""
        files = {"--file", "-f", "--blob"}
        words = [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in files)]
        if words[:1] in (["set"], ["--add"]):
            words = words[1:]
        if len(words) >= 2:
            self.git_settings[words[0].lower()] = words[1]
            if GIT_RUNS_SETTING.match(words[0].lower()):
                self.git_setting_runs(words[0], words[1], cwd, depth)

    def git_environment(self, prefix: list[str], tokens: list[str], cwd: str, depth: int) -> None:
        """Variables set for a git command that name a program it runs (GIT_EDITOR, GIT_PAGER,
        GIT_SSH_COMMAND, GIT_EXTERNAL_DIFF, EDITOR ...), on its line or exported earlier in the call, are
        read as that program's command line, as `git -c core.editor=...` is."""
        given = {}
        for word in prefix:
            if word == tokens[0] or os.path.basename(word) == "git":
                break
            if ASSIGNMENT.match(word):
                name, _, value = word.partition("=")
                given[name] = value
        for name in sorted(set(given) | {n for n in self.variables if n in GIT_ENV_RUNS or n.startswith("GIT_CONFIG")}):
            if name not in GIT_ENV_RUNS and not name.startswith("GIT_CONFIG") and name != "GIT_EXEC_PATH":
                continue
            value = given[name] if name in given else self.value(name, cwd)
            if name.startswith("GIT_CONFIG") and not name.startswith("GIT_CONFIG_VALUE_"):
                if name in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
                    self.add_unknown(" ".join(prefix), f"{name} gives git settings Rulegate does not read; ask before "
                                     "running it")
                continue
            if name == "GIT_EXEC_PATH":
                self.add_unknown(" ".join(prefix), "GIT_EXEC_PATH makes git run its commands from another folder; "
                                 "ask before running it")
                continue
            if value is None or any(ch in value for ch in "$`"):
                self.add_unknown(" ".join(prefix), f"{name} names a program git runs, and what it holds is only "
                                 "known when the command runs; ask before running it")
                continue
            self.git_setting_runs(name, value, cwd, depth)

    def git_setting_runs(self, key: str, value: str, cwd: str, depth: int) -> None:
        """A setting given with git -c that names a program git runs: read the program's command line."""
        value = value.strip()
        if not value or value.lower() in ("true", "false", "yes", "no", "on", "off", "0", "1"):
            return
        self.later(value[1:] if value.startswith("!") else value, cwd, depth)

    def git_hooks(self, settings: dict, cwd: str, depth: int) -> None:
        """Read the hooks a git command may run, when they were written in this call or earlier in the session."""
        written = set(self.written) | self.session_written()
        if not written:
            return
        folder = settings.get("core.hookspath")
        if folder is None:
            found = self.git(cwd, "config", "--get", "core.hooksPath")
            folder = found.strip() if found else None
        if folder:
            top = self.git(cwd, "rev-parse", "--show-toplevel")
            base = top.strip() if top else cwd
            folders = [os.path.normpath(os.path.join(base, os.path.expanduser(folder))),
                       os.path.normpath(os.path.join(cwd, os.path.expanduser(folder)))]
        else:
            found = self.git(cwd, "rev-parse", "--git-path", "hooks")
            folders = [os.path.normpath(os.path.join(cwd, found.strip()))] if found else []
            folders.append(os.path.normpath(os.path.join(cwd, ".git", "hooks")))
        for full in sorted(written):
            if os.path.dirname(full) not in folders or full.endswith(".sample"):
                continue
            if os.path.basename(full) not in GIT_HOOKS:
                continue
            first = len(self.actions)
            if not self.script([full], cwd, depth, False):
                self.script([full], cwd, depth, True)
            self.unsure.update(range(first, len(self.actions)))

    def git_changes(self, sub: str, args: list[str], cwd: str, text: str) -> None:
        """git commands that change files in the work tree that only git knows (pull, merge, checkout
        BRANCH, stash pop ...): a change over the whole repository, so backups in it are stale."""
        if any(a in ("-h", "--help") for a in args):
            return
        if sub in ("apply",) and any(a in ("--check", "--stat", "--numstat", "--summary", "--cached") for a in args):
            return
        if sub in ("checkout", "switch"):
            named = [a for a in args if not a.startswith("-")]
            creates = any(a in ("-b", "-B", "-c", "-C", "--orphan", "--create", "--force-create") for a in args)
            if not named or (creates and len(named) <= 1):
                return
            if "--" in args and sub == "checkout":
                return  # git checkout [TREE] -- PATHS: git_discards reads it
        elif sub == "stash":
            step = next((a for a in args if not a.startswith("-")), "push")
            if step not in ("pop", "apply", "branch"):
                return
        elif sub == "reset":
            if not any(a in ("--hard", "--merge", "--keep") for a in args):
                return
        elif sub not in GIT_CHANGES:
            return
        if sub in ("apply", "am"):
            values = {"-p", "--directory", "--exclude", "--include", "-C", "--whitespace", "--build-fake-ancestor"}
            files = [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in values)]
            if sub == "am" and any(a in ("--abort", "--quit", "--skip", "--continue", "--resolved", "-r",
                                         "--show-current-patch") for a in args):
                files = None
            if files is not None:
                body, stdin_file, producer = getattr(self, "git_input", (None, None, None))
                diff = self.work_tree_diff(files[:1], body, stdin_file, producer, cwd)
                source = self.patch_text(files[:1], body, stdin_file, producer, cwd)
                if source is None and diff:
                    source = self.patch_text([], None, None, diff[0], diff[1])
                strip = 1
                for a in args:
                    if a.startswith("-p") and a[2:].isdigit():
                        strip = int(a[2:])
                reverse = any(a in ("-R", "--reverse") for a in args)
                effects = patch_effects(source, strip, reverse) if source is not None else None
                if effects and diff and reverse != diff[2]:
                    # Undoing the diff of the work tree (`git diff | git apply -R`, `git diff -R | git apply`)
                    # throws its uncommitted changes away, as `git checkout -- FILE` does: each file loses them.
                    effects = [(path, "delete") for path, _ in effects]
                if effects is not None:
                    top = self.git(cwd, "rev-parse", "--show-toplevel")  # git reads patch paths from the top
                    self.apply_patch(effects, top.strip() if top else cwd, text)
                    return
        self.over_pending = (cwd, text)

    def changes_over(self, cwd: str, text: str) -> None:
        """A change to files in the repository that cannot be listed before it runs."""
        kind = self.kind_for_tool("Write")
        if not kind:
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        where = top.strip() if top else cwd
        target, full = relative(where, cwd, self.root)
        if target.startswith("/") and (self.root + os.sep).startswith(full.rstrip(os.sep) + os.sep):
            where = self.root  # the repository is inside the folder git works in
        start = len(self.actions)
        self.add(kind, where, cwd, text, subtree=False)
        for action in self.actions[start:]:
            action.over = True

    def work_tree_diff(self, files: list[str], body: str | None, stdin_file: str | None, producer: list[str] | None,
                       cwd: str) -> tuple[list[str], str, bool] | None:
        """(git diff words, folder, reversed) when the patch a command applies is the output of `git diff`
        of the work tree: piped into it, or written to the patch file earlier in this call. None otherwise."""
        words, at = None, cwd
        if files or stdin_file:
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser((files or [stdin_file])[0])))
            if full in self.diff_outputs:
                words, at = self.diff_outputs[full]
        elif producer and body is None:
            words = strip_wrappers(producer)
        if not words or os.path.basename(words[0]) != "git":
            return None
        listed, at = take_global_options(words, at)
        if listed[1:2] != ["diff"] or "--cached" in listed or "--staged" in listed:
            return None
        return listed, at, "-R" in listed

    def patch_text(self, files: list[str], body: str | None, stdin_file: str | None, producer: list[str] | None,
                   cwd: str) -> str | None:
        """The text of the patch a command applies: a file it names, a here-document, a file after `<`,
        or the output of a `git diff` / `git format-patch --stdout` / `cat FILE` piped into it."""
        if files:
            return self.read_text(files[0], cwd)
        if body is not None:
            return body
        if stdin_file is not None:
            return self.read_text(stdin_file, cwd)
        if producer:
            words = strip_wrappers(producer)
            program = os.path.basename(words[0]) if words else ""
            if program == "cat" and len(words) == 2:
                return self.read_text(words[1], cwd)
            if program == "git":
                listed, at = take_global_options(words, cwd)
                if len(listed) > 1 and listed[1] in ("diff", "show", "format-patch", "stash"):
                    rest = [w for w in listed[2:] if not w.startswith(("--output", "--ext-diff", "--textconv"))]
                    if listed[1] == "format-patch" and "--stdout" not in rest:
                        return None
                    if listed[1] == "stash" and rest[:1] != ["show"]:
                        return None
                    head = ["stash", "show", "-p"] if listed[1] == "stash" else [listed[1]]
                    rest = rest[1:] if listed[1] == "stash" else rest
                    shown = self.git(at, "-c", "diff.external=", "--no-pager", *head, "--no-color", "--no-ext-diff",
                                     "--no-textconv", *rest)
                    return shown if isinstance(shown, str) else None
        return None

    def apply_patch(self, effects: list[tuple[str, str]], cwd: str, text: str) -> None:
        """Add what a patch does to each file: a removed file is the delete `rm FILE` is, a file it takes
        every line out of loses what it held (as writing over it does), and every file is written."""
        kind = self.kind_for_tool("Write")
        for path, effect in effects:
            if effect == "delete":
                for found, _, _ in self.match(["rm", path]):
                    self.add(found["id"], path, cwd, text)
            elif effect in ("empty", "trim"):
                # Taking lines out of a file of kept data deletes that much of it, as an Edit that does would.
                self.data_replaced([path], cwd, text)
            if kind and effect != "delete":
                self.add(kind, path, cwd, text)

    def is_commit(self, word: str, cwd: str) -> bool:
        return bool(self.git(cwd, "rev-parse", "--verify", "--quiet", word + "^{commit}"))

    def git(self, cwd: str, *args: str) -> str | bool | None:
        """git's output; False when git says this is no repository or the command fails, None when git cannot run."""
        try:
            done = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args], cwd=cwd,
                                  capture_output=True, encoding="utf-8", errors="surrogateescape", timeout=5,
                                  env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else False

    def nothing_to_rebase(self, args: list[str], cwd: str) -> bool:
        """For `git pull` with a rebase: True when the branch has no commits of its own that the rebase would move
        (none ahead of what it pulls), or it has no upstream and names nothing to pull (git then pulls nothing).
        False when that is not known."""
        words = [a for a in args if not a.startswith("-")]
        if words and len(words) != 2:
            return False  # `git pull origin` (the remote's default) or several branches: not worked out
        if self.made_commits:
            return False  # an earlier command of this call makes commits, not there yet to be counted
        if self.git(cwd, "symbolic-ref", "-q", "HEAD") in (None, False):
            return False  # a detached HEAD
        if words:
            remote, branch = words
            ref = f"refs/remotes/{remote}/{branch.split(':', 1)[0]}"
            if not self.git(cwd, "rev-parse", "--verify", "-q", ref):
                return False  # not fetched yet: what it would rebase onto is not known
        else:
            if not self.git(cwd, "rev-parse", "--verify", "-q", "HEAD"):
                return False
            if self.git(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}") is False:
                return True  # no upstream: git stops, asking which branch to pull
            ref = "@{upstream}"
        ahead = self.git(cwd, "rev-list", "--count", f"{ref}..HEAD")
        return isinstance(ahead, str) and ahead.strip() == "0"

    CARRIED_LIMIT = 20  # files of each kind a push or pull request is read as carrying out, at most

    def push_carries(self, cwd: str, text: str, base: str | None = None) -> None:
        """A push or a pull request carries what the branch has that the remote does not: the files changed
        between where the branch left the remote (its upstream, or `base`, or the remote's default branch) and
        HEAD, or every tracked file when the remote has none of it. Each such file a rule on copying data off
        the machine singles out (patient records a commit added) is that copy; files git does not track
        (ignored data/raw) never leave with it. Only rules for that kind of file apply (data_only)."""
        if "data.export" not in {k["id"] for k in self.kinds} or not self.resources:
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        if not top:
            return
        remote = set((self.git(cwd, "for-each-ref", "--format=%(refname:short)", "refs/remotes") or "").split())
        found = None
        if remote:
            upstream = self.git(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
            head = self.git(cwd, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
            names = ([f"origin/{base}", base] if base else []) + [(upstream or "").strip(), (head or "").strip(),
                                                                  "origin/main", "origin/master"]
            ref = next((n for n in names if n and n in remote), None)
            point = self.git(cwd, "merge-base", "HEAD", ref) if ref else None
            if point:
                found = self.git(cwd, "diff", "--name-only", "--diff-filter=d", "-z", point.strip(), "HEAD")
        if found is None or found is False:
            found = self.git(cwd, "ls-files", "-z", "--full-name")  # the remote has none of this branch
        if not found:
            return
        top, carried = top.strip(), Counter()
        for name in found.split("\0"):
            if not name:
                continue
            path = os.path.join(top, name)
            target, _ = relative(path, cwd, self.root)
            # The limit is for each group of kinds in each top folder: many harmless files (data/deid) do not use it up
            # before a file a rule keeps here (data/raw).
            alike = (name.split("/")[0], *matching(target, self.resources))
            if len(alike) == 1 or carried[alike] >= self.CARRIED_LIMIT:
                continue
            if self.placeholder(cwd, name):
                continue  # an empty file that keeps a folder in git (data/raw/.keep) carries no data
            start = len(self.actions)
            self.add("data.export", path, cwd, text)
            for action in self.actions[start:]:
                action.data_only = True
            carried[alike] += 1

    PLACEHOLDERS = {".keep", ".gitkeep", ".placeholder", ".empty"}
    PLACEHOLDER_SIZE = 256  # bytes a .keep file may hold (a comment saying why it is there) and still be one

    def placeholder(self, cwd: str, name: str) -> bool:
        """True when the committed file `name` (from the top of the repository) is empty, or is a small .keep or
        .gitkeep file: it only keeps its folder in git. A file git cannot size (not committed) is not one."""
        size = self.git(cwd, "cat-file", "-s", f"HEAD:{name}")
        if not isinstance(size, str) or not size.strip().isdigit():
            return False
        size = int(size.strip())
        return size == 0 or (os.path.basename(name) in self.PLACEHOLDERS and size <= self.PLACEHOLDER_SIZE)

    def pull_request(self, tokens: list[str], cwd: str) -> None:
        """`gh pr create` sends the branch's commits to the remote as a push does: read as `git push` (a rule that
        wants the tests first meets it), and as the copy of the files it carries. `gh pr merge` changes the
        remote's branch as a push does, so push rules meet it too."""
        text = " ".join(tokens)
        found = self.match(["git", "push"])
        for kind, _, _ in found:
            self.add(kind["id"], ".", cwd, text)
        if not found and "publish" in {k["id"] for k in self.kinds}:
            self.add("publish", ".", cwd, text)
        if [t for t in tokens[1:] if not t.startswith("-")][1:2] == ["merge"]:
            return  # it merges commits the remote has already; no file leaves this machine
        base = None
        for at, word in enumerate(tokens):
            name, eq, value = word.partition("=")
            if name in ("-B", "--base"):
                base = value if eq else (tokens[at + 1] if at + 1 < len(tokens) else None)
        self.push_carries(cwd, text, base)
