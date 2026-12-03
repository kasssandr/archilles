"""Extractor for Scriptor bundles: a prepared master and its pagination sidecar.

A master is Markdown in the prepared format (archilles-scriptor,
docs/PREPARED_FORMAT_SPEC.md): page markers carrying the printed label, region
markers naming front matter and apparatus, footnote anchors with their
definitions collected at the end. Scriptor has done what the PDF path guesses
at -- running heads removed, paragraphs reflowed across pages, notes bound to
their anchors -- so this extractor reads and cuts, nothing more.

The grammar is Scriptor's and is read through ``scriptor.document``; nothing
here parses a page or region marker itself. What is Archilles' own is the
mapping onto its chunk metadata: region to section_type, sidecar page to
page_number, and how a chunk is composed under the chunking strategy the master
declares (spec §4.1).
"""

from __future__ import annotations

import bisect
import itertools
import re
import time
from dataclasses import dataclass
from pathlib import Path

from scriptor.document import Bundle, ParsedDoc, load_bundle, region_at
from scriptor.reflow.pagelabel import PAGE_MARKER_RE
from scriptor.reflow.regions import APPARATUS, region_of_heading
from scriptor.structure import Tree, is_packaging

from src.archilles.book_files import is_scriptor_master
from src.archilles.constants import SectionType
from .base import BaseExtractor
from .exceptions import ExtractionError
from .language_detector import LanguageDetector
from .models import ChunkMetadata, ExtractedText

# The spec's major version this reader understands. Minor versions are additive
# and read under the spec's tolerance rules (unknown region -> running text,
# unknown label source passed through, unknown field ignored); a new major is
# refused, never indexed on a guess (spec §11).
SUPPORTED_SPEC_MAJOR = 0

_FRONT_MATTER_REGIONS = frozenset({'front-matter', 'contents'})

# The anchor after the first marker of a page a TOC links to (spec §4.2).
_PAGE_ANCHOR_RE = re.compile(r"\{#p-[^}]*\}")
# Literal * and _ are backslash-escaped in the master (spec §4.5).
_ESCAPE_RE = re.compile(r"\\([*_])")
_HEADING_RE = re.compile(r"(#{1,6})[ \t]+(?=\S)")
# A footnote anchor standing as a word of its own (spec §4.3).
_ANCHOR_WORD_RE = re.compile(r"\[\^\d+\]")
_PARA_BREAK_RE = re.compile(r"\n[ \t]*\n\s*")
_WORD_RE = re.compile(r"\S+")
# Where a chunk must end (IndexRecipe.section_cut).
_CUTS = ('heading', 'chapter')


def region_to_section_type(region: str) -> str:
    """Archilles' reading of a region name (spec §4.4).

    Apparatus leaves the default search, and so do front matter and the table
    of contents, as on the EPUB and PDF paths. Everything else is running text:
    ``main``, unmarked text, ``preface`` -- the spec's rule, confirmed by the
    user on 2026-09-10, acknowledgements under a preface included -- and any
    name this reader does not know, which the spec says to read as running text.
    """
    if region in APPARATUS:
        return SectionType.BACK_MATTER
    if region in _FRONT_MATTER_REGIONS:
        return SectionType.FRONT_MATTER
    return SectionType.MAIN_CONTENT


def region_of_title(title: str | None) -> str | None:
    """The region a heading or contents title names, or None (outline B7).

    Scriptor's vocabulary, so that a title means the same on every path:
    the whole line must be a region heading (``Literatur und
    Mehrsprachigkeit`` is a chapter), with the tolerance for qualifiers and
    complements that G7 measured (``Index of Modern Authors``). Title pages,
    covers and colophons carry no region word -- Scriptor names them from
    the page, not the title -- so the packaging words stand in for that.
    """
    if not title or not title.strip():
        return None
    region = region_of_heading(title)
    if region is None and is_packaging(title):
        region = 'front-matter'
    return region


def node_regions(tree: Tree) -> list[str | None]:
    """The region each node of an outline lies in (outline B7/B8).

    Its own (``Node.region``) where its title names one, else its parent's;
    inside an apparatus a node may only name another apparatus -- under
    "Anmerkungen" a "Vorwort" holds the notes to the preface.
    """
    out: list[str | None] = []
    for i, node in enumerate(tree.nodes):
        ancestors = tree.ancestors(i)
        parent = out[ancestors[0]] if ancestors else None
        own = node.region
        if own is not None and (parent not in APPARATUS or own in APPARATUS):
            out.append(own)
        else:
            out.append(parent if parent is not None else own)
    return out


@dataclass(frozen=True)
class _Page:
    """The address a stretch of text is cited under."""
    label: str | None = None
    pos: int = 0                  # physical page; 0 where no sidecar says
    source: str | None = None     # the sidecar's witness for the label


@dataclass(frozen=True)
class _Unit:
    """One paragraph of the full text, with the definitions bound to it.

    ``chapter``, ``section_title`` and ``section`` are what the outline tree
    says of the heading the paragraph stands under (``Tree.fields_of``);
    ``cuts`` are the keys a chunk may not run across, one per section cut.
    """
    start: int
    end: int
    region: str
    chapter: str | None
    section_title: str | None
    section: str | None
    cuts: dict[str, tuple]


class _Composition:
    """The full text as the index sees it, and the address of every position in it."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self.length = 0
        self.units: list[_Unit] = []
        self.headings: list[tuple[int, int, str]] = []   # (offset, level, title)
        self._offsets: list[int] = []
        self._pages: list[_Page] = []

    def add(self, text: str) -> int:
        """Append a paragraph; return where it starts."""
        if self._parts:
            self._parts.append('\n\n')
            self.length += 2
        start = self.length
        self._parts.append(text)
        self.length += len(text)
        return start

    def mark(self, offset: int, page: _Page) -> None:
        """From ``offset`` on, the text is on ``page``."""
        i = bisect.bisect_right(self._offsets, offset)
        self._offsets.insert(i, offset)
        self._pages.insert(i, page)

    def page_at(self, offset: int) -> _Page:
        i = bisect.bisect_right(self._offsets, offset) - 1
        return self._pages[i] if i >= 0 else _Page()

    @property
    def text(self) -> str:
        return ''.join(self._parts)


class ScriptorExtractor(BaseExtractor):
    """Read a Scriptor master, and the pagination sidecar beside it, into chunks."""

    def __init__(self, chunk_size: int = 512, overlap: int = 128,
                 section_cut: str = 'heading') -> None:
        super().__init__(chunk_size=chunk_size, overlap=overlap)
        if section_cut not in _CUTS:
            raise ValueError(f"section_cut must be one of {_CUTS}, not {section_cut!r}")
        self.section_cut = section_cut

    def supports(self, file_path: Path) -> bool:
        """A Scriptor master: Markdown whose metadata block names a format_version."""
        return is_scriptor_master(file_path)

    def extract(self, file_path: Path) -> ExtractedText:
        file_path = Path(file_path)
        started = time.time()
        try:
            bundle = load_bundle(file_path)
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise ExtractionError(f"Cannot read Scriptor bundle {file_path.name}: {e}") from e
        if bundle is None:
            raise ExtractionError(f"{file_path.name} is not a Scriptor master: no format_version")
        _check_version(bundle.format_version, file_path)

        doc = bundle.doc   # the parse bundle.headings' offsets refer to
        comp, orphans = _compose(bundle, doc, scientific=bundle.chunking_strategy == 'scientific')
        full_text = comp.text
        chunks = self._chunks(comp, full_text, file_path, bundle.format_version)

        metadata = self._create_extraction_metadata(
            file_path=file_path,
            format_name='scriptor',
            extraction_time=time.time() - started,
            total_chars=len(full_text),
            total_words=len(full_text.split()),
            total_chunks=len(chunks),
        )
        if orphans:
            metadata.warnings.append(
                f"{orphans} footnote definition(s) without an anchor, appended at the end")
        toc = [
            {'level': level, 'title': title,
             'page': comp.page_at(offset).pos, 'page_label': comp.page_at(offset).label}
            for offset, level, title in comp.headings
        ]
        return ExtractedText(full_text=full_text, chunks=chunks, metadata=metadata, toc=toc)

    def _chunks(self, comp: _Composition, full_text: str, file_path: Path,
                producer_version: str) -> list[dict]:
        chunks = []
        for units in _sections(comp.units, self.section_cut):
            starts = [u.start for u in units]
            for start, end in self._spans(full_text, units):
                page = comp.page_at(start)
                last = comp.page_at(max(start, end - 1))
                ends_elsewhere = (last.pos, last.label) != (page.pos, page.label)
                # The chunk is addressed by its first character: its page, and
                # the heading it stands under (under the chapter cut a chunk
                # may open in any section of its chapter).
                here = units[max(0, bisect.bisect_right(starts, start) - 1)]
                meta = ChunkMetadata(
                    source_file=str(file_path),
                    format='scriptor',
                    page=page.pos,
                    page_label=page.label,
                    page_end=last.pos if ends_elsewhere else None,
                    page_label_end=(last.label or None) if ends_elsewhere else None,
                    label_source=page.source,
                    chapter=here.chapter,
                    section=here.section,
                    section_title=here.section_title,
                    section_type=region_to_section_type(here.region),
                    region=here.region,
                    producer_version=producer_version,
                    char_start=start,
                    char_end=end,
                )
                chunks.append({'text': full_text[start:end], 'metadata': meta.__dict__})

        self._add_window_text(chunks, full_text, 500)
        if LanguageDetector.is_available():
            chunks = LanguageDetector.detect_for_chunks(chunks)
        return chunks

    def _spans(self, text: str, units: list[_Unit]) -> list[tuple[int, int]]:
        """Chunk boundaries over one section, as (start, end) offsets into ``text``.

        Whole paragraphs are gathered up to chunk_size, as ``_create_chunks``
        does; a paragraph longer than that is cut at the last sentence end that
        keeps 40 % of the window, as ``_split_para_by_words`` does. Each chunk
        after the first opens with the last sentences of the one before, up to
        ``overlap`` tokens, as on the PDF path. Offsets rather than strings: every
        chunk is a slice of the full text, so its first character -- the one
        whose page is the chunk's address -- is known exactly.
        """
        words = [m.span() for m in _WORD_RE.finditer(text, units[0].start, units[-1].end)]
        if not words:
            return []
        starts = [w[0] for w in words]
        breaks = [bisect.bisect_left(starts, u.end) for u in units]   # word index after each unit
        max_words = max(1, int(self.chunk_size / 1.3))
        overlap_words = max(0, int(self.overlap / 1.3))

        spans = []
        first = new = 0          # first word of the chunk; first word not in any chunk yet
        while new < len(words):
            i = bisect.bisect_right(breaks, new + max_words) - 1
            if i >= 0 and breaks[i] > new:
                end = breaks[i]
            else:
                end = _cut(text, words, new, min(len(words), new + max_words))
            spans.append((words[first][0], words[end - 1][1]))
            if end >= len(words):
                break
            first = _overlap_start(text, words, new, end, overlap_words)
            new = end
        return spans


def _check_version(version: str, path: Path) -> None:
    major = version.split('.', 1)[0]
    if not major.isdigit() or int(major) != SUPPORTED_SPEC_MAJOR:
        raise ExtractionError(
            f"{path.name}: prepared-format version {version} is not readable here "
            f"(this reader supports {SUPPORTED_SPEC_MAJOR}.x) -- refused, not guessed")


def _compose(bundle: Bundle, doc: ParsedDoc, *, scientific: bool) -> tuple[_Composition, int]:
    """Clean the body paragraph by paragraph and note where every page begins.

    Returns the composition and the number of definitions without an anchor.
    """
    body = doc.body
    marks = _effective_marks(bundle, doc)
    notes = sorted((f for f in doc.footnotes if f.anchor_offset is not None),
                   key=lambda f: f.anchor_offset)
    comp = _Composition()
    outline = _Outline(bundle)
    mi = ni = 0
    region: str | None = None
    frame = 0                          # counts the runs of one region
    node: int | None = None            # the outline node the text stands under
    # The '#' titles in force, as the heading cut has always read them: a chunk
    # ends where the level-1 title or the last deeper one changes.
    hash_chapter = hash_section = None
    heading_run: int | None = None     # start of the headings still waiting for their page
    # The units wait for the tree: it holds only the headings this reading
    # meets as headings, which is known when the body has been read.
    pending: list[tuple] = []

    def unit(start: int, end: int) -> None:
        pending.append((start, end, region or '', node, (region, hash_chapter, hash_section)))

    for ps, pe in _paragraphs(body):
        if (here := region_at(doc, ps)) != region:
            # A region is a new frame; the last chapter heading does not govern it.
            region, node, hash_chapter, hash_section = here, None, None, None
            frame += 1

        inner = []
        while mi < len(marks) and marks[mi][0] < pe:
            inner.append(marks[mi])
            mi += 1
        text, changes = _clean(body, ps, pe, inner)

        heading = _HEADING_RE.match(text)
        if heading:
            cut = heading.end()
            text = text[cut:]
            changes = [(max(0, off - cut), page) for off, page in changes]
            level, title = len(heading.group(1)), text.split('\n', 1)[0].strip()
            if level == 1:
                hash_chapter, hash_section = title, None
            else:
                hash_section = title
            found = outline.node_in(ps, pe, frame)
            if found is not None:
                node = found

        if scientific:
            mine = []
            while ni < len(notes) and notes[ni].anchor_offset < pe:
                mine.append(notes[ni])
                ni += 1
            if mine:
                text, changes = _place_notes(text, changes, mine)

        if not text:
            # A paragraph that was nothing but a marker: its page still turns.
            for _, page in changes:
                comp.mark(comp.length, page)
            continue

        start = comp.add(text)
        unit(start, comp.length)
        for i, (off, page) in enumerate(changes):
            # Scriptor keeps a page marker out of a heading and sets it before
            # the next block instead ("A pending page marker is NOT pulled into
            # the heading", reflow/core.py): a heading that opens a page stands
            # before that page's marker. The marker opening the block after a
            # heading therefore addresses the heading too.
            at = heading_run if (i == 0 and off == 0 and heading_run is not None) else start + off
            comp.mark(at, page)
        if heading:
            comp.headings.append((start, level, title))
            if heading_run is None:
                heading_run = start
        else:
            heading_run = None

    orphans = [f for f in doc.footnotes if f.anchor_offset is None] if scientific else []
    if orphans:
        # Only a user edit leaves a definition without its anchor (Scriptor gives
        # hanging notes a synthetic one, spec §4.3). Kept rather than dropped.
        start = comp.add('\n\n'.join(f"[^{f.ident}]: {_plain(f.definition)}" for f in orphans))
        unit(start, comp.length)

    outline.build()
    for start, end, reg, at, heading_key in pending:
        chapter, section_title, section = outline.fields(at)
        comp.units.append(_Unit(start, end, reg, chapter, section_title, section, {
            'heading': heading_key,
            'chapter': (heading_key[0], outline.chapter_node(at)),
        }))
    return comp, len(orphans)


class _Outline:
    """The bundle's headings as Scriptor's outline tree (outline B6).

    Depths from the structure sidecar where it lists the master's headings,
    else from the hashes (``Bundle.heading_depths``); the chapter level the
    sidecar declares, else the tree's own reading -- the derivation the EPUB
    and PDF paths use, not a second one.

    The tree holds the headings that open a paragraph, the ones this reader
    has always taken for headings; a '#' line inside a paragraph (a
    bibliography line the producer misread) stays text and governs nothing.
    Node numbers handed out while reading are the bundle's heading indices,
    and ``build`` maps them onto the tree.
    """

    def __init__(self, bundle: Bundle) -> None:
        self._heads = bundle.headings
        self._depths = bundle.heading_depths()
        self._starts = [h.start for h in self._heads]
        self._declared = bundle.chapter_level
        # Whether each heading's evidence may open a chapter; None where the
        # sidecar lists none (an older bundle): then every heading may.
        weigh = getattr(bundle, "heading_bears_chapter", None)
        self._bears = weigh() if weigh else None
        self._next = 0
        self._used: list[int] = []
        self._index: dict[int, int] = {}
        self._frames: list[int] = []      # the region run each used heading stands in
        self._frame_of: dict[int, int] = {}
        self.tree: Tree | None = None
        self.level = 1

    def node_in(self, start: int, end: int, frame: int) -> int | None:
        """The heading whose line opens the paragraph body[start:end], in reading
        order; ``frame`` numbers the run of one region it stands in."""
        while self._next < len(self._starts) and self._starts[self._next] < start:
            self._next += 1
        if self._next < len(self._starts) and self._starts[self._next] < end:
            self._next += 1
            self._used.append(self._next - 1)
            self._frame_of[self._next - 1] = frame
            return self._next - 1
        return None

    def build(self) -> None:
        if not self._used:
            return
        self._index = {k: i for i, k in enumerate(self._used)}
        self._frames = [self._frame_of[k] for k in self._used]
        self.tree = Tree.from_headings(((self._depths[k], self._heads[k].text) for k in self._used),
                                       region_of=region_of_heading)
        self.level = self._declared or self.tree.chapter_level() or 1

    def fields(self, heading: int | None) -> tuple[str | None, str | None, str | None]:
        """chapter, section_title and section of the bundle's ``heading``."""
        if heading is None or self.tree is None:
            return None, None, None
        node = self._index[heading]
        f = self.tree.fields_of(node, self.level)
        chapter = _plain(f.chapter) or None
        section_title = f.section_title
        if chapter is not None and self._foreign(self._on_level(node), node):
            chapter = None
        elif chapter is not None and self._bears is not None:
            opener = self._on_level(node)
            held = self._holder(opener, node)
            if held != opener:
                chapter = _plain(self.tree.nodes[held].text) or None if held is not None else None
                if opener == node:
                    section_title = self.tree.nodes[node].text
        # The tree reads the master's '#' lines as written; the index reads
        # titles as the text has them, escapes resolved (spec §4.5).
        return chapter, _plain(section_title) or None, f.section or None

    def chapter_node(self, heading: int | None) -> int | None:
        """The tree node that opens the chapter the bundle's ``heading`` lies
        in: its ancestor-or-self on the chapter level or above
        (``Tree.fields_of``'s rule); where that one lies in another region,
        the outermost ancestor-or-self in its own region."""
        if heading is None or self.tree is None:
            return None
        node = self._index[heading]
        found = self._on_level(node)
        if not self._foreign(found, node):
            if self._bears is not None:
                held = self._holder(found, node)
                return held if held is not None else found
            return found
        chain = [node] + self.tree.ancestors(node)
        return [j for j in chain if not self._foreign(j, node)][-1]

    def _holder(self, opener: int, node: int) -> int | None:
        """The chapter ``opener`` stands for once the evidence is weighed: itself
        where it bears a chapter, else the nearest bearing chapter heading before
        it in the same region run -- a line set like a heading without the
        volume's division behind it does not end the chapter it stands in.
        None where no such heading precedes it."""
        if self._bears[self._used[opener]]:
            return opener
        for j in range(opener - 1, -1, -1):
            if (self.tree.nodes[j].depth <= self.level and self._bears[self._used[j]]
                    and not self._foreign(j, node)):
                return j
        return None

    def _on_level(self, node: int) -> int:
        chain = [node] + self.tree.ancestors(node)
        return next((j for j in chain if self.tree.nodes[j].depth <= self.level), node)

    def _foreign(self, ancestor: int, node: int) -> bool:
        """A region is a new frame: a chapter heading in front of it does not
        govern it -- not across front matter into a main text whose chapters
        stand a level deeper, nor across a block of notes into the text after."""
        return self._frames[ancestor] != self._frames[node]


def _effective_marks(bundle: Bundle, doc: ParsedDoc) -> list[tuple[int, int, _Page]]:
    """The page markers that turn the page, as (start, end, page) in body offsets.

    With sidecar pages, a marker the sidecar does not resolve is book text that
    looks like one ("Midrash Tanhuma B 1 [p. 73, ed. Buber]") and turns nothing;
    it stays in the text. Without them the two cannot be told apart, and every
    marker counts. Labels repeat in volumes in parts, so markers are resolved by
    position, not by label.
    """
    body = doc.body
    entries = bundle.resolve_marks(doc) if bundle.pages else [None] * len(doc.page_marks)
    marks = []
    for (label, start), entry in zip(doc.page_marks, entries):
        if bundle.pages and entry is None:
            continue
        end = PAGE_MARKER_RE.match(body, start).end()
        anchor = _PAGE_ANCHOR_RE.match(body, end)
        if anchor:
            end = anchor.end()
        marks.append((start, end, _Page(label, entry.pos, entry.source) if entry else _Page(label)))
    return marks


def _paragraphs(text: str):
    """(start, end) of every paragraph, surrounding whitespace excluded."""
    start = 0
    for brk in itertools.chain(_PARA_BREAK_RE.finditer(text), [None]):
        end = brk.start() if brk else len(text)
        chunk = text[start:end]
        if chunk.strip():
            yield start + len(chunk) - len(chunk.lstrip()), start + len(chunk.rstrip())
        if brk:
            start = brk.end()


def _clean(body: str, start: int, end: int,
           marks: list[tuple[int, int, _Page]]) -> tuple[str, list[tuple[int, _Page]]]:
    """body[start:end] without its page markers, and where each of them took effect.

    A removed marker takes the space beside it along, so the words on either
    side keep a single one between them.
    """
    text = ''
    changes = []
    cursor = start
    for m_start, m_end, page in marks:
        text = _join(text, _plain(body[cursor:m_start]))
        changes.append((len(text), page))
        cursor = m_end
    text = _join(text, _plain(body[cursor:end])).rstrip()
    return text, [(min(off, len(text)), page) for off, page in changes]


def _place_notes(text: str, changes: list[tuple[int, _Page]],
                 notes: list) -> tuple[str, list[tuple[int, _Page]]]:
    """Set each note's definition behind the sentence that carries its anchor.

    Behind the paragraph it was, and a paragraph that runs longer than a chunk
    together with its notes was cut with the notes in its last part, often in a
    chunk holding none of the paragraph's text -- a long paragraph with many
    notes is common in a scholarly text, a long note is not. Behind the
    sentence, each part keeps the notes of its own sentences. Notes of one
    sentence stand together in the order of their anchors; an anchor that is
    not found -- a user edit -- leaves its note at the end of the paragraph,
    where it stood before. ``changes`` (where a page turns) move with the text,
    and a page that turns where a note goes in turns after it: the note belongs
    to its anchor's page.
    """
    words = [m.span() for m in _WORD_RE.finditer(text)]
    at: dict[int, list] = {}            # insertion offset -> definitions placed there
    cursor = 0
    for note in notes:
        anchor = f"[^{note.ident}]"
        k = next((i for i in range(cursor, len(words))
                  if text[words[i][0]:words[i][1]] == anchor), None)
        if k is None:
            at.setdefault(len(text), []).append(note)
            continue
        cursor = k + 1
        end = next((j for j in range(k + 1, len(words)) if _starts_sentence(text, words, j)),
                   len(words))
        at.setdefault(words[end - 1][1], []).append(note)
    for pos in sorted(at, reverse=True):
        block = "\n\n" + "\n\n".join(f"[^{n.ident}]: {_plain(n.definition)}" for n in at[pos])
        rest = len(text) - pos
        tail = text[pos:].lstrip()
        if tail:
            block += "\n\n"
        skipped = rest - len(tail)          # the space the break replaces
        text = text[:pos] + block + tail
        changes = [(off if off < pos else
                    pos + len(block) if off < pos + skipped else
                    off + len(block) - skipped, page)
                   for off, page in changes]
    return text, changes


def _join(text: str, piece: str) -> str:
    if not text or text[-1].isspace():
        piece = piece.lstrip(' \t')
    return text + piece


def _plain(text: str) -> str:
    return _ESCAPE_RE.sub(r'\1', _PAGE_ANCHOR_RE.sub('', text))


def _sections(units: list[_Unit], cut: str = 'heading') -> list[list[_Unit]]:
    """Runs of paragraphs a chunk may not leave: under one region and, by the
    section cut, one heading (``"heading"``) or one chapter (``"chapter"``).
    The region is part of either key, so a chunk's section_type holds for all
    of its text."""
    return [list(run) for _, run in itertools.groupby(units, key=lambda u: u.cuts[cut])]


def _starts_sentence(text: str, words: list[tuple[int, int]], k: int) -> bool:
    """Whether a sentence begins at word k. Scriptor sets an anchor after the
    full stop it belongs to ("... Satz. [^276] Außerdem"), so no sentence
    begins at an anchor, and one begins after it where the word before closed."""
    if _ANCHOR_WORD_RE.fullmatch(text, *words[k]):
        return False
    j = k - 1
    while j > 0 and _ANCHOR_WORD_RE.fullmatch(text, *words[j]):
        j -= 1
    return j >= 0 and BaseExtractor._SENTENCE_END_RE.match(text[words[j][1] - 1] + ' ') is not None


def _cut(text: str, words: list[tuple[int, int]], start: int, limit: int) -> int:
    """End of a window over a paragraph too long for one chunk: before the
    last sentence that begins late enough to keep 40 % of the window, else at
    the word limit."""
    shortest = start + max(1, int(0.4 * (limit - start)))
    for end in range(limit, shortest - 1, -1):
        if end >= len(words) or _starts_sentence(text, words, end):
            return end
    return limit


def _overlap_start(text: str, words: list[tuple[int, int]], new: int, end: int,
                   overlap_words: int) -> int:
    """First word of the next chunk: the tail of words[new:end], at most
    ``overlap_words`` long, beginning at a sentence where one keeps 40 % of it."""
    if overlap_words <= 0:
        return end
    tail = max(new, end - overlap_words)
    for k in range(tail, end):
        if k > new and _starts_sentence(text, words, k):
            return k if end - k >= 0.4 * overlap_words else tail
    return tail
