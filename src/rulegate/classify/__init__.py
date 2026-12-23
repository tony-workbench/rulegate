"""Turn a tool call into the actions it would perform.

Which commands and tools perform which kind of action, and which paths are
which kind of file, is data in the graph (ActionKind.commands, ActionKind.tools,
ResourceKind.globs). This package only knows shell syntax and the argument syntax
of a few general tools (cd, sudo, env, bash -c, xargs, find, git -C, and the
programs that empty or replace a file), so that it can tell what a command touches.

classifier.py reads one call. Classifier is put together from the classes in shell, effects, scripting, data,
commands, runners, git and recording; they share its state through self. paths, programs, syntax, code, rewrites
and tools hold the tables and plain functions those classes use, and none of them imports a class.
"""

from .actions import Action
from .classifier import Classifier, classify
from .paths import disk_case, matching, relative, scratch_path
from .programs import argv_matches, module_program, strip_wrappers, unwrap
from .syntax import split_commands, substitute_known
from .tools import export_destinations, export_sources

__all__ = [
    "Action", "Classifier", "argv_matches", "classify", "disk_case", "export_destinations", "export_sources",
    "matching", "module_program", "relative", "scratch_path", "split_commands", "strip_wrappers", "substitute_known",
    "unwrap",
]
