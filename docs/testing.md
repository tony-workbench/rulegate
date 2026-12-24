# Checks beyond pytest

The steps that need a model key ([which ones](guide.md#api-key-and-model)) run from one script on a Mac that has it, `scripts/run_on_mac.sh`.

- `bash scripts/run_on_mac.sh --dry-run` runs every step with no key, using a fake model that also gives the failures a real service gives (a reply refused, cut off, empty or not JSON, a rate limit, a server error, a dropped connection), stand-ins that fail where macOS tools differ from GNU ones, and a stand-in for Claude Code. It commits only in the working copy and pushes nothing. What it records is labelled `fake-dry-run`, and `scripts/score.py` does not count it.
- `bash scripts/rehearse.sh` rehearses in the cloud what went wrong on the Mac before: a run resumed with `--from 5` after local commits and a prompt change (the script folds the commits back in, finds the stale step and starts there), a test that fails in step 8 (step 9 then clones nothing), an agent that runs the tests before its first commit (the check names that as the cause), and the whole test suite on a disk that ignores case, as macOS's does.
- `bash scripts/preflight_mac.sh`, on that Mac, tries once, small and for real, each part the rehearsal can only stand in for: one model call, a three-second clip from macOS `say` transcribed back, the tests on that disk, a headless Claude Code session under the hook, and headless Chromium. It changes no file in git.
- `scripts/fresh_clone_check.sh` clones the repository into a temporary folder, makes a new environment and runs every command in README.md, docs/guide.md and START_HERE.md with no key set. With `FRESH_CLONE_SKIP_PYTEST=1` it leaves out the guide's `pytest`, for CI, where the tests have their own jobs.

## Running the tests in parts

`pytest --shard 2/4` runs the second of four equal parts of the tests; the four parts together are the whole suite, so they can run side by side:

```sh
pytest -q --shard 1/4
```

CI (`.github/workflows/check.yml`) runs each part as its own job, for Python 3.11 and 3.15 (the oldest and the newest it runs on), beside six more jobs: the linters (`ruff check .` and `shellcheck -S warning scripts/*.sh`), the delete test with its committed table (`python -m bench.delete_matrix`), the README's commands from a fresh clone, the agent bench replayed from its recordings, the plain-Python oracle (`python scripts/oracle.py`), and this repository's own rule set through the action. A newer push to the same branch stops the run still going. The test parts leave out `test_the_matrix_lets_nothing_through`, which runs the same delete test the delete-test job runs. When a job fails, "Re-run failed jobs" on the run's page runs only that job again.

## Demo video

The video is recorded from the browser demo page, not from a terminal: a headless Chromium plays the page's tour, then opens one sample, its Cypher, Neo4j, the four ways in and the delete test, while Chrome's screencast saves each frame, with subtitles in a band below the page. It needs `ffmpeg`.

```sh-video
python scripts/make_video.py --check
```

That writes `video/rulegate-demo.mp4`, prints when each scene starts, and keeps the narration beside it in `video/rulegate-demo.narration.txt`.

Then, with a key, hear it back: the model transcribes the audio and the script compares it with the narration.

```sh-key
python scripts/check_narration.py
```

The listening check needs `ffmpeg` too. Each line plays its narration clip from `web/voice/` (the tour's seven lines, in the repository) or `video/voice/` (the rest, recorded by `scripts/voice.py` and kept only on the machine that recorded them); in a fresh clone the rest have no clip. A line with no clip is recorded when `ELEVENLABS_API_KEY` is set, else spoken by macOS `say` (`RULEGATE_VOICE`, default Samantha), else the video is silent. The script stops with an error if the video runs past two minutes.

