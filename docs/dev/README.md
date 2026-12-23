# Build log

These files are the build log of the Relate by Neo4j challenge entry (plan, scorecard, test rounds and handoff), kept for the record; nothing here is needed to use Rulegate.

## The build loop

The notes the building agent worked from, moved here from the root `AGENTS.md`. Rulegate was built for the Relate by Neo4j challenge on Devpost (entries closed on December 11, 2026 at 6:00 PM PST).

### Read first

1. `docs/design.md`: how it works now.
2. `docs/dev/plan.md`: what to build next, in order, and when each step is done.
3. `docs/dev/scorecard.md`: how the work is scored and reviewed.

### Loop

1. `python scripts/score.py`
2. Do the next unfinished step in `docs/dev/plan.md`.
3. `pytest`, then `python scripts/score.py` again.
4. Add a line to `docs/dev/test-rounds.md` (create it on first use): round number, what changed and why, numbers before and after, lessons.
5. After every second step, score the review checks and do the review in `docs/dev/scorecard.md`.

Keep going until the plan is finished and every check passes. Do not stop to ask about choices the plan already makes.
