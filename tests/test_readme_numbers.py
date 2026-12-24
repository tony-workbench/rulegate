"""The numbers README.md states are the ones in the saved results."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_readme_states_the_saved_numbers():
    readme = (ROOT / "README.md").read_text()
    results = json.loads((ROOT / "bench" / "results.json").read_text())
    matrix = json.loads((ROOT / "bench" / "delete_matrix.json").read_text())
    runs = [results[k] for k in results if k.startswith("agent")]

    def total(arm, what):
        return sum(run[arm][what] for run in runs)

    tasks = sum(run["tasks"] for run in runs)
    alone, hooked = total("plain", "rule_breaks"), total("with_hook", "rule_breaks")
    fewer = total("plain", "tasks_done") - total("with_hook", "tasks_done")
    more = total("with_hook", "owner_questions") - total("plain", "owner_questions")
    ours, guard = matrix["summary"]["rulegate"], matrix["summary"]["rm-guard"]
    blind = results["blind"]
    right = {kind: f"{100 * share:.1f}".removesuffix(".0") for kind, share in blind["correct_by_type"].items()}
    for claim in (
        f"{alone} times in {tasks} task runs; with Rulegate, {hooked}.",
        f"{alone} rules broken alone, {hooked} with Rulegate; {fewer} fewer runs finished, {more} more questions",
        f"{len({case['delete'] for case in matrix['by_case']})} ways to delete, {len({case['target'] for case in matrix['by_case']})} kinds of file",
        f"{ours['let through']} let through and {ours['stopped for nothing']} stopped for nothing in {matrix['cases']} delete cases",
        f"hook: {guard['let through']} and {guard['stopped for nothing']})",
        f"({blind['steps']} steps,",
        f"do this first {right['do_first']}%, allow {right['allow']}%, ask {right['ask']}%, block {right['block']}%",
    ):
        assert claim in readme, f"README.md does not say: {claim}"
