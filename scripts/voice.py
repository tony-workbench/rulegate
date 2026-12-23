"""The narration voice: each line read by ElevenLabs once and kept as an mp3, so the page and
the video play the same recorded clips and need no key afterwards.

    python scripts/voice.py          # writes web/voice/tour-N.mp3 for the tour in web/story.json

Needs ELEVENLABS_API_KEY in the environment only for lines that have no clip yet. The key goes
to api.elevenlabs.io and nowhere else. RULEGATE_NARRATOR picks the voice.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST = "api.elevenlabs.io"
NARRATOR = os.environ.get("RULEGATE_NARRATOR", "HfuFKHErBc2VJzyaFkGb")
MODEL = "eleven_v4"

# How the narrator should read words the captions spell out.
SPOKEN = [(".env", "dot env"), ("rm -rf", "R M dash R F"), ("git rm", "git R M"), ("app.py", "app dot P Y"),
          ("MCP", "M C P"), ("Neo4j", "Neo four J")]


# The level online video plays at; the service's own clips are about 13 dB quieter.
LOUDNESS = "loudnorm=I=-16:TP=-1.5:LRA=11"


def spoken(line: str) -> str:
    """The line as the narrator gets it; the caption keeps the written form."""
    for written, said in SPOKEN:
        line = line.replace(written, said)
    return re.sub(r"\b0\b", "zero", line)


def clip(line: str, out: Path | str) -> Path:
    """Read `line` aloud into `out` (mp3), unless a clip of the same words is already there.

    Beside each clip a .txt holds the words it says, so a changed line is read again."""
    out, said = Path(out), spoken(line)
    words = out.with_suffix(".txt")
    if out.exists() and words.exists() and words.read_text() == said:
        return out
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        raise RuntimeError(f"no clip at {out} and no ELEVENLABS_API_KEY to make one")
    request = urllib.request.Request(
        f"https://{HOST}/v1/text-to-speech/{NARRATOR}?output_format=mp3_44100_128",
        data=json.dumps({"text": said, "model_id": MODEL}).encode(), method="POST",
        headers={"xi-api-key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as reply:
        audio = reply.read()
    out.parent.mkdir(parents=True, exist_ok=True)
    if shutil.which("ffmpeg"):
        audio = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-af", LOUDNESS, "-ar", "44100", "-b:a", "128k",
                                "-f", "mp3", "pipe:1"], input=audio, capture_output=True, check=True).stdout
    out.write_bytes(audio)
    words.write_text(said)
    return out


def tour() -> None:
    story = json.loads((ROOT / "web" / "story.json").read_text())
    for n, line in enumerate(story["lines"], 1):
        print(clip(line["say"], ROOT / "web" / "voice" / f"tour-{n}.mp3").relative_to(ROOT))


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    sys.exit(tour())
