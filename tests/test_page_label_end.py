"""P-B3: a chunk over a page turn names both pages ("87–88"), a chunk on one page one."""

from src.archilles.engine.core import ArchillesRAG
from src.calibre_mcp.server import citation_page
from src.extractors.scriptor_extractor import ScriptorExtractor

MASTER = """---
format_version: 0.7.0
chunking_strategy: scientific
---

[p. 87]

# Erstes Kapitel

{a} [p. 88] {b}
"""


def _chunks(tmp_path, a_words, b_words, size=40):
    a = " ".join(f"alpha{i}." for i in range(a_words))
    b = " ".join(f"beta{i}." for i in range(b_words))
    path = tmp_path / "book.md"
    path.write_text(MASTER.format(a=a, b=b), encoding="utf-8")
    return [c["metadata"] for c in
            ScriptorExtractor(chunk_size=size, overlap=0).extract(path).chunks]


def test_a_chunk_over_the_page_turn_names_both_pages(tmp_path):
    metas = _chunks(tmp_path, 5, 5, size=200)
    spanning = [m for m in metas if m["page_label"] == "87"]
    assert spanning and spanning[0]["page_label_end"] == "88"
    assert spanning[0]["page_end"] is not None


def test_a_chunk_on_one_page_has_no_end(tmp_path):
    metas = _chunks(tmp_path, 5, 5, size=200)
    assert all(m["page_label_end"] is None for m in metas if m["page_label"] == "88")


def test_citation_reads_the_range():
    assert citation_page({"page_label": "87", "page_label_end": "88"})["page"] == "87–88"
    assert citation_page({"page_label": "87", "page_label_end": ""})["page"] == "87"
    assert ArchillesRAG._resolve_page_info({"page_label": "87", "page_label_end": "88",
                                            "label_source": "printed"})[0] == "87–88"
    assert ArchillesRAG._resolve_page_info({"page_label": "87"})[0] == "87"
