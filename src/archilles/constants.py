"""
Shared constants for chunk and section type identifiers.

All components that read or write chunk_type / section_type values
should import from here rather than using string literals.
"""

# Calibre book file formats in order of indexing preference. Canonical list
# shared by the watchdog and batch_index; the Zotero adapter keeps its own
# priority map (different format universe).
PREFERRED_FORMATS = ['.pdf', '.epub', '.mobi', '.azw3', '.txt', '.md', '.txtz']


class ChunkType:
    """Chunk type identifiers stored in the ``chunk_type`` column."""

    CONTENT = "content"
    PARENT = "parent"
    CHILD = "child"
    CALIBRE_COMMENT = "calibre_comment"
    ANNOTATION = "annotation"
    PHASE1_METADATA = "phase1_metadata"
    EXCHANGE = "exchange"

    # Virtual filter alias used by _build_filter — not stored in the DB
    ANNOTATIONS_AND_COMMENTS = "annotations_and_comments"

    # Sets for common membership tests.
    #
    # CONTENT_TYPES marks chunks that carry actual book text (used by the
    # watchdog to decide whether a book has fulltext or is still a phase1
    # stub). PARENT chunks store full section text from hierarchical chunking
    # and EXCHANGE chunks store dialogue turns — both qualify as content.
    # NON_CONTENT_TYPES is the complement: metadata-only / annotation /
    # comment chunks that on their own do NOT count as fulltext.
    CONTENT_TYPES = frozenset({CONTENT, CHILD, PARENT, EXCHANGE})
    HIERARCHICAL_TYPES = frozenset({CONTENT, CHILD, PARENT})
    NON_CONTENT_TYPES = frozenset({CALIBRE_COMMENT, ANNOTATION, PHASE1_METADATA})


# Annotation sources that only reach the index through a separate import
# (``rag_demo.py import-annotations`` → annotation_writer), never from the
# book file. The watchdog's and indexer's annotation hash is computed from
# the book file alone, so rows from these sources must not supply a book's
# stored annotation_hash: the two values would never match, and the book
# would be re-flagged as changed on every scan.
EXTERNAL_ANNOTATION_SOURCES = frozenset({"kindle", "kobo", "apple_books"})


class SectionType:
    """Section type identifiers stored in the ``section_type`` column."""

    MAIN_CONTENT = "main_content"
    FRONT_MATTER = "front_matter"
    BACK_MATTER = "back_matter"

    # Virtual filter alias — matches MAIN_CONTENT and empty string
    MAIN = "main"
