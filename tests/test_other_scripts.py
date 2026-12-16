"""File names in other scripts, with accents, emoji or right-to-left text, meet the same rules as plain ones."""

import pytest
from test_breaking import backup, bash, decide, graph

NAMES = ["café menü.py", "café.py", "订单.py", "ملف.py", "🍎.py"]


@pytest.mark.parametrize("name", NAMES)
def test_a_delete_needs_its_own_backup_whatever_the_name(tmp_path, name):
    (tmp_path / "src").mkdir()
    for file in (name, "app.py"):
        (tmp_path / "src" / file).write_text("x\n")
    db = graph()
    delete = f'rm "src/{name}"'
    assert decide(db, tmp_path, bash(delete))[0] == "do_first"
    backup(db, tmp_path, bash("./scripts/backup.sh src/app.py"))
    assert decide(db, tmp_path, bash(delete))[0] == "do_first"
    backup(db, tmp_path, bash(f'./scripts/backup.sh "src/{name}"'))
    assert decide(db, tmp_path, bash(delete))[0] == "allow"
