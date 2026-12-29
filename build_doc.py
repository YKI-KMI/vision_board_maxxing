#!/usr/bin/env python3
"""Lay out the downloaded images on exactly 6 PDF pages.

Exit codes: 0 built, 2 count differs from target (nothing written), 3 cannot build.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import sys
from pathlib import Path

from PIL import Image, ImageOps, ImageStat
from reportlab.lib.pagesizes import A4, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
PAGES = 6
# (margin, gap) in points, roomiest first
PRESETS = ((24, 7), (18, 5), (12, 3))
CAPTION_H, FOOTER_H, MIN_SIDE_PT = 9, 12, 60


def partition(n: int, pages: int = PAGES) -> list[int]:
    """Balanced page sizes, e.g. 117 -> [20, 20, 20, 19, 19, 19]."""
    if n < pages:
        raise ValueError(f"need at least {pages} images to fill {pages} pages, got {n}")
    base, extra = divmod(n, pages)
    return [base + (i < extra) for i in range(pages)]


def split_rows(aspects: list[float], rows: int) -> list[tuple[int, int]]:
    """Order-preserving split into contiguous rows of similar total aspect."""
    n = len(aspects)
    prefix = [0.0]
    for a in aspects:
        prefix.append(prefix[-1] + a)
    target = prefix[-1] / rows
    best = [[math.inf] * (n + 1) for _ in range(rows + 1)]
    cut = [[0] * (n + 1) for _ in range(rows + 1)]
    best[0][0] = 0.0
    for r in range(1, rows + 1):
        for end in range(r, n + 1):
            for start in range(r - 1, end):
                cost = best[r - 1][start] + (prefix[end] - prefix[start] - target) ** 2
                if cost < best[r][end]:
                    best[r][end], cut[r][end] = cost, start
    spans, end = [], n
    for r in range(rows, 0, -1):
        spans.append((cut[r][end], end))
        end = cut[r][end]
    return spans[::-1]


def layout_page(aspects, width, height, margin, gap):
    """Return (rects, score, smallest_side). Rects are (x, y, w, h), origin bottom-left."""
    avail_w = width - 2 * margin
    avail_h = height - 2 * margin - FOOTER_H
    best = None
    for n_rows in range(1, len(aspects) + 1):
        spans = split_rows(aspects, n_rows)
        heights = [(avail_w - gap * (e - s - 1)) / sum(aspects[s:e]) for s, e in spans]
        overhead = n_rows * CAPTION_H + (n_rows - 1) * gap
        if min(heights) <= 0 or avail_h <= overhead:
            continue
        scale = min(1.0, (avail_h - overhead) / sum(heights))
        heights = [h * scale for h in heights]
        y = height - margin - (avail_h - sum(heights) - overhead) / 2
        rects = []
        for (s, e), h in zip(spans, heights):
            widths = [a * h for a in aspects[s:e]]
            x = margin + (avail_w - sum(widths) - gap * (e - s - 1)) / 2
            y -= h
            for w in widths:
                rects.append((x, y, w, h))
                x += w + gap
            y -= CAPTION_H + gap
        score = sum(math.log(w * h) for _, _, w, h in rects) / len(rects)
        if best is None or score > best[1]:
            best = (rects, score, min(min(w, h) for _, _, w, h in rects))
    if best is None:
        raise ValueError("could not fit images on the page")
    return best


def load_images(workdir: Path, min_side: int, exclude: set[str]):
    manifest_path = workdir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw = (workdir / "raw_images").resolve()
    good, rejected, seen = [], [], set()
    for rec in manifest["images"]:
        key = rec["key"]
        reason = None
        if rec["status"] == "duplicate":
            reason = "duplicate"
        elif rec["status"] != "ok":
            reason = f"download failed: {rec.get('error')}"
        elif key in exclude or rec["pin_id"] in exclude:
            reason = "excluded by user"
        else:
            path = (workdir / rec["local_path"]).resolve()
            try:
                if raw not in path.parents:
                    raise ValueError("path outside raw_images")
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != rec["sha256"]:
                    raise ValueError("sha256 mismatch")
                with Image.open(io.BytesIO(data)) as im:
                    im.load()
                    im = ImageOps.exif_transpose(im)
                    w, h = im.size
                    thumb = im.convert("RGB").resize((32, 32))
                if min(w, h) < min_side:
                    reason = f"tiny ({w}x{h})"
                elif max(ImageStat.Stat(thumb).stddev) < 2:
                    reason = "blank/flat placeholder"
                elif rec["sha256"] in seen:
                    reason = "duplicate"
                else:
                    seen.add(rec["sha256"])
                    good.append(dict(rec, width=w, height=h, path=path))
            except (OSError, ValueError, SyntaxError) as exc:
                reason = f"broken: {exc}"
        if reason:
            rejected.append({"key": key, "reason": reason})
    return good, rejected, hashlib.sha256(manifest_path.read_bytes()).hexdigest()


def prepared(path: Path, w_pt: float, h_pt: float, dpi: int) -> ImageReader:
    with Image.open(path) as src:
        im = ImageOps.exif_transpose(src)
        if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
            rgba = im.convert("RGBA")
            im = Image.new("RGB", rgba.size, "white")
            im.paste(rgba, mask=rgba.getchannel("A"))
        else:
            im = im.convert("RGB")
    scale = min(1.0, w_pt / 72 * dpi / im.width, h_pt / 72 * dpi / im.height)
    if scale < 1:
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                       Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    buf.seek(0)
    return ImageReader(buf)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", default=str(HERE))
    ap.add_argument("--target", type=int, default=117)
    ap.add_argument("--allow-count-mismatch", action="store_true")
    ap.add_argument("--page-size", choices=("a4", "letter"), default="a4")
    ap.add_argument("--min-side", type=int, default=150, help="minimum source pixels")
    ap.add_argument("--exclude", help="file of pin IDs to leave out (watermarked, unwanted)")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--no-captions", action="store_true")
    args = ap.parse_args(argv)
    workdir = Path(args.workdir).resolve()
    out = workdir / "board_6pages.pdf"
    report = workdir / "build_report.json"
    # Never leave an earlier PDF looking like the result of this run.
    out.unlink(missing_ok=True)
    report.unlink(missing_ok=True)

    if not (workdir / "manifest.json").is_file():
        print("manifest.json not found; run fetch_pins.py first.")
        return 3
    exclude = set()
    if args.exclude:
        exclude = set(Path(args.exclude).read_text(encoding="utf-8-sig").split())
    good, rejected, manifest_sha = load_images(workdir, args.min_side, exclude)
    for r in rejected:
        print(f"rejected {r['key']}: {r['reason']}")
    print(f"usable images: {len(good)} (target {args.target})")
    if len(good) != args.target and not args.allow_count_mismatch:
        print(f"COUNT DELTA {len(good) - args.target:+d}: no document written. Fix the input, "
              "or re-run with --allow-count-mismatch to accept this count.")
        return 2
    try:
        sizes = partition(len(good))
    except ValueError as exc:
        print(exc)
        return 3

    width, height = A4 if args.page_size == "a4" else letter
    tmp = out.with_name(out.name + ".tmp")
    pdf = canvas.Canvas(str(tmp), pagesize=(width, height))
    pdf.setTitle("Pinterest board")
    pages, start = [], 0
    try:
        for page_no, size in enumerate(sizes, 1):
            chunk = good[start:start + size]
            aspects = [r["width"] / r["height"] for r in chunk]
            chosen = None
            for margin, gap in PRESETS:  # tighten spacing only if cells get small
                candidate = layout_page(aspects, width, height, margin, gap)
                if chosen is None or candidate[2] > chosen[2]:
                    chosen = candidate
                if candidate[2] >= MIN_SIDE_PT:
                    break
            items = []
            for n, (rec, (x, y, w, h)) in enumerate(zip(chunk, chosen[0]), start + 1):
                pdf.drawImage(prepared(rec["path"], w, h, args.dpi), x, y, w, h)
                if not args.no_captions:
                    pdf.setFont("Helvetica", 6)
                    pdf.setFillGray(0.45)
                    pdf.drawCentredString(x + w / 2, y - 7, str(n))
                items.append({"n": n, "key": rec["key"], "sha256": rec["sha256"],
                              "local_path": rec["local_path"], "rect": [x, y, w, h]})
            pdf.setFont("Helvetica", 7)
            pdf.setFillGray(0.45)
            pdf.drawCentredString(width / 2, 9, f"{page_no} / {PAGES}")
            pdf.showPage()
            pages.append({"page": page_no, "items": items})
            start += size
        pdf.save()
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)

    report.write_text(json.dumps({
        "target": args.target, "manifest_sha256": manifest_sha,
        "pdf_sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
        "rejected": rejected, "pages": pages}, indent=2), encoding="utf-8")
    print(f"wrote {out} ({PAGES} pages: {sizes})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
