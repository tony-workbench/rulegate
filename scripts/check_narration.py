"""Check the video's narration by transcribing the finished audio and comparing it with the script.

    python scripts/check_narration.py                      # video/rulegate-demo.mp4
    python scripts/check_narration.py path/to/video.mp4

Takes the audio track out of the video (ffmpeg), asks the Gemini model set by
RULEGATE_PROVIDER / RULEGATE_MODEL to write down what is said, and compares those
words with the lines in the .narration.txt file that scripts/make_video.py writes
beside the video. The key comes from the environment only. The transcript is saved
beside the video. Fails if fewer than 95% of the script's words are heard in order.
"""

import argparse
import difflib
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from rulegate import llm  # noqa: E402

PASS = 0.95
ASK = ("Write down, word for word, everything that is said in this audio. Plain text only: "
       "no timestamps, no speaker names, no notes.")


# Ways a word in the script can be said or written down that mean the same word.
SAME = [(r"\brule[\s-]*gate\b", "rulegate"), (r"\br\s*m\s*(?:dash|-)\s*r\s*f\b", "rm rf"),
        (r"\bgit\s+r\s*m\b", "git rm"), (r"\bapp\s*(?:dot|\.)\s*p\s*y\b", "app py"),
        (r"\bsource\b", "src"), (r"\bm\s*c\s*p\b", "mcp")]


def words(text: str) -> list[str]:
    text = text.lower().replace("%", " percent")
    for pattern, same in SAME:
        text = re.sub(pattern, same, text)
    return re.findall(r"[a-z0-9]+", text)


def compare(script_lines: list[str], transcript: str) -> tuple[float, list[str]]:
    """(share of the script's words heard in order, the script's words that were not heard)."""
    expected = [w for line in script_lines for w in words(line)]
    heard = words(transcript)
    matcher = difflib.SequenceMatcher(a=expected, b=heard, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    missing = [w for tag, i1, i2, _, _ in matcher.get_opcodes() if tag in ("replace", "delete") for w in expected[i1:i2]]
    return (matched / len(expected) if expected else 1.0), missing


def transcribe(audio_path: Path) -> str:
    return llm.transcribe(Path(audio_path).read_bytes(), "audio/mp3", ASK)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("video", nargs="?", default=str(ROOT / "video" / "rulegate-demo.mp4"))
    args = parser.parse_args(argv)
    video = Path(args.video)
    script = video.with_suffix(".narration.txt")
    if not video.exists() or not script.exists():
        sys.exit(f"Make the video first (python scripts/make_video.py): {video.name} or {script.name} is missing.")
    lines = [row.split("\t", 1)[1] for row in script.read_text().splitlines() if "\t" in row]
    with tempfile.TemporaryDirectory() as work:
        audio = Path(work) / "audio.mp3"
        done = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
                               "-b:a", "48k", str(audio)], capture_output=True, text=True)
        if done.returncode or not audio.exists() or audio.stat().st_size == 0:
            sys.exit("The video has no audio track: it was made without narration (needs macOS say).")
        try:
            transcript = transcribe(audio)
        except llm.ModelError as error:
            sys.exit(str(error))
    video.with_suffix(".transcript.txt").write_text(transcript + "\n")
    share, missing = compare(lines, transcript)
    print(f"Narration heard: {share:.0%} of {sum(len(words(line)) for line in lines)} words "
          f"({'pass' if share >= PASS else 'FAIL'}, needs {PASS:.0%})")
    if missing:
        print("Not heard as written: " + " ".join(missing))
    return 0 if share >= PASS else 1


if __name__ == "__main__":
    sys.exit(main())
