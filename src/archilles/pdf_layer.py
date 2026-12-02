"""What kind of text layer a PDF carries -- the test for "bundle first".

Scriptor is built for a PDF whose text is *set*: a publisher's file, a Word
export, a born-digital layer. Over a scan it reads what an OCR engine guessed,
and the bundle is only as good as that guess. So the routine bundles a PDF
first only when its layer is set text; everything else keeps the conventional
path until someone looks at it in the workshop.

A handful of pages spread over the volume are read, nothing is rendered:

  text     visible text on most sampled pages, no OCR layer under or over it
  ocr      the text is an invisible layer (render mode 3) or sits on a full-page
           image -- a scan with recognised text
  doubled  a visible layer and an invisible one at the same place; every line
           would stand twice (scriptor reports this too: "Two text layers")
  none     too little text to read: a scan without a layer, or plates
  error    the file does not open

The answer is cached per book with the file's size and mtime, so the probe
runs once per file and again only when the file changes.
"""
from __future__ import annotations

import json
from pathlib import Path

CLASSES = ("text", "ocr", "doubled", "none", "error")

_SAMPLE_PAGES = 6
_MIN_CHARS = 200        # a page with less is not read as a text page
_FULL_PAGE = 0.85       # an image covering this share of the page is a scan
_LAYER_MIN = 10         # spans per layer before two layers count


def _page_kind(page) -> str:
    raw = page.get_text("rawdict")
    seen, hidden = [], []
    seen_chars = hidden_chars = 0
    for block in raw["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            for s in line["spans"]:
                text = "".join(c["c"] for c in s["chars"]).strip()
                if not text:
                    continue
                if s.get("alpha", 255) == 0:
                    hidden.append(s["bbox"])
                    hidden_chars += len(text)
                else:
                    seen.append(s["bbox"])
                    seen_chars += len(text)
    if seen_chars + hidden_chars < _MIN_CHARS:
        return "none"
    if len(seen) > _LAYER_MIN and len(hidden) > _LAYER_MIN:
        import pymupdf
        vis = [pymupdf.Rect(b) for b in seen]
        over = sum(1 for b in hidden if any(pymupdf.Rect(b).intersects(v) for v in vis))
        if over * 2 > len(hidden):
            return "doubled"
    if hidden_chars > seen_chars:
        return "ocr"
    area = abs(page.rect)
    if area and any(abs(page.rect & info["bbox"]) / area >= _FULL_PAGE
                    for info in page.get_image_info()):
        return "ocr"
    return "text"


def classify(pdf: Path) -> str:
    """The text-layer class of one PDF (see the module docstring)."""
    try:
        import pymupdf
        with pymupdf.open(pdf) as doc:
            n = doc.page_count
            if n == 0:
                return "none"
            picks = sorted({min(n - 1, round(n * (i + 1) / (_SAMPLE_PAGES + 1)))
                            for i in range(_SAMPLE_PAGES)})
            kinds = [_page_kind(doc[i]) for i in picks]
    except Exception:
        return "error"
    if kinds.count("doubled") >= 2:
        return "doubled"
    read = [k for k in kinds if k != "none"]
    if len(read) * 2 < len(kinds):
        return "none"
    # Most read pages decide; a single scanned plate in a set book does not.
    return "text" if read.count("text") * 2 > len(read) else "ocr"


class LayerCache:
    """Per-book classes, kept beside the bundles (``scriptor/pdf_layer.json``)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.data: dict[str, dict] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.dirty = False

    def get(self, book_id: str, pdf: Path) -> str:
        try:
            st = Path(pdf).stat()
        except OSError:
            return "error"
        sig = [st.st_size, int(st.st_mtime)]
        hit = self.data.get(str(book_id))
        if hit and hit.get("sig") == sig:
            return hit["class"]
        cls = classify(Path(pdf))
        self.data[str(book_id)] = {"class": cls, "sig": sig}
        self.dirty = True
        return cls

    def save(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=0, sort_keys=True), encoding="utf-8")
        self.dirty = False
