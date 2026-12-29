#!/usr/bin/env python3
"""Check the manifest, the image files and the finished PDF. Exit 0 only if all pass."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageChops, ImageOps, ImageStat

HERE = Path(__file__).resolve().parent


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_problem(workdir: Path, rec: dict) -> str | None:
    if not rec.get("local_path"):
        return "no local_path"
    path = workdir / rec["local_path"]
    if not path.is_file():
        return "file missing"
    if path.stat().st_size == 0:
        return "0 bytes"
    if sha(path) != rec.get("sha256"):
        return "sha256 mismatch"
    try:
        with Image.open(path) as im:
            im.load()
    except (OSError, SyntaxError, ValueError) as exc:
        return f"corrupt: {exc}"
    return None


def signature(im: Image.Image) -> Image.Image:
    return im.convert("RGB").resize((16, 16), Image.Resampling.BOX)


def same_picture(embedded: Image.Image, source: Path) -> bool:
    with Image.open(source) as src:
        im = ImageOps.exif_transpose(src).convert("RGBA")
    flat = Image.new("RGB", im.size, "white")
    flat.paste(im, mask=im.getchannel("A"))
    diff = ImageChops.difference(signature(flat), signature(embedded))
    return sum(ImageStat.Stat(diff).mean) / 3 < 12


def check_pdf(workdir: Path, pdf_path: Path, report: dict, dpi: int, errors: list[str]) -> int:
    render_dir = workdir / "renders"
    render_dir.mkdir(exist_ok=True)
    for old in render_dir.glob("page-*.png"):
        old.unlink()
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        n_pages = len(doc)
        if n_pages != 6:
            errors.append(f"PDF has {n_pages} pages, expected 6")
        for i in range(n_pages):
            page = doc[i]
            try:
                width, height = page.get_size()
                bitmap = page.render(scale=dpi / 72)
                render = bitmap.to_pil().convert("RGB")
                render.save(render_dir / f"page-{i + 1}.png")
                if max(ImageStat.Stat(render).stddev) < 3:
                    errors.append(f"page {i + 1} looks blank")
                items = report["pages"][i]["items"] if i < len(report["pages"]) else []
                objs = list(page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]))
                if not objs or len(objs) != len(items):
                    errors.append(f"page {i + 1}: {len(objs)} images, report says {len(items)}")
                boxes = []
                for obj, item in zip(objs, items):
                    get = getattr(obj, "get_bounds", None) or obj.get_pos
                    left, bottom, right, top = get()
                    name = f"page {i + 1} image #{item['n']}"
                    if left < -0.5 or bottom < -0.5 or right > width + 0.5 or top > height + 0.5:
                        errors.append(f"{name} is clipped")
                    for other, l2, b2, r2, t2 in boxes:
                        if min(right, r2) - max(left, l2) > 0.5 and min(top, t2) - max(bottom, b2) > 0.5:
                            errors.append(f"{name} overlaps #{other}")
                    boxes.append((item["n"], left, bottom, right, top))
                    source = workdir / item["local_path"]
                    if (workdir / "raw_images").resolve() not in source.resolve().parents \
                            or not source.is_file() or sha(source) != item["sha256"]:
                        errors.append(f"{name}: source file missing or changed")
                        continue
                    with Image.open(source) as im:
                        sw, sh = ImageOps.exif_transpose(im).size
                    placed = (right - left) / (top - bottom)
                    if abs(placed / (sw / sh) - 1) > 0.02:
                        errors.append(f"{name} is distorted")
                    bm = obj.get_bitmap()
                    if not same_picture(bm.to_pil(), source):
                        errors.append(f"{name}: embedded pixels do not match source")
            finally:
                page.close()
        return n_pages
    finally:
        doc.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workdir", default=str(HERE))
    ap.add_argument("--target", type=int, default=117)
    ap.add_argument("--expected-ids", help="file of pin IDs that should be present")
    ap.add_argument("--render-dpi", type=int, default=80)
    args = ap.parse_args(argv)
    workdir = Path(args.workdir).resolve()
    errors: list[str] = []
    manifest_path = workdir / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        rows = manifest["images"]
    except (OSError, ValueError, KeyError) as exc:
        print(f"FAIL: cannot read manifest: {exc}")
        return 1

    valid, manifest_errors = {}, []
    for rec in rows:
        problem = rec.get("error") or "download failed" if rec["status"] == "error" \
            else file_problem(workdir, rec)
        if problem:
            manifest_errors.append(f"{rec['key']}: {problem}")
        elif rec["status"] == "ok":
            valid[rec["key"]] = rec

    raw = workdir / "raw_images"
    files = [f for f in raw.iterdir() if f.is_file()] if raw.is_dir() else []
    zero = [f.name for f in files if f.stat().st_size == 0]
    used = {r.get("local_path") for r in rows}
    orphans = [f.name for f in files if f.relative_to(workdir).as_posix() not in used]
    errors += [f"0-byte file: {n}" for n in zero]

    total = len(valid)
    keys = list(valid)
    print(f"downloaded unique valid images: {total}; target: {args.target}; "
          f"delta: {total - args.target:+d}")
    print(f"board's own pin count: {manifest.get('board_pin_count')}")
    print(f"duplicate IDs: {[r['key'] for r in rows if r['status'] == 'duplicate']}")
    extra = keys[args.target:]
    missing = [r["key"] for r in rows if r["status"] == "error"]
    if args.expected_ids:
        expected = set(Path(args.expected_ids).read_text(encoding="utf-8-sig").split())
        have = {r["pin_id"] for r in rows if r["status"] != "error"}
        missing = sorted(expected - have)
        extra = sorted(have - expected)
        if missing or extra:
            errors.append("pin IDs differ from --expected-ids")
    print(f"missing IDs: {missing}")
    print(f"extra IDs (not expected, or beyond the target in board order): {extra}")
    if total < args.target and not args.expected_ids:
        print("note: pins never seen by the collector cannot be named without --expected-ids")
    if orphans:
        print(f"warning, unreferenced files: {orphans}")
    if total != args.target:
        errors.append(f"images_total is {total}, not {args.target}")

    pages = 0
    pdf_path = workdir / "board_6pages.pdf"
    try:
        report = json.loads((workdir / "build_report.json").read_text(encoding="utf-8"))
        if report["manifest_sha256"] != sha(manifest_path) or report["pdf_sha256"] != sha(pdf_path):
            errors.append("PDF is stale or modified; run build_doc.py again")
        placed = [i["key"] for p in report["pages"] for i in p["items"]]
        if len(placed) != len(set(placed)) or set(placed) != set(valid):
            errors.append(f"not in PDF: {sorted(set(valid) - set(placed))}; "
                          f"unexpected in PDF: {sorted(set(placed) - set(valid))}")
        pages = check_pdf(workdir, pdf_path, report, args.render_dpi, errors)
        images_in_pdf = len(placed)
    except (OSError, ValueError, KeyError, pdfium.PdfiumError) as exc:
        errors.append(f"cannot verify PDF: {exc}")
        images_in_pdf = 0

    for line in manifest_errors:
        print(f"manifest error: {line}")
    for line in errors:
        print(f"FAIL: {line}")
    print("\n--- checklist ---")
    for label, value, ok in (
            ("images_total", total, total == args.target),
            ("images_in_pdf", images_in_pdf, images_in_pdf == args.target),
            ("pages", pages, pages == 6),
            ("manifest_errors", len(manifest_errors), not manifest_errors)):
        print(f"[{'PASS' if ok else 'FAIL'}] {label} == {value}")
    passed = not errors and not manifest_errors and images_in_pdf == args.target
    print("RESULT:", "PASS (now eyeball renders/page-1..6.png)" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
