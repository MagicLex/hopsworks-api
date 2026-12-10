# App images

Part of **hops-app**: read when an app's subject is a thing a photo shows. An app carries at most
one photo, the ground of its stage behind the output (hops-design "Layout: qualities, not a frame"). The app
serves it from `static/img/`: an app reaches no CDN, and the library forbids hotlinking.

## When

A photo when the app is about a physical subject: a place, a product, food, a trade, travel,
property, nature. None for a monitoring or operations board, a data or engineering tool, a
model's metrics, an agent chat, or when the user asked for no images. When in doubt, none: the
stage's tint already holds the space.

The query names the subject in two or three plain words (`vineyard rows`, `cargo ship`), never
"business", "data" or "technology". No photo with a recognisable person, a logo or a brand:
the licence restricts both.

## Place it

The page carries the slot: `<div class="stage" id="stage">` around the sheet and
`<span class="credit" id="credit" hidden>` in the foot. Then:

```bash
python3 <hops-app>/scripts/app_image.py "<query>" apps/<name>/static
```

It searches Pixabay, downloads the first horizontal photo to `static/img/cover.jpg`, writes its
source, author, licence and date to `static/img/cover.txt`, adds `photo` to the stage's class and
fills the credit. It prints the photo's tags: when they do not match the subject, run it again with a
better query, which replaces the photo. Exit 3 means this sandbox has no image source and 4 no
photo for the query: the app goes without one, and nothing else changes.

An app without the slot (the skeleton alone) takes it by hand, the same two elements as above.
An edit keeps the photo; a request to drop it removes `photo` from the stage's class, the
credit's text, and `static/img/cover.*`.

## Licence

Pixabay Content License: commercial use, no attribution required, no sale of the photo on its
own, no use that replicates Pixabay. The credit and `cover.txt` are kept anyway, so the source
of every image in an app stays known.
