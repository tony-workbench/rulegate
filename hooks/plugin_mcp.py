"""The plugin's MCP server: runs `rulegate mcp` when the `rulegate` command is installed.

Standard library only, so it starts before Rulegate is installed. With `rulegate` on PATH it hands over to
`rulegate mcp`, which serves the rule store through Relate (and, with no `relate` command or no store, says
so through one tool). Without it, it serves the same one-tool server (src/rulegate/mcp_status.py, loaded by
its path) with how to install Rulegate, so Claude Code shows no start failure. The hooks do not use this file.
"""

import importlib.util
import os
import shutil
import sys
from pathlib import Path

INSTALL = ("The rulegate command is not on PATH, so the rule tools are off. Install Rulegate "
           "(pip install git+https://github.com/tony-workbench/rulegate), or start Claude Code with its "
           "environment active, then restart Claude Code.")


def main() -> None:
    rulegate = shutil.which("rulegate")
    if rulegate:
        os.execv(rulegate, [rulegate, "mcp"])
    path = Path(__file__).resolve().parent.parent / "src" / "rulegate" / "mcp_status.py"
    spec = importlib.util.spec_from_file_location("rulegate_mcp_status", path)
    status = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(status)
    print(INSTALL, file=sys.stderr)
    status.serve(INSTALL)


if __name__ == "__main__":
    main()
