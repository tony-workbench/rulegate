"""The video script's pieces that run without a browser: the result line, the encoder, the narration check."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import check_narration  # noqa: E402
import make_video  # noqa: E402

ROOT = Path(__file__).parent.parent


def test_the_last_line_counts_the_actions_in_the_result_table():
    rows, agents, line, _ = make_video.results()
    blind = json.loads((ROOT / "bench" / "results.json").read_text())["blind"]
    assert sum(count for _, count, _ in rows) == sum(blind["actions_by_type"].values())
    assert f"{sum(blind['actions_by_type'].values())} checked actions" in line


def test_the_last_line_claims_the_hook_helped_only_when_the_table_shows_it():
    rows, agents, line, _ = make_video.results()
    helped = any(hooked < plain for _, plain, hooked, _, _ in agents)
    assert ("with the hook" in line) == helped


def test_the_last_line_counts_rules_in_plain_english():
    assert make_video.rules(1) == "1 rule" and make_video.rules(0) == "0 rules" and make_video.rules(3) == "3 rules"
    rows, agents, line, _ = make_video.results()
    assert " 1 rules " not in line and " 0 with the hook" not in line


def test_the_narration_file_holds_each_line_and_its_start(tmp_path):
    make_video.write_narration(tmp_path / "v.mp4", ["First line.", "Second, 100% right."], [0.4, 8.25])
    assert (tmp_path / "v.narration.txt").read_text() == "0.4\tFirst line.\n8.2\tSecond, 100% right.\n"


def test_the_narration_check_counts_words_heard_in_order():
    lines = ["Rulegate blocks it.", "Every type was 100% right."]
    assert check_narration.compare(lines, "Rulegate blocks it. Every type was 100 percent right.")[0] == 1.0
    share, missing = check_narration.compare(lines, "Rule gate blocks it. Every type was right.")
    assert share < 0.95 and "100" in missing and "rulegate" not in missing
    said = [make_video.spoken(line) for line in ["Rulegate stops rm -rf src, git rm and app.py over MCP."]]
    assert check_narration.compare(["Rulegate stops rm -rf src, git rm and app.py over MCP."], said[0])[0] == 1.0
    assert check_narration.compare(["Rulegate blocks it."], "Rules gate blocks it.")[0] < 1.0


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
def test_the_encoder_lays_each_spoken_line_at_its_scene_start(tmp_path):
    def ff(*args):
        subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)

    listing = []
    for n, color in enumerate(["red", "blue"]):
        ff("-f", "lavfi", "-i", f"color={color}:s=320x180", "-frames:v", "1", str(tmp_path / f"f{n}.jpg"))
        listing += [f"file '{tmp_path / f'f{n}.jpg'}'", "duration 1.5"]
    listing.append(f"file '{tmp_path / 'f1.jpg'}'")
    (tmp_path / "frames.txt").write_text("\n".join(listing) + "\n")
    audio = []
    for n in range(2):
        audio.append(tmp_path / f"line{n}.aiff")
        ff("-f", "lavfi", "-i", "sine=frequency=440:duration=0.5", str(audio[-1]))
    out = tmp_path / "out.mp4"
    subprocess.run(make_video.encode_command(tmp_path / "frames.txt", audio, [0.0, 1.5], out), check=True)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(out)],
                           capture_output=True, text=True, check=True)
    assert sorted(probe.stdout.split()) == ["audio", "video"]


def test_no_date_is_left_on_screen():
    shown = make_video.undated({"created": "2026-09-15", "because_of": ["2026-09-14 An export was deleted."],
                                "text": "Never delete order data."})
    assert shown == {"because_of": ["An export was deleted."], "text": "Never delete order data."}
    rows, agents, line, model = make_video.results()
    assert not make_video.DATE.search(make_video.table_html(rows, agents, model) + line)


@pytest.mark.skipif(not shutil.which("relate"), reason="needs the relate command")
def test_the_four_ways_panel_is_real_output_with_no_dates():
    cli_out, hook_out, mcp_out = make_video.four_ways()
    # The video's one story: a delete with no backup is held until the backup is made, in all three ways in.
    assert "DO FIRST" in cli_out and '"permissionDecision": "deny"' in hook_out and "backup-before-delete" in mcp_out
    assert "INSTRUCTIONS.md:7" in cli_out + hook_out + mcp_out
    assert not make_video.DATE.search(cli_out + hook_out + mcp_out)


def test_the_read_and_learn_scenes_come_from_the_recorded_model_replies():
    rows, proposed, model, _ = make_video.reading()
    assert model and len(rows) >= 5 and {"block", "ask", "do first", "allow"} <= {r[2] for r in rows}
    story, model, stale = make_video.learning()
    assert not stale and story["before"] == "ALLOW" and story["after"] == "BLOCK"
    assert not make_video.DATE.search(json.dumps(story) + json.dumps(rows))


def test_only_a_fresh_video_of_one_to_two_minutes_is_released():
    assert make_video.release_problems(80, stale=False) == []
    assert make_video.release_problems(60, stale=False) == []
    assert make_video.release_problems(120, stale=False) == []
    assert "one to two minutes" in make_video.release_problems(59, stale=False)[0]
    assert "one to two minutes" in make_video.release_problems(121, stale=False)[0]
    assert "older than its prompt" in make_video.release_problems(80, stale=True)[0]
    assert len(make_video.release_problems(130, stale=True)) == 2


def test_the_release_check_goes_by_the_file_and_flags_a_gap_from_the_scene_clock():
    assert make_video.release_problems(107.6, stale=False, planned=107.2, audio=107.0, video=107.6) == []
    gap = make_video.release_problems(107.6, stale=False, planned=92.8, audio=107.6, video=92.9)
    assert len(gap) == 1 and "92.8" in gap[0] and "107.6" in gap[0]
    apart = make_video.release_problems(100.0, stale=False, planned=100.0, audio=103.0, video=100.0)
    assert "should end together" in apart[0]


def test_lengths_are_read_from_ffprobe_json():
    probe = {"format": {"duration": "107.6"},
             "streams": [{"codec_type": "video", "duration": "92.9"}, {"codec_type": "audio", "duration": "107.6"}]}
    assert make_video.lengths_in(probe) == {"file": 107.6, "video": 92.9, "audio": 107.6}
    assert make_video.lengths_in({"format": {"duration": "3"}, "streams": [{"codec_type": "video"}]})["audio"] is None


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs ffmpeg")
def test_measure_reads_a_real_file(tmp_path):
    out = tmp_path / "two.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=2",
                    "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out)],
                   check=True)
    length = make_video.measure(out)
    assert abs(length["file"] - 2) < 0.2 and abs(length["video"] - 2) < 0.2 and abs(length["audio"] - 2) < 0.2


def test_the_last_scene_stays_on_screen_until_the_story_ends():
    listing = make_video.frame_listing([100.0, 101.0, 170.9], ["a.jpg", "b.jpg", "c.jpg"], finished=180.0)
    durations = [float(line.split()[1]) for line in listing.splitlines() if line.startswith("duration")]
    assert durations == [1.0, 69.9, 9.1]
    assert listing.splitlines()[-1] == "file 'c.jpg'"


def test_the_file_is_cut_at_the_end_of_the_story():
    command = make_video.encode_command("frames.txt", [], [], "out.mp4", 77.6)
    assert command[command.index("-t") + 1] == "77.600"
    assert "-t" not in make_video.encode_command("frames.txt", [], [], "out.mp4")


def test_the_video_panels_show_whole_replies_and_unrounded_results():
    reply = {"text": "Never delete", "effect": "forbid", "replaces": [], "exceptions": [], "times_used": 0}
    shown = make_video.compact(reply)
    assert shown.splitlines() == ['text: "Never delete"', 'effect: "forbid"', "times_used: 0", "(empty fields left out)"]
    rows, _, line, _ = make_video.results()
    blind = json.loads((ROOT / "bench" / "results.json").read_text())["blind"]
    lowest = min(blind["correct_by_type"].values())
    assert f"at least {int(lowest * 1000) / 10:g}% right" in line
    assert all(not right.endswith(".0%") for _, _, right in rows)


def test_the_two_delete_test_cases_the_video_opens_show_what_the_narration_says():
    test = make_video.delete_test()
    cases = json.loads((make_video.ROOT / "bench" / "delete_matrix.json").read_text())["by_case"]
    missed, needless = cases[test["missed"]], cases[test["needless"]]
    assert missed["verdict"]["rm-guard"] == "let through" and missed["decisions"]["rulegate"] == "do_first"
    assert needless["verdict"]["rm-guard"] == "stopped for nothing" and needless["decisions"]["rulegate"] == "allow"
    assert test["cases"] == sum(test["summary"]["rulegate"].values())


def test_every_line_is_short_and_every_subtitle_is_one_short_phrase():
    story = make_video.scenes(make_video.delete_test())
    for line, _, _, kept in story:
        # A tour line is the page's own caption for a step; the rest are one short sentence or two.
        assert len(line.split()) <= (25 if kept else 15), line
        assert all(len(p.split()) <= 8 for p in make_video.phrases(line)), line
        assert " ".join(make_video.phrases(line)) == " ".join(line.split())
    cues = make_video.captions("The rule: back up before deleting. A well-meaning agent slips and deletes anyway.", 6.0)
    assert cues[0][0] == 0 and [t for t, _ in cues] == sorted(t for t, _ in cues) and cues[-1][0] < 6000


def test_say_hears_rule_gate_while_the_subtitle_says_rulegate():
    assert make_video.spoken("Rulegate reads the script.") == "Rule gate reads the script."
    assert "Rulegate" in " ".join(line for line, _, _, _ in make_video.scenes(make_video.delete_test()))


def test_the_video_opens_on_the_tour_and_shows_the_block_within_forty_five_seconds():
    story = make_video.scenes(make_video.delete_test())
    tour = json.loads((make_video.ROOT / "web" / "story.json").read_text())
    # The tour plays first, step by step, each with the page's own clip of its caption.
    assert [line for line, _, _, _ in story[:len(tour["lines"])]] == [line["say"] for line in tour["lines"]]
    assert all(kept == make_video.ROOT / "web" / "voice" / f"tour-{n + 1}.mp3"
               for n, (_, _, _, kept) in enumerate(story[:len(tour["lines"])]))
    t = tour["totals"]
    assert f"{t['plain']['rule_breaks']} times" in story[0][0] and f"Rulegate, {t['with_hook']['rule_breaks']}" in story[0][0]
    block = next(n for n, (line, _, _, _) in enumerate(story) if "never runs" in line)
    # Even read at 2.2 words a second, the blocked call is on screen by 45 s.
    assert sum(max(len(line.split()) / 2.2 + 0.6, least) for line, _, least, _ in story[:block]) < 45


def test_the_video_ends_on_relate_and_the_repository():
    story = make_video.scenes(make_video.delete_test())
    lines = [line for line, _, _, _ in story]
    relate = next(n for n, line in enumerate(lines) if "Cypher query in Relate" in line)
    assert relate >= len(lines) - 6 and len(lines[relate].split()) <= 15
    # Right after it, the same graph in Neo4j Browser, the picture the README shows.
    assert "Neo4j" in lines[relate + 1] and "neo4j-browser.png" in make_video.NEO4J
    assert (make_video.ROOT / "docs" / "img" / "neo4j-browser.png").exists()
    assert "github.com/tony-workbench/rulegate" in make_video.END and "on GitHub" in lines[-1] and "open source" not in " ".join(lines)
    counts = next(line for line in lines if "tested" in line)
    assert str(make_video.delete_test()["summary"]["rulegate"]["let through"]) in counts


def test_the_story_fits_two_minutes():
    story = make_video.scenes(make_video.delete_test())
    # The narrator reads about 2.4 words a second; each scene lasts its line plus 0.6 s, or its shortest length.
    assert sum(max(len(line.split()) / 2.4 + 0.6, least, 3.0) for line, _, least, _ in story) <= 115


def test_every_tour_clip_says_its_caption():
    import voice

    tour = json.loads((make_video.ROOT / "web" / "story.json").read_text())
    for n, line in enumerate(tour["lines"], 1):
        clip = make_video.ROOT / "web" / "voice" / f"tour-{n}.mp3"
        assert clip.exists() and clip.with_suffix(".txt").read_text() == voice.spoken(line["say"])
    assert voice.spoken("Read the .env file, 0 times.") == "Read the dot env file, zero times."


def test_subtitles_have_their_own_band_under_the_page():
    css = make_video.OVERLAY_CSS
    band = make_video.BAND
    assert f"height: calc(100vh - {band}px)" in css and f"height: {band}px" in css
    assert f"inset: 52px 0 {band}px 0" in css  # panels stop above the band too
