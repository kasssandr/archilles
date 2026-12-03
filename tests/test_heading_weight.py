"""A heading opens a chapter only where its evidence carries one.

A line Scriptor set as a heading on type alone, with a sign against it, is a
section title; the chapter before it goes on. A bundle whose sidecar lists no
evidence keeps the old reading: every heading counts.
"""

import json

from src.extractors.scriptor_extractor import ScriptorExtractor

MASTER = """---
format_version: 0.7.0
chunking_strategy: scientific
---

# Erstes Kapitel

{a}

# modern authors 279

{b}

# Zweites Kapitel

{c}
"""


def _words(tag, n=30):
    return " ".join(f"{tag}{i}." for i in range(n))


def _heading(title, *sources):
    return {"depth": 1, "designator": "", "scheme": "", "title": title, "page": None,
            "pos": None, "anchor": None, "region": None,
            "sources": [{"source": s.lstrip("-"), "why": "", **({"against": True} if s[0] == "-" else {})}
                        for s in sources]}


def _metas(tmp_path, evidence):
    path = tmp_path / "book.md"
    path.write_text(MASTER.format(a=_words("alpha"), b=_words("beta"), c=_words("gamma")),
                    encoding="utf-8")
    payload = {"version": 1, "chapter_level": 1, "schemes": [],
               "headings": [_heading("Erstes Kapitel", "contents"),
                            _heading("modern authors 279", "typography", "-runs-on"),
                            _heading("Zweites Kapitel", "outline")],
               "unplaced": [], "rejected": []}
    if evidence:
        payload["evidence"] = 1
    (tmp_path / "book.md.structure.json").write_text(json.dumps(payload), encoding="utf-8")
    return [c["metadata"] for c in
            ScriptorExtractor(chunk_size=400, overlap=0, section_cut="chapter").extract(path).chunks]


def test_a_weak_heading_stays_in_the_chapter_before(tmp_path):
    metas = _metas(tmp_path, evidence=True)
    chapters = [m.get("chapter") for m in metas]
    # no chapter of its own, and no cut: its text runs on in the first chapter
    assert chapters == ["Erstes Kapitel", "Zweites Kapitel"]


def test_without_evidence_every_heading_counts(tmp_path):
    metas = _metas(tmp_path, evidence=False)
    assert "modern authors 279" in [m.get("chapter") for m in metas]
