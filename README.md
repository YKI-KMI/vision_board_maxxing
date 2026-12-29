# Pinterest board -> 6-page PDF

Output is `board_6pages.pdf` (A4 by default). DOCX is not produced.
Download only boards you are allowed to copy: Pinterest's terms restrict automated
collection, and pins usually belong to their creators.

## Setup (Python 3.10+)
macOS / Linux:

    cd pinterest_board_pack
    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python -m playwright install chromium     # Linux: add --with-deps

Windows (PowerShell):

    cd pinterest_board_pack
    py -m venv .venv; .\.venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    python -m playwright install chromium

## Run

    python fetch_pins.py "https://www.pinterest.com/USER/BOARD/"
    python build_doc.py
    python verify.py

Re-running `fetch_pins.py` resumes: verified files are kept and failures retried.
`--refresh` re-downloads everything. `--prune` drops pins that this run did not see
(use it after removing pins from the board). Use one folder per board (`--workdir`,
passed to all three scripts).

## Defaults
- One image per pin. `--carousel all` takes every carousel slide.
- Video pins contribute their still cover. Multi-page story pins contribute their cover.
- Board sections are visited when Pinterest lists them.
- Identical files (SHA-256) are counted once. Visually similar re-encodes are NOT merged.
- Rejected from the PDF: shortest side under 150 px (`--min-side`), flat/blank images.
- Watermarks are not detected automatically. List unwanted pin IDs in `exclude.txt`
  and run `python build_doc.py --exclude exclude.txt`.
- Pages are balanced: 117 = 20, 20, 20, 19, 19, 19. Rows are justified, never stretched
  or cropped. Very tall pins therefore appear narrow.

## When the count is not 117
`build_doc.py` writes nothing and exits with code 2. Read the rejected list, then fix it,
or accept the real count:

    python build_doc.py --allow-count-mismatch
    python verify.py --target 115          # the count you accepted

With more than 117 usable images, accepting includes all of them on 6 pages.
`verify.py --expected-ids ids.txt` names exactly which pin IDs are missing or extra.

## When Pinterest blocks you
Try in this order.

1. Saved login (recommended; also needed for secret boards):

       python fetch_pins.py "BOARD_URL" --login

   Log in by hand, wait for the board, press Enter. `storage_state.json` is reused.
   It is equivalent to your password: do not share it. Add `--headed` to watch.
2. Cookie export (`cookies.txt` or JSON from a browser extension you trust):

       python fetch_pins.py "BOARD_URL" --cookies cookies.txt

3. HAR capture. In Chrome/Edge: DevTools > Network > tick "Preserve log", reload the
   board, scroll slowly to the end of the board (open each section too), then
   "Export HAR" (the sanitised export is enough; response content must be included).

       python fetch_pins.py "BOARD_URL" --har board.har

4. URL list, one `pin_id,https://i.pinimg.com/...` per line:

       python fetch_pins.py --urls-file urls.txt

For boards you own, Pinterest's official API is the sanctioned route; export its
image URLs into the URL-list format.

### Edge cases
| Symptom | Cause | Action |
|---|---|---|
| No pins collected | Login wall, secret board, site change | 1, then 3 |
| Count stops far short | Scroll throttled when logged out | 1, or `--scroll-pause 2.5` |
| HTTP 429 | Rate limit | Wait, `--workers 2`, re-run |
| 403 on `originals` | That variant or extension is unavailable | Automatic fallback |
| More images than pins | `--carousel all` | Use the default, or exclude IDs |
| pin.it link rejected | Short link | Open it and copy the full URL |

Recommendations ("More ideas") are excluded by accepting only board feed data.

## Tests
    python tests/smoke_test.py
    python tests/failure_test.py

They use generated images and a simulated board, not live Pinterest.
