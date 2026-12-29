#!/usr/bin/env python3
"""Offline checks of the HAR and URL-list fallbacks and of failure reporting."""
import json
import shutil
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import Images, build_doc, fetch_pins, verify  # noqa: E402


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Images)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fetch_pins.ALLOWED_HOST_SUFFIXES = ("127.0.0.1",)
    fetch_pins.ALLOWED_SCHEMES = ("http",)
    base = f"http://127.0.0.1:{server.server_port}"
    work = Path(tempfile.mkdtemp(prefix="pinfail-"))
    w = ["--workdir", str(work)]

    def rows():
        return json.loads((work / "manifest.json").read_text())["images"]

    try:
        assert build_doc.main(w) == 3, "no manifest"
        assert verify.main(w) == 1
        urls = work / "urls.txt"
        lines = [f"{i},{base}/{i}.jpg" for i in range(1, 13)] + [f"dup,{base}/1.jpg"]
        urls.write_text("\n".join(lines))
        assert fetch_pins.main(["--urls-file", str(urls), *w]) == 0
        assert [r["status"] for r in rows()].count("duplicate") == 1
        assert build_doc.main(w) == 2, "delta must block the build"
        assert build_doc.main(w + ["--allow-count-mismatch"]) == 0
        assert verify.main(w + ["--target", "12"]) == 0

        # shorter rerun keeps files; --prune drops them
        urls.write_text("\n".join(lines[:3]))
        fetch_pins.main(["--urls-file", str(urls), *w])
        assert len(rows()) == 13
        fetch_pins.main(["--urls-file", str(urls), "--prune", *w])
        assert len(rows()) == 3
        assert build_doc.main(w + ["--allow-count-mismatch"]) == 3, "fewer than 6 images"

        urls.write_text("\n".join(lines[:12]))
        fetch_pins.main(["--urls-file", str(urls), *w])
        assert build_doc.main(w + ["--allow-count-mismatch"]) == 0
        victim = work / rows()[0]["local_path"]
        victim.write_bytes(b"")
        assert verify.main(w + ["--target", "12"]) == 1, "0-byte file must fail"
        fetch_pins.main(["--urls-file", str(urls), *w])  # resume repairs it
        assert build_doc.main(w + ["--allow-count-mismatch"]) == 0
        assert verify.main(w + ["--target", "12"]) == 0

        har_work = work / "har"
        payload = {"resource_response": {"data": [
            {"id": str(i), "type": "pin", "images": {"orig": {"url": f"{base}/{i}.jpg"}}}
            for i in range(1, 7)]}}
        har = work / "board.har"
        har.write_text(json.dumps({"log": {"entries": [{
            "request": {"url": "https://www.pinterest.com/resource/BoardFeedResource/get/"},
            "response": {"content": {"text": json.dumps(payload)}}}]}}))
        assert fetch_pins.main(["--har", str(har), "--workdir", str(har_work)]) == 0
        assert build_doc.main(["--workdir", str(har_work), "--target", "6"]) == 0
        assert verify.main(["--workdir", str(har_work), "--target", "6"]) == 0
        print("\nFAILURE-PATH TEST PASSED")
        return 0
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
