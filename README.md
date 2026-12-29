\# Pinterest Board to PDF



Turn a Pinterest board into a tidy 6-page PDF. Images are never stretched or cropped.



\- Downloads the best available resolution of each pin, with retries and resume

\- Works from a list of image links collected in your own browser

\- Skips byte-identical duplicates, tiny images and blank placeholders

\- Checks image count, file integrity and page layout before you share anything



\*\*Needs:\*\* Python 3.12 or 3.13 (standard build, not free-threaded), Chrome or Edge,

and a board with at least 6 images.



\## 1. Install



\*\*Windows (PowerShell)\*\*, inside the project folder:



```powershell

py -3.13 -m venv .venv

.\\.venv\\Scripts\\Activate.ps1

python -m pip install --only-binary=:all: -r requirements.txt

```



\*\*macOS / Linux\*\*



```bash

python3 -m venv .venv

source .venv/bin/activate

python -m pip install -r requirements.txt

```



If PowerShell blocks `Activate.ps1`, skip it and type `.\\.venv\\Scripts\\python.exe`

wherever this guide says `python`.



\## 2. Collect the image links



1\. Open your board in Chrome or Edge, signed in, scrolled to the top.

2\. Press `Ctrl+Shift+J` (macOS: `Cmd+Option+J`) to open the Console.

3\. Paste the script below and press Enter. If pasting is blocked, type

&#x20;  `allow pasting` first. `undefined` is the expected reply.

4\. Scroll \*\*slowly\*\* to the end of the board's own pins. The tab title shows the count.

5\. Type `savePins()` and press Enter. `urls.txt` downloads.



```js

(() => {

&#x20; const found = new Map();

&#x20; const grab = () => {

&#x20;   const feed = document.querySelector('\[data-test-id="board-feed"]');

&#x20;   const more = \[...document.querySelectorAll('h2,h3')].find(h => /more ideas|more like this/i.test(h.textContent));

&#x20;   const limit = more ? more.getBoundingClientRect().top : Infinity;

&#x20;   (feed || document).querySelectorAll('a\[href\*="/pin/"] img').forEach(img => {

&#x20;     if (!img.src.includes('i.pinimg.com')) return;

&#x20;     if (!feed \&\& img.getBoundingClientRect().top > limit) return;

&#x20;     const id = img.closest('a').getAttribute('href').split('/pin/')\[1].split('/')\[0];

&#x20;     found.set(id, img.src);

&#x20;   });

&#x20;   document.title = found.size + ' pins';

&#x20; };

&#x20; const timer = setInterval(grab, 400);

&#x20; window.savePins = () => {

&#x20;   clearInterval(timer); grab();

&#x20;   const a = document.createElement('a');

&#x20;   a.href = URL.createObjectURL(new Blob(\[\[...found].map((\[k, v]) => k + ',' + v).join('\\n')]));

&#x20;   a.download = 'urls.txt';

&#x20;   a.click();

&#x20; };

})();

```



Only paste code into the Console after reading it. This script reads the pin images on

the page and saves their links to a file on your computer.



\*\*Board sections:\*\* repeat these steps in each section, then combine the text files.



\## 3. Build the PDF



Move `urls.txt` into the project folder. Replace `N` with your board's image count.



```bash

python fetch\_pins.py --urls-file urls.txt --expected-count N

python build\_doc.py --target N

python verify.py --target N

```



You get `board\_6pages.pdf`, plus page previews in `renders/`. Look through them to

confirm every picture belongs to your board.



If the usable count differs from `N`, `build\_doc.py` writes nothing and lists what it

rejected. Collect the links again, or rerun it with `--allow-count-mismatch` and give

`verify.py` the count you accepted.



\## More than one board



Use a separate folder for each, or earlier downloads get mixed into the new PDF:



```bash

python fetch\_pins.py --urls-file travel.txt --workdir boards/travel

python build\_doc.py --workdir boards/travel --target N

python verify.py --workdir boards/travel --target N

```



\## Options



| Option | Script | Effect |

|---|---|---|

| `--page-size letter` | build | US Letter instead of A4 |

| `--no-captions` | build | Hide image numbers |

| `--exclude file.txt` | build | Leave out the listed pin IDs |

| `--min-side 100` | build | Allow smaller images (default 150 px) |

| `--prune` | fetch | Drop earlier downloads missing from the new list |

| `--refresh` | fetch | Download everything again |



\## Troubleshooting



| Problem | Fix |

|---|---|

| `greenlet` fails to compile | Recreate `.venv` with standard Python 3.12 or 3.13 |

| `python.exe` is not recognized | `cd` into the project folder first |

| Count is too low | Scroll more slowly and collect again |

| Unrelated pins appear | Add their IDs to an exclude file |



\## Automated mode (experimental)



`fetch\_pins.py BOARD\_URL --login` drives a browser for you. It needs

`python -m playwright install chromium`, and it has only been tested against a simulated

board. Pinterest disallows automated access and may restrict your account.



\## Limits



One image per pin, video pins appear as their cover, and watermarks are not detected.

Very tall images print narrow. DOCX output is not supported.



\## Privacy and fair use



Do not commit `urls.txt`, `manifest.json`, `build\_report.json`, `storage\_state.json`,

cookies, HAR files, images or PDFs. Pins usually belong to their creators, so follow

Pinterest's terms and use this for boards you are allowed to copy.

