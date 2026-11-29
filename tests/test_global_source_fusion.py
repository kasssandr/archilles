"""Global fusion of the unified search (``source_merge = "global"``).

The interleave puts rank 1 of every source before any rank 2, so a weak
first place of a small source outranks a strong second place of another.
The global fusion adds the one comparable signal -- the query's cosine to
each hit, all sources sharing one embedding model -- to the hit's own
source rank, and applies the research boost after the merge (the
interleave sorted by the pre-boost rank and so undid it).
"""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from src.calibre_mcp.unified_server import UnifiedMCPServer, fuse_globally


def hit(source, rank, cosine, text=None, cid=None):
    return {"rank": rank, "score": 1 / (60 + rank), "cosine": cosine, "source": source,
            "text": text or f"{source}{rank}", "metadata": {"id": cid or f"{source}_{rank}"}}


class TestFuseGlobally:
    def test_weak_first_place_sinks_below_strong_second(self):
        # RRF with k = 60 keeps the top ranks close; the weak first place
        # sinks only as far as its cosine rank says -- here below cal3.
        cal = [hit("cal", i, 0.80 - i / 100) for i in range(1, 6)]
        lab = [hit("lab", 1, 0.30)]
        out = fuse_globally([("cal", cal), ("lab", lab)])
        assert [r["text"] for r in out] == ["cal1", "cal2", "cal3", "lab1", "cal4", "cal5"]

    def test_strong_hit_of_small_source_rises(self):
        cal = [hit("cal", 1, 0.50), hit("cal", 2, 0.45)]
        zot = [hit("zot", 1, 0.90)]
        out = fuse_globally([("cal", cal), ("zot", zot)])
        assert out[0]["text"] == "zot1"

    def test_no_source_is_preferred_by_order(self):
        a = [hit("a", 1, 0.6)]
        b = [hit("b", 1, 0.6)]
        first = fuse_globally([("a", [dict(a[0])]), ("b", [dict(b[0])])])[0]["fusion_score"]
        second = fuse_globally([("b", [dict(b[0])]), ("a", [dict(a[0])])])[0]["fusion_score"]
        assert first == second

    def test_hit_without_cosine_keeps_source_rank_term(self):
        cal = [hit("cal", 1, None)]
        out = fuse_globally([("cal", cal)])
        assert out[0]["fusion_score"] == pytest.approx(1 / 61)
        assert out[0]["source_score"] == pytest.approx(1 / 61)

    def test_without_any_cosine_it_is_the_interleave(self):
        cal = [hit("cal", 1, None), hit("cal", 2, None)]
        lab = [hit("lab", 1, None), hit("lab", 2, None)]
        out = fuse_globally([("cal", cal), ("lab", lab)])
        assert {out[0]["text"], out[1]["text"]} == {"cal1", "lab1"}
        assert {out[2]["text"], out[3]["text"]} == {"cal2", "lab2"}


# ── the tool path ─────────────────────────────────────────────────────

class _Table:
    def __init__(self, vectors):
        self.vectors = vectors

    def search(self):
        return _Query(self.vectors)


class _Query:
    def __init__(self, vectors):
        self.vectors, self.ids = vectors, None

    def where(self, cond):
        self.ids = [s.strip().strip("'") for s in cond[cond.index("(") + 1:cond.rindex(")")].split(",")]
        return self

    def select(self, cols):
        return self

    def limit(self, n):
        return self

    def to_list(self):
        return [{"id": i, "vector": self.vectors[i]} for i in self.ids if i in self.vectors]


def _server(results, vectors, archilles_dir=None):
    from src.service.archilles_service import ArchillesService

    service = ArchillesService.__new__(ArchillesService)   # only the two public helpers are used
    service._rag = SimpleNamespace(
        store=SimpleNamespace(table=_Table(vectors)),
        embedding_model=SimpleNamespace(encode=lambda q, convert_to_numpy=True: np.array([1.0, 0.0])),
    )
    service.search = lambda **kw: [json.loads(json.dumps(r)) for r in results]
    service.build_claude_prompt = lambda **kw: {"system": "", "user": ""}
    return SimpleNamespace(_ensure_rag_initialized=lambda: True, service=service,
                           _archilles_dir=archilles_dir, citation_config=None)


def _res(src, rank, text):
    return {"rank": rank, "score": 1 / (60 + rank), "text": text, "metadata": {"id": f"{src}_{rank}"}}


def _unified(tmp_path, merge, cal_dir=None):
    cal = _server([_res("cal", 1, "cal one"), _res("cal", 2, "cal two"), _res("cal", 3, "cal three"),
                   _res("cal", 4, "cal four")],
                  {"cal_1": [0.9, 0.1], "cal_2": [0.85, 0.2], "cal_3": [0.8, 0.3], "cal_4": [0.75, 0.35]},
                  cal_dir)
    lab = _server([_res("lab", 1, "lab weak")], {"lab_1": [0.1, 0.9]})
    return UnifiedMCPServer(servers={"cal": cal, "lab": lab}, default_source="cal",
                            master_dir=tmp_path, source_merge=merge)


def _texts(resp):
    return [r["text_preview"] for r in resp["raw_results"]]


class TestToolPath:
    def test_interleave_still_available(self, tmp_path):
        resp = _unified(tmp_path, "interleave").search_books_with_citations_tool(query="q", top_k=3)
        assert _texts(resp)[:2] in (["cal one", "lab weak"], ["lab weak", "cal one"])

    def test_global_lets_weak_lab_hit_sink(self, tmp_path):
        resp = _unified(tmp_path, "global").search_books_with_citations_tool(query="q", top_k=5)
        assert _texts(resp)[:2] == ["cal one", "cal two"]   # interleave: "lab weak" second
        assert "lab weak" in _texts(resp)[2:]

    def test_global_applies_research_boost_after_fusion(self, tmp_path):
        d = tmp_path / "cal"
        d.mkdir()
        (d / "research_interests.json").write_text(
            json.dumps({"keywords": ["two"], "boost_factor": 0.5}), encoding="utf-8")
        resp = _unified(tmp_path, "global", cal_dir=d).search_books_with_citations_tool(query="q", top_k=5)
        assert _texts(resp)[0] == "cal two"


class TestConfig:
    def test_source_merge_parsed_and_validated(self, tmp_path, monkeypatch):
        from src.archilles.config import load_master_config

        lib = tmp_path / "lib"
        lib.mkdir()
        cfg = tmp_path / "config.json"
        base = {"version": 2, "sources": [{"name": "a", "library_path": str(lib), "adapter": "calibre"}]}
        monkeypatch.setenv("ARCHILLES_CONFIG_PATH", str(cfg))

        cfg.write_text(json.dumps(base), encoding="utf-8")
        assert load_master_config().source_merge == "global"

        cfg.write_text(json.dumps({**base, "source_merge": "interleave"}), encoding="utf-8")
        assert load_master_config().source_merge == "interleave"

        cfg.write_text(json.dumps({**base, "source_merge": "global"}), encoding="utf-8")
        assert load_master_config().source_merge == "global"

        cfg.write_text(json.dumps({**base, "source_merge": "calibre-first"}), encoding="utf-8")
        with pytest.raises(ValueError):
            load_master_config()
