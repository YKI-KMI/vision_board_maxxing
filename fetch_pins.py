#!/usr/bin/env python3
"""Collect every pin on a Pinterest board and download the best image for each.

Exit codes: 0 all downloaded, 1 some pins failed, 3 nothing collected/bad input.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
ALLOWED_HOST_SUFFIXES = ("pinimg.com",)
ALLOWED_SCHEMES = ("https",)
MAX_BYTES = 40 * 1024 * 1024
FEED_RESOURCES = ("BoardFeedResource", "BoardSectionPinsResource")
PINIMG_RE = re.compile(
    r"^(https://i\.pinimg\.com)/[^/]+/((?:[0-9a-f]{2}/){3}[^/.?]+)\.(\w+)", re.I)
EXT = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp"}


def log(msg: str) -> None:
    print(msg, flush=True)


def board_path(url: str) -> str:
    return "/" + unquote(urlsplit(url).path).strip("/").lower() + "/"


def best_variants(images: dict) -> list[str]:
    """Candidate URLs, best first. Guessed URLs are tried and skipped on 403/404."""
    known = {k: v["url"] for k, v in images.items()
             if isinstance(v, dict) and v.get("url")}
    out = [known[k] for k in ("orig", "originals") if k in known]
    for url in list(known.values()):
        m = PINIMG_RE.match(url)
        if not m:
            continue
        host, stem, ext = m.groups()
        for e in dict.fromkeys([ext.lower(), "jpg", "png", "gif", "webp"]):
            out.append(f"{host}/originals/{stem}.{e}")
        out += [f"{host}/1200x/{stem}.{ext}", f"{host}/736x/{stem}.{ext}"]
        break
    rest = sorted((v for v in images.values() if isinstance(v, dict) and v.get("url")),
                  key=lambda v: v.get("width") or 0, reverse=True)
    out += [v["url"] for v in rest]
    return list(dict.fromkeys(out))


class Collector:
    """Accumulates board pins in discovery order, keyed by pin ID."""

    def __init__(self, board_url: str | None, carousel: str = "first"):
        self.path = board_path(board_url) if board_url else None
        self.carousel = carousel
        self.pins: dict[str, dict] = {}
        self.pin_count: int | None = None
        self.sections: dict[str, str] = {}

    def add(self, key: str, pin_id: str, candidates: list[str]) -> None:
        if candidates and key not in self.pins:
            self.pins[key] = {"key": key, "pin_id": pin_id, "candidates": candidates}

    def add_pin(self, obj, from_feed: bool) -> None:
        if not isinstance(obj, dict) or obj.get("type", "pin") != "pin" or not obj.get("id"):
            return
        board = obj.get("board") if isinstance(obj.get("board"), dict) else {}
        burl = board.get("url")
        # Reject recommendations: they belong to other boards.
        if burl and self.path:
            if "/" + unquote(burl).strip("/").lower() + "/" != self.path:
                return
        elif not from_feed:
            return
        pid = str(obj["id"])
        slides = []
        if self.carousel == "all":
            carousel = obj.get("carousel_data") or {}
            slides = [s.get("images") for s in carousel.get("carousel_slots") or []]
        slides = [s for s in slides if isinstance(s, dict)]
        if slides:
            for i, images in enumerate(slides, 1):
                self.add(f"{pid}_{i}", pid, best_variants(images))
        elif isinstance(obj.get("images"), dict):
            self.add(pid, pid, best_variants(obj["images"]))

    def add_resource(self, url: str, payload) -> None:
        m = re.search(r"/resource/(\w+)/", url)
        if not m or not isinstance(payload, dict):
            return
        name = m.group(1)
        data = (payload.get("resource_response") or {}).get("data")
        if name == "BoardResource" and isinstance(data, dict):
            u = data.get("url")
            if u and self.path and "/" + unquote(u).strip("/").lower() + "/" == self.path:
                self.pin_count = data.get("pin_count", self.pin_count)
        elif name == "BoardSectionsResource" and isinstance(data, list):
            for s in data:
                if isinstance(s, dict) and s.get("slug"):
                    self.sections[str(s.get("id") or s["slug"])] = s["slug"]
        elif name in FEED_RESOURCES and isinstance(data, list):
            for pin in data:
                self.add_pin(pin, from_feed=True)

    def walk(self, node) -> None:
        """Scan JSON embedded in the page; only pins naming this board are accepted."""
        stack = [node]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                if "images" in cur and "id" in cur:
                    self.add_pin(cur, from_feed=False)
                u = cur.get("url")
                if (self.path and isinstance(u, str) and isinstance(cur.get("pin_count"), int)
                        and "/" + unquote(u).strip("/").lower() + "/" == self.path):
                    self.pin_count = cur["pin_count"]
                stack.extend(reversed(list(cur.values())))
            elif isinstance(cur, list):
                stack.extend(reversed(cur))


# ---------- collection ----------

def read_netscape_or_json_cookies(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig")
    cookies = []
    if text.lstrip().startswith("["):
        for c in json.loads(text):
            item = {"name": c["name"], "value": c["value"],
                    "domain": c.get("domain", ".pinterest.com"), "path": c.get("path", "/"),
                    "secure": bool(c.get("secure", True))}
            expires = c.get("expires") or c.get("expirationDate")
            if expires and expires > 0:
                item["expires"] = expires
            cookies.append(item)
        return cookies
    for line in text.splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        parts = line.split("\t")
        if line.startswith("#") or len(parts) != 7:
            continue
        item = {"domain": parts[0], "path": parts[2], "secure": parts[3] == "TRUE",
                "name": parts[5], "value": parts[6]}
        if parts[4].isdigit() and int(parts[4]) > 0:
            item["expires"] = int(parts[4])
        cookies.append(item)
    return cookies


def login(board_url: str, state_path: Path) -> None:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            context = browser.new_context()
            context.new_page().goto(board_url)
            input("Log in in the browser window, wait for the board, then press Enter here... ")
            context.storage_state(path=str(state_path))
            log(f"Saved session to {state_path} (treat it like a password).")
        finally:
            browser.close()


def scrape(col: Collector, board_url: str, args, setup_context=None) -> None:
    from playwright.sync_api import Error as PWError, sync_playwright

    def on_response(resp):
        if "/resource/" not in resp.url:
            return
        try:
            col.add_resource(resp.url, resp.json())
        except (PWError, ValueError):
            pass  # non-JSON or body discarded by the browser

    def embedded(page):
        for text in page.eval_on_selector_all(
                'script[type="application/json"]', "els => els.map(e => e.textContent)"):
            try:
                col.walk(json.loads(text))
            except ValueError:
                pass

    def scroll(page):
        idle, last = 0, -1
        for _ in range(args.max_scrolls):
            page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.85))")
            page.wait_for_timeout(int(args.scroll_pause * 1000 * random.uniform(0.8, 1.3)))
            at_end = page.evaluate(
                "window.innerHeight + window.scrollY >= document.body.scrollHeight - 5")
            idle = idle + 1 if (len(col.pins) == last and at_end) else 0
            last = len(col.pins)
            if idle >= 8:
                return
        log("WARNING: hit --max-scrolls before the board stopped growing.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        try:
            opts = {"viewport": {"width": 1400, "height": 1000}, "locale": "en-US"}
            state = Path(args.storage_state)
            if state.is_file():
                opts["storage_state"] = str(state)
                log(f"Using saved session {state}")
            context = browser.new_context(**opts)
            if args.cookies:
                context.add_cookies(read_netscape_or_json_cookies(Path(args.cookies)))
            if setup_context:
                setup_context(context)
            page = context.new_page()
            page.on("response", on_response)

            def visit(url):
                page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(int(args.scroll_pause * 2000))
                embedded(page)
                scroll(page)
                log(f"  {url} -> {len(col.pins)} pins so far")

            visit(board_url)
            for slug in list(col.sections.values()):
                visit(board_url.rstrip("/") + "/" + slug + "/")

            if not col.pins:  # last resort, restricted to the board's own grid
                for src in page.eval_on_selector_all(
                        '[data-test-id="board-feed"] a[href*="/pin/"] img',
                        "els => els.map(e => [e.closest('a').getAttribute('href'), e.src])"):
                    m = re.search(r"/pin/([^/?]+)", src[0] or "")
                    if m and src[1]:
                        col.add(m.group(1), m.group(1), best_variants({"x": {"url": src[1]}}))
        finally:
            browser.close()


def from_har(col: Collector, path: Path) -> None:
    har = json.loads(path.read_text(encoding="utf-8-sig"))
    for entry in har.get("log", {}).get("entries", []):
        url = entry.get("request", {}).get("url", "")
        content = entry.get("response", {}).get("content", {})
        text = content.get("text")
        if not text:
            continue
        try:
            if content.get("encoding") == "base64":
                text = base64.b64decode(text).decode("utf-8", "replace")
            if "/resource/" in url:
                col.add_resource(url, json.loads(text))
            elif col.path and board_path(url).startswith(col.path):
                for blob in re.findall(
                        r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', text, re.S):
                    col.walk(json.loads(blob))
        except ValueError:
            continue


def from_urls_file(col: Collector, path: Path) -> None:
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pid, sep, url = line.partition(",")
        if not sep or pid.startswith("http"):
            url, pid = line, hashlib.sha1(line.encode()).hexdigest()[:16]
        pid, url = pid.strip(), url.strip()
        col.add(pid, pid, best_variants({"x": {"url": url}}))


# ---------- download ----------

_local = threading.local()


def session() -> requests.Session:
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers.update({"User-Agent": UA, "Referer": "https://www.pinterest.com/",
                                 "Accept": "image/*,*/*;q=0.8"})
    return _local.s


def allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme in ALLOWED_SCHEMES and any(
        host == s or host.endswith("." + s) for s in ALLOWED_HOST_SUFFIXES)


class Transient(Exception):
    """A failure worth retrying on a later run (and already retried in this one)."""


def fetch_bytes(url: str, retries: int) -> bytes | None:
    """Return the body, None if this variant does not exist, or raise Transient."""
    error = "unknown"
    for attempt in range(retries):
        wait = min(60, 2 ** attempt) + random.random()
        try:
            with session().get(url, timeout=(10, 60), stream=True) as r:
                if not allowed(r.url):
                    return None
                if r.status_code == 429 or r.status_code >= 500:
                    error = f"HTTP {r.status_code}"
                    after = r.headers.get("Retry-After", "")
                    if after.isdigit():
                        wait = min(120, int(after))
                elif r.status_code != 200:
                    return None
                else:
                    buf = bytearray()
                    for chunk in r.iter_content(65536):
                        buf += chunk
                        if len(buf) > MAX_BYTES:
                            return None
                    return bytes(buf)
        except requests.RequestException as exc:
            error = type(exc).__name__
        if attempt + 1 < retries:
            time.sleep(wait)
    raise Transient(f"{error} after {retries} attempts: {url}")


def inspect(data: bytes) -> tuple[str, int, int]:
    """Fully decode to catch truncation; size is after EXIF rotation."""
    with Image.open(io.BytesIO(data)) as im:
        fmt = im.format
        im.load()
        width, height = ImageOps.exif_transpose(im).size
    if fmt not in EXT or not width or not height:
        raise ValueError(f"unsupported image {fmt}")
    return EXT[fmt], width, height


def file_name(key: str, ext: str) -> str:
    # Hash suffix: IDs differing only by case must not collide on macOS/Windows.
    clean = re.sub(r"[^A-Za-z0-9_-]", "_", key)[:40]
    return f"{clean}-{hashlib.sha1(key.encode()).hexdigest()[:8]}.{ext}"


def download(pin: dict, workdir: Path, retries: int) -> dict:
    rec = {"key": pin["key"], "pin_id": pin["pin_id"], "url": pin["candidates"][0],
           "local_path": None, "width": None, "height": None, "sha256": None,
           "aspect_ratio": None, "status": "error", "error": None}
    last_error = "no downloadable variant"
    try:
        for url in pin["candidates"]:
            if not allowed(url):
                last_error = f"host not allowed: {url}"
                continue
            # Transient errors abort the pin so a resume retries the best variant,
            # instead of silently settling for a smaller one.
            data = fetch_bytes(url, retries)
            if data is None:
                continue
            try:
                ext, w, h = inspect(data)
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                last_error = f"corrupt image: {exc}"
                continue
            dest = workdir / "raw_images" / file_name(pin["key"], ext)
            part = dest.with_name(dest.name + ".part")
            try:
                part.write_bytes(data)
                os.replace(part, dest)
            finally:
                part.unlink(missing_ok=True)
            rec.update(url=url, local_path=dest.relative_to(workdir).as_posix(),
                       width=w, height=h, aspect_ratio=round(w / h, 5),
                       sha256=hashlib.sha256(data).hexdigest(), status="ok")
            return rec
        rec["error"] = last_error
    except (Transient, OSError) as exc:
        rec["error"] = str(exc)
    return rec


def reusable(rec: dict, workdir: Path) -> bool:
    if not rec.get("local_path") or rec.get("status") not in ("ok", "duplicate"):
        return False
    path = workdir / rec["local_path"]
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == rec.get("sha256")


def write_json(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def download_all(col: Collector, board_url: str | None, workdir: Path,
                 workers: int, retries: int, refresh: bool,
                 prune: bool = False) -> list[dict]:
    (workdir / "raw_images").mkdir(parents=True, exist_ok=True)
    mpath = workdir / "manifest.json"
    old = {}
    if mpath.is_file() and not refresh:
        previous = json.loads(mpath.read_text(encoding="utf-8"))
        # A manifest from another board is never merged into this one.
        if not board_url or previous.get("board_url") in (None, board_url):
            old = {r["key"]: r for r in previous["images"]}
    results: dict[str, dict] = {k: old[k] for k in col.pins
                                if k in old and reusable(old[k], workdir)}
    todo = [p for k, p in col.pins.items() if k not in results]
    order = list(col.pins)
    # A run that sees fewer pins (login wall, throttling) must not destroy earlier work.
    carried = [k for k, r in old.items() if k not in col.pins and reusable(r, workdir)]
    if carried and not prune:
        log(f"WARNING: keeping {len(carried)} earlier downloads not seen in this run "
            "(use --prune to drop them).")
        results.update((k, old[k]) for k in carried)
        order += carried
    log(f"{len(results)} already downloaded, {len(todo)} to fetch.")

    def save() -> list[dict]:
        seen: dict[str, str] = {}
        rows = []
        for index, key in enumerate((k for k in order if k in results), 1):
            r = dict(results[key], index=index)
            if r["status"] != "error":
                if r["sha256"] in seen:
                    r.update(status="duplicate", local_path=seen[r["sha256"]])
                else:
                    seen[r["sha256"]] = r["local_path"]
                    r["status"] = "ok"
            rows.append(r)
        write_json(mpath, {"board_url": board_url, "board_pin_count": col.pin_count,
                           "collected_at": datetime.now(timezone.utc).isoformat(),
                           "images": rows})
        return rows

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(download, p, workdir, retries) for p in todo]
        for n, fut in enumerate(as_completed(futures), 1):
            rec = fut.result()
            results[rec["key"]] = rec
            if rec["status"] == "error":
                log(f"  FAILED {rec['key']}: {rec['error']}")
            if n % 10 == 0:
                save()
                log(f"  {n}/{len(todo)}")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        rows = save()

    used = {r["local_path"] for r in rows if r["local_path"]}
    for f in (workdir / "raw_images").iterdir():  # duplicates and stale partials
        if f.is_file() and f.relative_to(workdir).as_posix() not in used:
            f.unlink()
    return rows


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("board_url", nargs="?")
    ap.add_argument("--workdir", default=str(HERE))
    ap.add_argument("--login", action="store_true", help="log in manually and save the session")
    ap.add_argument("--storage-state", default=str(HERE / "storage_state.json"))
    ap.add_argument("--cookies", help="cookies.txt (Netscape) or cookie JSON export")
    ap.add_argument("--har", help="HAR with response content, instead of a live browser")
    ap.add_argument("--urls-file", help="lines of 'pin_id,image_url', instead of a live browser")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--carousel", choices=("first", "all"), default="first")
    ap.add_argument("--workers", type=int, choices=range(1, 7), default=4)
    ap.add_argument("--retries", type=int, default=5)
    ap.add_argument("--scroll-pause", type=float, default=1.2)
    ap.add_argument("--max-scrolls", type=int, default=600)
    ap.add_argument("--expected-count", type=int, default=117)
    ap.add_argument("--refresh", action="store_true", help="ignore previous downloads")
    ap.add_argument("--prune", action="store_true",
                    help="drop earlier downloads that this run did not see")
    args = ap.parse_args(argv)
    if args.retries < 1:
        ap.error("--retries must be at least 1")
    return args


def main(argv=None, setup_context=None) -> int:
    args = parse_args(argv)
    url = args.board_url
    if url and (urlsplit(url).scheme != "https" or "pinterest." not in (urlsplit(url).hostname or "")
                or len(board_path(url).strip("/").split("/")) < 2):
        log("Board URL must be a full https://www.pinterest.com/<user>/<board>/ URL "
            "(expand pin.it short links in a browser first).")
        return 3
    if url:
        url = url.split("?")[0].split("#")[0].rstrip("/") + "/"
    if args.login:
        if not url:
            log("--login needs the board URL.")
            return 3
        login(url, Path(args.storage_state))
    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    col = Collector(url, args.carousel)
    try:
        if args.har:
            from_har(col, Path(args.har))
        elif args.urls_file:
            from_urls_file(col, Path(args.urls_file))
        elif url:
            scrape(col, url, args, setup_context)
        else:
            log("Give a board URL, --har or --urls-file.")
            return 3
    except Exception as exc:
        log(f"Collection failed: {type(exc).__name__}: {exc}")
        return 3
    if not col.pins:
        log("No pins collected (login wall, private board or changed site). "
            "See README 'When Pinterest blocks you'.")
        return 3
    log(f"Collected {len(col.pins)} image entries; board reports {col.pin_count} pins.")
    rows = download_all(col, url, workdir, args.workers, args.retries, args.refresh,
                        args.prune)
    counts = {s: sum(r["status"] == s for r in rows) for s in ("ok", "duplicate", "error")}
    log(f"ok={counts['ok']} duplicate={counts['duplicate']} error={counts['error']}")
    if counts["ok"] != args.expected_count:
        log(f"COUNT DELTA: {counts['ok']} unique images vs {args.expected_count} "
            f"expected ({counts['ok'] - args.expected_count:+d}).")
    return 1 if counts["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
