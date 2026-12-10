"""Put one royalty-free photo on an app's stage (hops-app references/images.md).

    python3 app_image.py "<query>" apps/<name>/static

Searches Pixabay (its API, key in PIXABAY_API_KEY), downloads the first horizontal photo into
static/img/cover.jpg with its source and licence in static/img/cover.txt, and fills the page's
slot: the stage (id="stage") takes the photo, the credit (id="credit") names its author.
The app then serves the photo itself: Pixabay forbids hotlinking, and an app reaches no CDN.

Exit 0 placed, 3 no key, 4 no photo for the query, 5 Pixabay or the page refused.
"""

from __future__ import annotations

import datetime
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


API = "https://pixabay.com/api/"
LICENCE = "Pixabay Content License, https://pixabay.com/service/license-summary/"
MAX_BYTES = 5_000_000
STAGE = re.compile(r'<div class="stage[^"]*" id="stage"[^>]*>')
CREDIT = re.compile(r'<span class="credit" id="credit"[^>]*>.*?</span>', re.S)


def fail(code: int, message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(code)


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "hops-app-image/1"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        # The URL carries the key: report the host and status only.
        fail(5, f"{urllib.parse.urlsplit(url).netloc} answered {e.code}")
    except urllib.error.URLError as e:
        fail(5, f"{urllib.parse.urlsplit(url).netloc} unreachable: {e.reason}")
    except TimeoutError:
        fail(5, f"{urllib.parse.urlsplit(url).netloc} timed out")
    if len(body) > MAX_BYTES:
        fail(5, f"the photo is over {MAX_BYTES} bytes")
    return body


def search(query: str, key: str) -> dict:
    params = {
        "key": key,
        "q": query[:100],
        "image_type": "photo",
        "orientation": "horizontal",
        "safesearch": "true",
        "min_width": "1280",
        "per_page": "3",
    }
    hits = json.loads(get(API + "?" + urllib.parse.urlencode(params))).get("hits", [])
    if not hits:
        fail(4, f"no photo for {query!r}: try a broader query, or the app goes without one")
    return checked(hits[0])


def checked(hit: dict) -> dict:
    # The answer fills an href and a download: only Pixabay's own https pages and files pass.
    if not str(hit.get("pageURL", "")).startswith("https://pixabay.com/"):
        fail(5, "Pixabay's answer has no https://pixabay.com/ page for the photo")
    if not str(hit.get("largeImageURL", "")).startswith("https://"):
        fail(5, "Pixabay's answer has no https photo URL")
    return hit


def place(page: Path, hit: dict) -> None:
    text = page.read_text("utf-8")
    if not STAGE.search(text) or not CREDIT.search(text):
        fail(5, f'{page} has no slot: a <div class="stage" id="stage"> and a <span class="credit" id="credit">')
    text = STAGE.sub('<div class="stage photo" id="stage">', text, count=1)
    credit = (
        f'<span class="credit" id="credit">Photo: <a href="{html.escape(hit["pageURL"])}">'
        f"{html.escape(hit['user'])}</a>, Pixabay</span>"
    )
    text = CREDIT.sub(lambda _: credit, text, count=1)
    page.write_text(text, "utf-8")


def main() -> None:
    if len(sys.argv) != 3:
        fail(2, __doc__.split("\n\n")[1])
    query, static = sys.argv[1], Path(sys.argv[2])
    page = static / "index.html"
    if not page.is_file():
        fail(2, f"{page} not found: give the app's static folder")
    key = os.environ.get("PIXABAY_API_KEY", "")
    if not key:
        fail(3, "no image source here (PIXABAY_API_KEY is not set): the app goes without a photo")
    hit = search(query, key)
    photo = get(hit["largeImageURL"])
    if photo[:3] != b"\xff\xd8\xff":
        fail(5, "the download is not a JPEG")
    img = static / "img"
    img.mkdir(exist_ok=True)
    (img / "cover.jpg").write_bytes(photo)
    (img / "cover.txt").write_text(
        f"Photo: {hit['user']}, {hit['pageURL']}\n"
        f"Licence: {LICENCE}\n"
        f"Downloaded: {datetime.date.today().isoformat()}\n",
        "utf-8",
    )
    place(page, hit)
    print(json.dumps({"photo": "static/img/cover.jpg", "author": hit["user"], "source": hit["pageURL"], "tags": hit.get("tags", "")}))


if __name__ == "__main__":
    main()
