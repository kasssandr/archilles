"""HTML text extractor."""

import re
from pathlib import Path
from typing import List, Optional

from bs4 import BeautifulSoup
import chardet

from .base import BaseExtractor
from .html_blocks import blocks
from .models import ExtractedText, ChunkMetadata
from .exceptions import ExtractionError
from .web_main_content import is_web_snapshot, main_content_sections

# Never content.
_DROP_TAGS = ['script', 'style', 'noscript', 'template']
# Site chrome when it stands beside the content (menu bar, cookie notice,
# copyright line). Inside an <article> a <header> holds title, author and
# date, and a <footer> often the notes, so those are kept there.
_CHROME_TAGS = ['nav', 'header', 'footer']
_HEADING_TAGS = ['h1', 'h2', 'h3', 'h4', 'h5', 'h6']
# An <article>/<main> with less of the page's words than this is a shell.
_MIN_ROOT_SHARE = 0.2
# trafilatura's text of a snapshot is kept from this share of the own
# reading's words on; below it, it cut text and not only the site chrome.
_MIN_MAIN_CONTENT_SHARE = 0.5

# Placed at the start of each heading so that the paragraph list reports it.
_HEADING_OPEN, _HEADING_CLOSE = chr(0xE004), chr(0xE005)
_HEADING_SENTINEL_RE = re.compile(
    re.escape(_HEADING_OPEN) + r"(\d)" + re.escape(_HEADING_CLOSE))


def _decode(raw: bytes) -> str:
    """The page as text: UTF-8 if it is valid UTF-8, else chardet's guess.

    Web snapshots are mostly UTF-8 and often megabytes of inlined images;
    chardet over the whole file took about a second per 300 KB. It now sees
    only the start of a file that is not UTF-8.
    """
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        pass
    # chardet returns {'encoding': None} when unsure — use `or` (2.6)
    encoding = chardet.detect(raw[:65536]).get('encoding') or 'utf-8'
    try:
        return raw.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return raw.decode('utf-8', errors='ignore')


def _content_root(soup: BeautifulSoup):
    """The element that holds the page's text, and whether it is the whole page.

    A single outermost <article> is the text; failing that a single <main>;
    failing both the body, from which the site chrome is then removed. An
    article or main that holds almost none of the page's words is a shell
    (Reddit renders its posts outside the <article> it sets) and is passed
    over.
    """
    body = soup.body or soup
    page_words = len(body.get_text(' ').split())

    def holds_the_text(el) -> bool:
        return len(el.get_text(' ').split()) >= _MIN_ROOT_SHARE * page_words

    articles = [a for a in soup.find_all('article') if not a.find_parent('article')]
    if len(articles) == 1 and holds_the_text(articles[0]):
        return articles[0], False
    mains = soup.find_all('main')
    if len(mains) == 1 and holds_the_text(mains[0]):
        return mains[0], False
    return body, True


def _strip(root, whole_page: bool) -> None:
    for element in root.find_all('nav'):
        element.decompose()
    if whole_page:
        for element in root.find_all(_CHROME_TAGS):
            if not element.find_parent(['article', 'section']):
                element.decompose()


def _sections(paragraphs: List[tuple]) -> List[dict]:
    """Cut the paragraphs at headings: ``[{level, heading, paras}, ...]``.

    Text before the first heading is a section without one. The heading
    stays the first paragraph of its section, so it is searched with it.
    """
    sections = [{'level': None, 'heading': None, 'paras': []}]
    for text, marks in paragraphs:
        if marks:
            sections.append({'level': marks[0][0], 'heading': text or None, 'paras': []})
        if text:
            sections[-1]['paras'].append(text)
    return [s for s in sections if s['paras']]


def _words(sections: List[dict]) -> int:
    return sum(len(p.split()) for s in sections for p in s['paras'])


def _prefer_main_content(raw: bytes, own: List[dict]) -> List[dict]:
    """trafilatura's reading of a web snapshot, unless it lost too much.

    Below ``_MIN_MAIN_CONTENT_SHARE`` of the own reading's words it dropped
    more than the site chrome, and the own reading is kept.
    """
    main = main_content_sections(raw)
    if main and _words(main) >= _MIN_MAIN_CONTENT_SHARE * _words(own):
        return main
    return own


class HTMLExtractor(BaseExtractor):
    """Extract text from HTML files, preserving structure."""

    SUPPORTED_EXTENSIONS = {'.html', '.htm', '.xhtml', '.xml'}

    def supports(self, file_path: Path) -> bool:
        """Check if file is HTML."""
        return file_path.suffix.lower() in self.SUPPORTED_EXTENSIONS

    def extract(self, file_path: Path) -> ExtractedText:
        """
        Extract text from HTML file.

        - Takes the page's article (or main) and drops scripts, styles and
          the site chrome around it
        - A page saved from the web (SingleFile, "save page as") goes
          through trafilatura, which separates text from site chrome far
          better; its reading is kept unless it is under half of the own
        - One paragraph per block element; inline markup (links, italics)
          joins the words around it
        - Cuts the text at headings: each chunk carries the heading above it
          as ``section_title``. No ``chapter``: on real pages the outline
          levels are as often the sidebar's as the article's
        - Detects the encoding

        Args:
            file_path: Path to HTML file

        Returns:
            ExtractedText object
        """
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        try:
            with open(file_path, 'rb') as f:
                raw_data = f.read()

            html_content = _decode(raw_data)

            soup = BeautifulSoup(html_content, 'html.parser')
            title_tag = soup.find('title')
            page_title = ' '.join(title_tag.get_text().split()) if title_tag else None
            for element in soup(_DROP_TAGS):
                element.decompose()

            root, whole_page = _content_root(soup)
            _strip(root, whole_page)
            for heading in root.find_all(_HEADING_TAGS):
                heading.insert(0, f"{_HEADING_OPEN}{heading.name[1]}{_HEADING_CLOSE}")

            sections = _sections(blocks(root, _HEADING_SENTINEL_RE))
            if is_web_snapshot(raw_data):
                sections = _prefer_main_content(raw_data, sections)
            toc = [{'title': s['heading'], 'level': s['level']}
                   for s in sections if s['heading']]

            chunks = []
            for section in sections:
                base_metadata = ChunkMetadata(
                    source_file=str(file_path),
                    format='html',
                    title=page_title,
                    section_title=section['heading'],
                )
                chunks.extend(self._create_chunks('\n\n'.join(section['paras']), base_metadata))

            full_text = '\n\n'.join('\n\n'.join(s['paras']) for s in sections)

            extraction_metadata = self._create_extraction_metadata(
                file_path=file_path,
                format_name='html',
                extraction_time=0,
                total_chars=len(full_text),
                total_words=len(full_text.split()),
                total_chunks=len(chunks),
            )

            return ExtractedText(
                full_text=full_text,
                chunks=chunks,
                metadata=extraction_metadata,
                toc=toc,
            )

        except Exception as e:
            raise ExtractionError(f"Failed to extract HTML: {e}") from e
