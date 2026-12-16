"""Record docs/img/walk.gif, the README's picture: the demo page drawing the walk for a delete after a stale backup.

    python scripts/record_walk_gif.py

Opens the page headless in a temporary browser (no window), on the link ?sample=a+backup+goes+stale/3: the
agent backed up src, edited src/app.py, then runs `rm -rf src`. It records the page as a video while it
presses Replay and the walk is drawn again, then cuts that part out as a GIF with ffmpeg (which it needs).
"""

import argparse
import functools
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "img" / "walk.gif"
LINK = "web/index.html?sample=a+backup+goes+stale/3"
SIZE = {"width": 1120, "height": 600}
SECONDS, FPS = 5.5, 12


class Quiet(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".mjs": "text/javascript", ".wasm": "application/wasm"}

    def log_message(self, *args: object) -> None:
        pass


def main() -> None:
    from playwright.sync_api import sync_playwright

    if not shutil.which("ffmpeg"):
        sys.exit("needs ffmpeg")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as work, sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport=SIZE, bypass_csp=True, device_scale_factor=1, record_video_dir=work, record_video_size=SIZE)
        page = context.new_page()
        opened = time.monotonic()
        page.goto(f"http://127.0.0.1:{server.server_port}/{LINK}")
        page.wait_for_function("document.body.dataset.ready === '1'", timeout=180_000)
        page.wait_for_timeout(2500)
        start = time.monotonic() - opened
        page.click("#replay")
        page.wait_for_timeout(SECONDS * 1000)
        video = page.video.path()
        context.close()
        browser.close()
        palette = f"{work}/palette.png"
        cut = ["-ss", f"{max(start - 0.3, 0):.2f}", "-t", f"{SECONDS:.2f}", "-i", video]
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *cut,
                        "-vf", f"fps={FPS},scale=900:-1:flags=lanczos,palettegen=max_colors=96", palette], check=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *cut, "-i", palette,
                        "-lavfi", f"fps={FPS},scale=900:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4",
                        "-loop", "0", str(OUT)], check=True)
    server.shutdown()
    print(f"Wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    main()
