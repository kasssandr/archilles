"""Paragraphs of an HTML tree, shared by the EPUB and the HTML extractor."""

from typing import Any, List, Optional
import re

# Elements that end a paragraph. Everything else -- span, i, em, a, small caps,
# a drop cap -- is inline: its text belongs to the words around it. Joining
# every string of the tree with a paragraph break instead cut "T<span>HERE"
# into "T" and "HERE" and made each italic phrase a paragraph of its own
# (Berlinski, Human Nature [3084]).
BLOCK_TAGS = frozenset({
    'address', 'article', 'aside', 'blockquote', 'body', 'br', 'caption', 'dd',
    'details', 'div', 'dl', 'dt', 'figcaption', 'figure', 'footer', 'h1', 'h2',
    'h3', 'h4', 'h5', 'h6', 'header', 'hgroup', 'hr', 'html', 'li', 'main', 'nav',
    'ol', 'p', 'pre', 'section', 'summary', 'table', 'tbody', 'td', 'tfoot', 'th',
    'thead', 'tr', 'ul',
})


def block_of(string) -> Any:
    """The nearest block element around a string of the tree."""
    el = string.parent
    while el is not None and getattr(el, 'name', None) not in BLOCK_TAGS:
        el = el.parent
    return el


def blocks(root, sentinel_re: Optional['re.Pattern'] = None) -> List[tuple]:
    """The paragraphs of an element: ``[(text, [(sentinel id, offset)]), ...]``.

    Consecutive strings under the same block element are one paragraph,
    joined without a separator (the markup between them carries its own
    spaces) and with runs of whitespace collapsed. A ``<br>`` ends the
    paragraph it stands in. Strings matching ``sentinel_re`` are taken out of
    the text and reported with the paragraph they stood in, so that a split
    can fall on its beginning; ``offset`` is how much of the paragraph's
    text came before the sentinel (0 at its start; more for a page break
    mid-paragraph).
    """
    from bs4 import (Comment, Declaration, Doctype, NavigableString,
                     ProcessingInstruction, Tag)
    skipped = (Comment, Declaration, Doctype, ProcessingInstruction)

    out: List[tuple] = []
    parts: List[str] = []
    marks: List[int] = []
    current = None

    def flush() -> None:
        text = ' '.join(''.join(parts).split())
        if text or marks:
            out.append((text, list(marks)))
        parts.clear()
        marks.clear()

    for node in root.descendants:
        if isinstance(node, Tag):
            if node.name == 'br':
                flush()
                current = None
            continue
        if not isinstance(node, NavigableString) or isinstance(node, skipped):
            continue
        block = block_of(node)
        if block is not current:
            flush()
            current = block
        hit = sentinel_re.fullmatch(str(node)) if sentinel_re else None
        if hit:
            marks.append((int(hit.group(1)), len(' '.join(''.join(parts).split()))))
        else:
            parts.append(str(node))
    flush()
    return out
