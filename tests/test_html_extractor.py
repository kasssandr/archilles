"""Tests for HTMLExtractor.

Regression guard: ``find_all(['p', ..., 'li'])`` used to match *every* nesting
level, so text inside deeply nested block elements was emitted once per
ancestor level. On real-world SingleFile snapshots this inflated the extracted
text 16x+ and filled the index with duplicate chunks (Zotero web snapshots).
"""

from pathlib import Path

from src.extractors.html_extractor import HTMLExtractor


def _extract(tmp_path: Path, html: str) -> str:
    p = tmp_path / "doc.html"
    p.write_text(html, encoding="utf-8")
    return HTMLExtractor().extract(p).full_text


def test_nested_block_tags_do_not_duplicate_text(tmp_path):
    """Text in a nested <li> must appear exactly once, not once per level."""
    html = (
        "<html><body>"
        "<ul><li>OUTER_ITEM"
        "<ul><li>INNER_UNIQUE_SENTENCE</li></ul>"
        "</li></ul>"
        "</body></html>"
    )
    full_text = _extract(tmp_path, html)
    assert full_text.count("INNER_UNIQUE_SENTENCE") == 1


def test_nested_blocks_preserve_all_text(tmp_path):
    """De-duplication must not drop text from outer or inner blocks."""
    html = (
        "<html><body>"
        "<ul><li>OUTER_ITEM"
        "<ul><li>INNER_UNIQUE_SENTENCE</li></ul>"
        "</li></ul>"
        "</body></html>"
    )
    full_text = _extract(tmp_path, html)
    assert "OUTER_ITEM" in full_text
    assert "INNER_UNIQUE_SENTENCE" in full_text


def test_deeply_nested_blocks_do_not_inflate(tmp_path):
    """Sharp guard: at arbitrary nesting depth the core text stays singular.

    Real SingleFile snapshots nest blocks dozens deep; the old extractor
    emitted the innermost text once per level (16x+ on real data).
    """
    depth = 20
    html = (
        "<html><body>"
        + "<ul><li>X" * depth
        + "CORE_SENTENCE"
        + "</li></ul>" * depth
        + "</body></html>"
    )
    full_text = _extract(tmp_path, html)
    assert full_text.count("CORE_SENTENCE") == 1


def test_flat_paragraphs_still_extracted(tmp_path):
    """Non-nested paragraphs and headings are extracted normally."""
    html = (
        "<html><body>"
        "<h1>Title Heading</h1>"
        "<p>First paragraph.</p>"
        "<p>Second paragraph.</p>"
        "</body></html>"
    )
    full_text = _extract(tmp_path, html)
    assert "Title Heading" in full_text
    assert "First paragraph." in full_text
    assert "Second paragraph." in full_text
    assert full_text.count("First paragraph.") == 1


# ── 5.8: bare text directly in <div>s, alongside real block tags ──────


def test_stray_div_text_is_appended_when_block_tags_exist(tmp_path):
    """Bare text in a <div> (no wrapping <p>/<h*>/<li>) used to be dropped
    whenever at least one real block tag existed elsewhere — the "no block
    tags at all" fallback only triggered when text_parts was fully empty."""
    html = (
        "<html><body>"
        "<p>Real paragraph.</p>"
        "<div>STRAY_DIV_TEXT</div>"
        "</body></html>"
    )
    full_text = _extract(tmp_path, html)
    assert "Real paragraph." in full_text
    assert "STRAY_DIV_TEXT" in full_text


def test_nested_stray_divs_are_not_double_counted(tmp_path):
    """A stray div nested inside another stray div must contribute its text
    once, not once per level (keeps the nested-block dedup intact)."""
    html = (
        "<html><body>"
        "<p>Real paragraph.</p>"
        "<div>OUTER_STRAY <div>INNER_STRAY</div></div>"
        "</body></html>"
    )
    full_text = _extract(tmp_path, html)
    assert full_text.count("INNER_STRAY") == 1
    assert "OUTER_STRAY" in full_text


def test_div_wrapping_a_paragraph_is_not_duplicated(tmp_path):
    """A <div> whose only content is a real block tag must not add its own
    (identical) text on top of the block tag's own extraction."""
    html = (
        "<html><body>"
        "<div><p>Wrapped paragraph text.</p></div>"
        "</body></html>"
    )
    full_text = _extract(tmp_path, html)
    assert full_text.count("Wrapped paragraph text.") == 1


def test_no_block_tags_at_all_still_uses_whole_document_fallback(tmp_path):
    """When there are no block tags anywhere, the existing whole-document
    fallback (not the stray-div fallback) must still apply."""
    html = "<html><body><div>ONLY_DIV_TEXT</div></body></html>"
    full_text = _extract(tmp_path, html)
    assert "ONLY_DIV_TEXT" in full_text


# ── inline markup, page chrome, sections ──────────────────────────────


def test_inline_markup_does_not_glue_words(tmp_path):
    html = "<html><body><p>Der <em>Codex</em> wurde <a href='x'>1890</a> gefunden.</p></body></html>"
    assert _extract(tmp_path, html) == "Der Codex wurde 1890 gefunden."


def test_inline_markup_inside_a_word_stays_one_word(tmp_path):
    html = "<html><body><p><i>Hamlet</i>'s <b>pre</b>fix</p></body></html>"
    assert _extract(tmp_path, html) == "Hamlet's prefix"


def test_site_chrome_is_dropped_but_article_header_and_footer_are_kept(tmp_path):
    html = (
        "<html><body>"
        "<header>SITE_MENU</header><nav>NAV_LINKS</nav>"
        "<article><header><h1>Artikeltitel</h1><p>Von A. Autor</p></header>"
        "<p>Text.</p><footer><p>1 Eine Anmerkung.</p></footer></article>"
        "<footer>COPYRIGHT</footer>"
        "</body></html>"
    )
    text = _extract(tmp_path, html)
    for kept in ("Artikeltitel", "Von A. Autor", "Text.", "1 Eine Anmerkung."):
        assert kept in text
    for dropped in ("SITE_MENU", "NAV_LINKS", "COPYRIGHT"):
        assert dropped not in text


def test_without_article_chrome_outside_sections_is_dropped(tmp_path):
    html = (
        "<html><body><header>SITE_MENU</header>"
        "<section><header><h2>Teil</h2></header><p>Inhalt.</p></section>"
        "<footer>COPYRIGHT</footer></body></html>"
    )
    text = _extract(tmp_path, html)
    assert "Teil" in text and "Inhalt." in text
    assert "SITE_MENU" not in text and "COPYRIGHT" not in text


def test_chunks_carry_their_headings(tmp_path):
    html = (
        "<html><head><title>Seite</title></head><body>"
        "<h1>Seitentitel</h1><p>Einleitung.</p>"
        "<h2>Erstes Kapitel</h2><p>Eins.</p>"
        "<h3>Ein Abschnitt</h3><p>Eins-a.</p>"
        "<h2>Zweites Kapitel</h2><p>Zwei.</p>"
        "</body></html>"
    )
    p = tmp_path / "doc.html"
    p.write_text(html, encoding="utf-8")
    chunks = HTMLExtractor().extract(p).chunks
    where = {c["text"].split("\n\n")[-1]: c["metadata"] for c in chunks}
    assert where["Einleitung."]["section_title"] == "Seitentitel"
    assert where["Eins."]["section_title"] == "Erstes Kapitel"
    assert where["Eins-a."]["section_title"] == "Ein Abschnitt"
    assert where["Zwei."]["section_title"] == "Zweites Kapitel"
    assert all(m["title"] == "Seite" for m in where.values())


def test_latin1_page_is_still_decoded(tmp_path):
    p = tmp_path / "doc.html"
    p.write_bytes("<html><body><p>Größere Übel für Gräber.</p></body></html>".encode("latin-1"))
    assert "Größere Übel für Gräber." in HTMLExtractor().extract(p).full_text


# ── empty article shells, web snapshots via trafilatura ───────────────


def test_an_empty_article_shell_is_passed_over(tmp_path):
    """Reddit sets an <article> and renders the post beside it."""
    body = " ".join(["Satz des Beitrags."] * 40)
    html = f"<html><body><article><span>Teilen</span></article><div><p>{body}</p></div></body></html>"
    assert "Satz des Beitrags." in _extract(tmp_path, html)


_SNAPSHOT_HEAD = "<!DOCTYPE html><html><!--\n Page saved with SingleFile \n url: https://example.org/a \n-->"


def _snapshot(paragraphs: int) -> str:
    text = "".join(
        f"<p>Absatz {i}: Die priesterlichen Abteilungen wurden in der rabbinischen "
        f"Literatur bewahrt und in Inschriften aus Synagogen erwähnt.</p>"
        for i in range(paragraphs))
    return (
        _SNAPSHOT_HEAD + "<head><title>Seite</title></head><body>"
        "<div class='menu'><a href='/'>Start</a> <a href='/k'>Kontakt</a> <a href='/n'>Newsletter abonnieren</a></div>"
        f"<div class='content'><h1>Priesterliche Abteilungen</h1>{text}</div>"
        "<div class='box'><p>Get our award-winning newsletter free to your inbox daily.</p></div>"
        "</body></html>"
    )


def test_web_snapshot_goes_through_trafilatura(tmp_path):
    import pytest
    pytest.importorskip("trafilatura")
    p = tmp_path / "snap.html"
    p.write_text(_snapshot(12), encoding="utf-8")
    result = HTMLExtractor().extract(p)
    assert "Absatz 11:" in result.full_text
    assert "award-winning newsletter" not in result.full_text
    assert any(c["metadata"]["section_title"] == "Priesterliche Abteilungen" for c in result.chunks)


def test_web_snapshot_keeps_own_reading_when_trafilatura_loses_text(tmp_path, monkeypatch):
    from src.extractors import html_extractor
    monkeypatch.setattr(
        html_extractor, "main_content_sections",
        lambda raw: [{"level": None, "heading": None, "paras": ["Absatz 0: nur ein Rest."]}])
    p = tmp_path / "snap.html"
    p.write_text(_snapshot(12), encoding="utf-8")
    assert "Absatz 11:" in HTMLExtractor().extract(p).full_text


def test_page_without_snapshot_marker_skips_trafilatura(tmp_path, monkeypatch):
    from src.extractors import html_extractor
    def fail(raw):
        raise AssertionError("trafilatura must not run")
    monkeypatch.setattr(html_extractor, "main_content_sections", fail)
    html = _snapshot(3).replace("Page saved with SingleFile", "")
    p = tmp_path / "page.html"
    p.write_text(html, encoding="utf-8")
    assert "Absatz 2:" in HTMLExtractor().extract(p).full_text
