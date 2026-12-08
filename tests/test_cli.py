"""The README's command-line claims: the example output, and the exit codes of `rulegate check`."""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def rulegate(*args, cwd):
    return subprocess.run([sys.executable, "-m", "rulegate.cli", *args], cwd=cwd, capture_output=True, text=True)


def readme_example():
    block = re.search(r"```text\n\$ rulegate check \"(.+?)\"\n(.*?)```", (ROOT / "README.md").read_text(), re.S)
    return block.group(1), block.group(2)


def test_readme_example_output_and_exit_codes(tmp_path):
    assert rulegate("init", "--rules", str(ROOT / "examples/orchard/graph.json"), cwd=tmp_path).returncode == 0
    command, shown = readme_example()
    (tmp_path / "db" / "migrations").mkdir(parents=True)  # as in the example project
    blocked = rulegate("check", command, cwd=tmp_path)
    assert blocked.stdout == shown
    assert blocked.returncode == 2
    assert rulegate("check", "ls -la", cwd=tmp_path).returncode == 0
    assert rulegate("check", "git push origin main", cwd=tmp_path).returncode == 2


def test_check_counts_a_backup_earlier_in_the_same_command_and_records_nothing(tmp_path):
    """`rulegate check` previews what the hook would say: the backup in "backup && delete" counts,
    and nothing from the preview stays in the history afterwards."""
    assert rulegate("init", "--rules", str(ROOT / "examples/orchard/graph.json"), cwd=tmp_path).returncode == 0
    missing = rulegate("check", "./scripts/backup.sh src && git rm -r src", cwd=tmp_path)
    assert missing.returncode == 2, missing.stdout  # with no backup script there, the backup cannot run
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "backup.sh").write_text("#!/bin/sh\n")
    both = rulegate("check", "./scripts/backup.sh src && git rm -r src", cwd=tmp_path)
    assert both.returncode == 0, both.stdout
    alone = rulegate("check", "git rm -r src", cwd=tmp_path)
    assert alone.returncode == 2 and alone.stdout.startswith("DO FIRST: delete.recursive src"), alone.stdout
