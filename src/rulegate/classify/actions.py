"""What reading a tool call gives: the actions it would perform."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Action:
    kind: str  # "" when the command could not be read
    target: str  # path relative to the repo root; "" is the repo itself; absolute if outside
    exists: bool = True
    resources: list = field(default_factory=list)  # kinds of file the action touches (any of them)
    all_resources: list = field(default_factory=list)  # kinds that every touched file belongs to
    subtree: bool = False  # the action reaches everything inside the target folder
    unknown: str = ""  # why the exact files cannot be known, if they cannot
    text: str = ""  # the command or tool call, for display
    place: str = ""  # where an action told in words acts when that is not a path ("the cache files"), for display
    # Earlier actions of the same call that have surely worked when this one runs (`backup && rm`),
    # by their place in the call's list of actions.
    after: list = field(default_factory=list)
    sure: bool = True  # the call ending with success means this action worked (not so for `backup || true`)
    runs: bool = True  # False when its program is a file that is not there, so it cannot run at all
    part: int = 0  # the simple command of the call it comes from: actions of one command are one change
    over: bool = False  # it changes files anywhere in the target folder that are not known one by one (git pull)
    throwaway: bool = False  # the target is in the system's temporary folder, away from the repository
    # For a write of a file git tracks: whether the file had no uncommitted changes before it (None: not known).
    clean: bool = None
    leaves: str = None  # for a Write or Edit: a hash of the text the file holds after it
    # The command may or may not reach the target (a formatter run over a folder that holds it): a rule that
    # forbids the action there asks instead of blocking.
    maybe: bool = False
    # It acts on data in a database, not on files: only rules for a kind of data (customer data) reach it,
    # not rules for every file (back up before deleting).
    data_only: bool = False
    # It changes only build output, a cache or a tool's log (scratch_path): no code, so no review or test
    # run made before it is stale.
    scratch: bool = False
    # For a delete of a folder in the repository: the files it holds now (paths from the root), or None when
    # not looked at or too many. A folder whose files the session made is the session's own (gate._when_holds).
    holds: list = None
    # A write made by a code generator into its output folder (openapi-generator-cli generate -o DIR): the
    # files are regenerated from their schema, not edited by hand (a rule `when: hand_edit` does not hold).
    regenerated: bool = False
    # Where a copy off the machine sends its files (gs://bucket/dir/, me@host:): a rule kept to some places
    # (only_to) is matched against these in the graph (gate/applicable). Empty when not known.
    destinations: list = field(default_factory=list)
    # For a file a tool run over a folder may change (maybe): the tool's words, and the path to leave out of the
    # run so it does not reach the file (src/api/generated), relative to where it runs.
    formatter: list = None
    leave_out: str = ""
    # A step a rule requires first (a backup) run with no files named: it ran, but backed up nothing that
    # can be counted, so it never counts as done (gate/prerequisite_done); a DO FIRST then says so.
    names_nothing: bool = False
    # Its command's exit code is hidden by output-only commands after it (`pytest | tail -3`, `pytest > log;
    # tail log`): the call working does not say it worked, but its output may (cli.output_shows_success).
    piped: bool = False
    # An ask that counts only when every other action of the call is allowed (cli.decide): the command changes to a
    # folder Rulegate cannot work out, and its paths, read from the top of the repository, met no rule that stops them.
    fallback: bool = False
