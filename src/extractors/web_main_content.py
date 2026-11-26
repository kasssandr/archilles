"""The main content of a saved web page, via trafilatura.

A web snapshot carries the site around the text: menus, newsletter boxes,
"more from" lists, a Wayback banner. trafilatura separates the text from
that. Its default setting proved too strict on saved pages (it dropped half
of a translated encyclopedia article without a word); ``favor_recall``
kept the text and still removed the chrome. What it can still lose is
secondary text such as a video transcript under a post or an image
caption, so the caller compares it with its own reading and keeps that one
when trafilatura's is much shorter.

Without trafilatura installed this module reports ``None`` and the caller
keeps its own reading.
"""

from __future__ import annotations

import re
from typing import List, Optional

#: Markers of a page saved from the web, in the first bytes of the file.
_SNAPSHOT_MARKERS = (
    b'Page saved with SingleFile',   # Zotero Connector, SingleFile
    b'saved from url=',              # "Save page as" in Chrome/Edge/IE
)
_HEAD_BYTES = 8192

_EXTRACT_OPTIONS = dict(
    output_format='xml',
    favor_recall=True,
    include_comments=True,
    include_tables=True,
    include_images=True,
    # Not for the markup itself (the walker reads text only): without it
    # trafilatura kept 1,600 of 4,200 words of a translated article whose
    # paragraphs are full of inline spans; with it 3,800.
    include_formatting=True,
    include_links=False,
    with_metadata=False,
    deduplicate=False,
)

_HEADING_LEVEL = re.compile(r'h([1-6])')


def is_web_snapshot(raw: bytes) -> bool:
    """Whether the file says it is a page saved from the web."""
    head = raw[:_HEAD_BYTES]
    return any(marker in head for marker in _SNAPSHOT_MARKERS)


def _text(el) -> str:
    return ' '.join(''.join(el.itertext()).split())


def _walk(el, sections: List[dict]) -> None:
    """Append the paragraphs under ``el`` to ``sections``, in reading order."""
    def add(text: str) -> None:
        if text:
            sections[-1]['paras'].append(text)

    for child in el:
        tag = child.tag if isinstance(child.tag, str) else ''
        if tag == 'head':
            hit = _HEADING_LEVEL.fullmatch(child.get('rend') or '')
            heading = _text(child)
            sections.append({'level': int(hit.group(1)) if hit else 2,
                             'heading': heading or None, 'paras': []})
            add(heading)
        elif tag in ('p', 'quote', 'item', 'code'):
            add(_text(child))
        elif tag == 'graphic':
            add(' '.join((child.get('alt') or child.get('title') or '').split()))
        elif tag == 'row':
            add(' | '.join(_text(cell) for cell in child if _text(cell)))
        elif tag:
            _walk(child, sections)  # main, comments, list, table, div …
        add(' '.join((child.tail or '').split()))


def main_content_sections(raw: bytes) -> Optional[List[dict]]:
    """The page's text as ``[{level, heading, paras}, ...]``, or ``None``.

    ``None`` when trafilatura is not installed or finds no text.
    """
    try:
        import trafilatura
        from lxml import etree
    except ImportError:
        return None
    xml = trafilatura.extract(raw, **_EXTRACT_OPTIONS)
    if not xml:
        return None
    root = etree.fromstring(xml.encode('utf-8'))
    sections = [{'level': None, 'heading': None, 'paras': []}]
    _walk(root, sections)
    sections = [s for s in sections if s['paras']]
    return sections or None
