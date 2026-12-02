"""ARCHILLES Index Recipe — single source of truth for *what goes into the DB*.

An ``IndexRecipe`` describes the **identity** and **chunk schema** of an index:
the embedding model and dimension (which must never vary across machines, or
vectors become incompatible) and the chunk layout (hierarchical yes/no plus
child/parent sizes). It is deliberately **hardware-independent** — throughput
concerns (batch size, device, local vs. remote embedding) live elsewhere
(``IndexingProfile`` today; an ``ExecutionPlan`` in a later stage).

This consolidates the chunk-parameter sprawl previously scattered across the
codebase (live ``index_book`` 512/128, ``prepare_book`` 1024/128, the refresh
CLI 512/64, the hard-coded parent budget 2048). The canonical defaults match
the effective values of the running full-corpus refresh, so unifying does not
change those values.

See docs/internal/CONCEPT_2026-06-23_HARDWARE_TIERS_V2.md (§3, §10.1).

Note: in this stage the ``hierarchical`` field declares the *target* schema, but
the runtime decision is still driven by the existing ``--hierarchical`` flag;
wiring ``mode``/auto and the watchdog to honour it is a later stage (§10.3/§10.4).
"""
from dataclasses import dataclass

SECTION_CUTS = ("heading", "chapter")


@dataclass(frozen=True)
class IndexRecipe:
    """Hardware-independent description of an index's identity and chunk schema.

    Attributes:
        embedding_model: Embedding model id (identity layer — never varies).
        embedding_dimension: Vector dimension (identity layer — never varies).
        hierarchical: Whether the index uses parent/child (Small-to-Big) chunks.
        child_chunk_size: Child chunk size in tokens.
        child_overlap: Child chunk overlap in tokens.
        parent_size: Parent budget in tokens (children grouped up to this size).
        context_head: Whether a chunk is embedded with ``Chapter › Section`` in
            front of it (``src.archilles.context_head``). Part of the identity
            layer, not of throughput: it changes the vector, so an index built
            with it cannot be compared to one built without. Off until P-M1 has
            measured whether the head helps.
        section_cut: Where a chunk of a Scriptor bundle must end: ``"heading"``
            at every heading, ``"chapter"`` only on the chapter level and
            above (P-M1, Tor 3). Identity layer for the same reason as
            ``context_head``: it changes what the chunks are. ``"chapter"``
            since P-M1 found no gain in cutting at every heading; the
            sparser cut stays.
    """

    embedding_model: str = "BAAI/bge-m3"
    embedding_dimension: int = 1024
    hierarchical: bool = True
    child_chunk_size: int = 512
    child_overlap: int = 64
    parent_size: int = 2048
    context_head: bool = False
    section_cut: str = "chapter"

    def __post_init__(self) -> None:
        if self.section_cut not in SECTION_CUTS:
            raise ValueError(f"section_cut must be one of {SECTION_CUTS}, not {self.section_cut!r}")


def default_recipe() -> IndexRecipe:
    """Return the canonical index recipe.

    The values match the effective parameters of the running full-corpus
    refresh (child 512 / overlap 64 / parent 2048, hierarchical, BGE-M3 1024).
    """
    return IndexRecipe()
