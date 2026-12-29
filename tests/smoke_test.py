#!/usr/bin/env python3
"""Offline end-to-end test on generated images and a simulated board.

Exercises the real scroll/intercept, download, build and verify code. It does NOT
prove that today's live Pinterest still behaves like the simulation.
"""
import io
import json
import random
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_doc  # noqa: E402
import fetch_pins  # noqa: E402
import verify  # noqa: E402

BOARD = "https://www.pinterest.com/tester/demo-board/"


def picture(i: int) -> bytes:
    rng = random.Random(i)
    size = rng.choice([(600, 900), (900, 600), (700, 700), (400, 1200), (1200, 500)])
    im = Image.new("RGB", size, tuple(rng.randrange(40, 220) for _ in range(3)))
    d = ImageDraw.Draw(im)
    d.ellipse([20, 20, size[0] - 20, size[1] - 20], outline="white", width=14)
    d.line([0, 0, *size], fill="black", width=25)
    d.text((40, 40), f"TEST {i}", fill="white", font_size=80)
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    return buf.getvalue()


FLAKY = set()


class Images(BaseHTTPRequestHandler):
    def do_GET(self):
        i = int(Path(self.path).stem)
        if i == 7 and i not in FLAKY:  # one transient failure to exercise retry
            FLAKY.add(i)
            self.send_response(503)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(picture(i))

    def log_message(self, *a):
        pass


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Images)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fetch_pins.ALLOWED_HOST_SUFFIXES = ("127.0.0.1",)
    fetch_pins.ALLOWED_SCHEMES = ("http",)
    base = f"http://127.0.0.1:{server.server_port}"

    def pin(i, board="/tester/demo-board/"):
        return {"id": str(i), "type": "pin", "board": {"url": board},
                "images": {"orig": {"url": f"{base}/{i}.jpg"}}}

    feed = [pin(i) for i in range(1, 118)] + [pin(999, "/someone/else/")]
    first = json.dumps({"board": {"url": "/tester/demo-board/", "pin_count": 117},
                        "pins": feed[:25]})
    html = f"""<html><body style="height:2000px">
<script type="application/json">{first}</script><script>
let next=25, busy=false;
addEventListener('scroll', async () => {{
  if (busy || next >= {len(feed)}) return; busy=true;
  await fetch('/resource/BoardFeedResource/get/?o='+next);
  next+=25; document.body.style.height=(2000+next*60)+'px'; busy=false;
}});</script></body></html>"""

    def handle(route):
        url = route.request.url
        if "/resource/BoardFeedResource/" in url:
            o = int(url.split("o=")[1])
            route.fulfill(json={"resource_response": {"data": feed[o:o + 25]}})
        elif url == BOARD:
            route.fulfill(body=html, content_type="text/html")
        else:
            route.fulfill(status=404, body="")

    work = Path(tempfile.mkdtemp(prefix="pinpack-"))
    try:
        argv = [BOARD, "--workdir", str(work), "--scroll-pause", "0.1",
                "--storage-state", str(work / "none.json")]
        hook = lambda ctx: ctx.route("https://www.pinterest.com/**", handle)
        assert fetch_pins.main(argv, hook) == 0, "fetch failed"
        assert fetch_pins.main(argv, hook) == 0, "resume failed"
        assert build_doc.main(["--workdir", str(work)]) == 0, "build failed"
        assert verify.main(["--workdir", str(work)]) == 0, "verify failed"
        assert build_doc.main(["--workdir", str(work), "--target", "118"]) == 2
        assert not (work / "board_6pages.pdf").exists()
        for n in (6, 7, 117, 118, 121):
            sizes = build_doc.partition(n)
            assert len(sizes) == 6 and sum(sizes) == n and min(sizes) > 0
        for n in (0, 5):
            try:
                build_doc.partition(n)
                raise AssertionError("partition should refuse")
            except ValueError:
                pass
        assert build_doc.main(["--workdir", str(work)]) == 0
        if "--keep" in sys.argv:
            shutil.copytree(work / "renders" if (work / "renders").exists() else work,
                            sys.argv[sys.argv.index("--keep") + 1], dirs_exist_ok=True)
        print("\nSMOKE TEST PASSED")
        return 0
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
