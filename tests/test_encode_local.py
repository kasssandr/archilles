"""A book's texts reach the local model in one encode() call, in the plan's batch size.

One call lets sentence-transformers sort the texts by length before batching;
one call per batch of reading-order neighbours pads every batch to its longest
text (P-M1, 2026-11-27: 1.20-1.27x the real tokens instead of 1.02-1.07x).
"""
from types import SimpleNamespace

import numpy as np

from src.archilles.engine.indexing import Indexer


def _indexer(calls, batch_size=8):
    def encode(texts, batch_size=32, show_progress_bar=False, convert_to_numpy=True):
        calls.append((list(texts), batch_size))
        return np.zeros((len(texts), 4), dtype=np.float32)

    rag = SimpleNamespace(batch_size=batch_size, embedding_model=SimpleNamespace(encode=encode))
    return Indexer(rag)


def test_one_call_with_the_plans_batch_size():
    calls = []
    ix = _indexer(calls, batch_size=8)
    texts = [f"text {i}" for i in range(20)]
    out = ix._encode_local(texts)
    assert out.shape == (20, 4)
    assert calls == [(texts, 8)]


def test_no_texts_no_call():
    calls = []
    ix = _indexer(calls)
    assert len(ix._encode_local([])) == 0
    assert calls == []
