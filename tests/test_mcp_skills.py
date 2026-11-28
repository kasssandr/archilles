"""Skills served over MCP (extension io.modelcontextprotocol/skills).

The stdio loop publishes the repository's ``skills/`` directory: catalog via
``skills/list`` and ``skills/get``, file contents via ``resources/read``. A
client verifies every file against the digest and size in the catalog, so the
tests check that both are computed over exactly the bytes that are served.
"""

import base64
import hashlib
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from mcp_server import (  # noqa: E402
    ERR_INVALID_PARAMS,
    META_CLIENT_CAPABILITIES,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    MODERN_PROTOCOL_VERSIONS,
    build_response,
)
from src.calibre_mcp import skills as mcp_skills  # noqa: E402

SKILL_MD = (
    "---\r\n"
    "name: demo-skill\r\n"
    "description: Use when testing the skills extension.\r\n"
    "---\r\n"
    "\r\n"
    "# Demo — Überschrift\r\n"
    "See [the checklist](references/checklist.md).\r\n"
)


@pytest.fixture
def server():
    srv = MagicMock()
    srv.instance_name = "archilles-test"
    return srv


@pytest.fixture
def root(tmp_path):
    skill = tmp_path / "demo-skill"
    (skill / "references").mkdir(parents=True)
    # CRLF on purpose: the bytes on disk, not a normalised text, are served.
    (skill / "SKILL.md").write_bytes(SKILL_MD.encode("utf-8"))
    (skill / "references" / "checklist.md").write_bytes(b"- one\n- two\n")
    (skill / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff")
    (skill / ".hidden").write_bytes(b"not served")
    return tmp_path


def _request(method, params=None):
    params = dict(params or {})
    params["_meta"] = {
        META_PROTOCOL_VERSION: MODERN_PROTOCOL_VERSIONS[0],
        META_CLIENT_CAPABILITIES: {},
        META_CLIENT_INFO: {"name": "TestClient", "version": "1.0.0"},
    }
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}


def _call(server, root, method, params=None):
    return build_response(server, [], _request(method, params), skills_root=root)


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Capability declaration
# ---------------------------------------------------------------------------

class TestDiscover:
    def test_declares_extension_and_resources(self, server, root):
        caps = _call(server, root, "server/discover")["result"]["capabilities"]
        assert caps["extensions"] == {mcp_skills.SKILLS_EXTENSION: {}}
        assert caps["resources"] == {}
        assert caps["tools"] == {}

    def test_no_skills_means_no_declaration(self, server, tmp_path):
        caps = _call(server, tmp_path, "server/discover")["result"]["capabilities"]
        assert caps == {"tools": {}}

    def test_legacy_initialize_does_not_declare_it(self, server, root):
        resp = build_response(
            server, [],
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25"}},
            skills_root=root,
        )
        assert resp["result"]["capabilities"] == {"tools": {}}


# ---------------------------------------------------------------------------
# skills/list and skills/get
# ---------------------------------------------------------------------------

class TestCatalog:
    def test_list_entry(self, server, root):
        result = _call(server, root, "skills/list")["result"]
        assert result["resultType"] == "complete"
        assert result["ttlMs"] == mcp_skills.TTL_MS
        assert result["cacheScope"] == "public"
        [entry] = result["skills"]
        assert entry["uri"] == "skill://demo-skill/SKILL.md"
        assert entry["frontmatter"] == {
            "name": "demo-skill",
            "description": "Use when testing the skills extension.",
        }

    def test_manifest_lists_every_file_once_with_raw_digest(self, server, root):
        [entry] = _call(server, root, "skills/list")["result"]["skills"]
        manifest = {r["uri"]: r for r in entry["resources"]}
        assert set(manifest) == {
            "skill://demo-skill/SKILL.md",
            "skill://demo-skill/logo.png",
            "skill://demo-skill/references/checklist.md",
        }
        raw = SKILL_MD.encode("utf-8")
        assert manifest["skill://demo-skill/SKILL.md"]["digest"] == _sha(raw)
        assert manifest["skill://demo-skill/SKILL.md"]["size"] == len(raw)

    def test_get_returns_the_same_entry(self, server, root):
        listed = _call(server, root, "skills/list")["result"]["skills"][0]
        result = _call(server, root, "skills/get", {"uri": listed["uri"]})["result"]
        assert result["skill"] == listed
        assert result["cacheScope"] == "public"

    def test_get_unknown_uri_is_invalid_params(self, server, root):
        resp = _call(server, root, "skills/get", {"uri": "skill://nope/SKILL.md"})
        assert resp["error"]["code"] == ERR_INVALID_PARAMS

    def test_get_without_uri_is_invalid_params(self, server, root):
        resp = _call(server, root, "skills/get")
        assert resp["error"]["code"] == ERR_INVALID_PARAMS


# ---------------------------------------------------------------------------
# resources/read and resources/list
# ---------------------------------------------------------------------------

class TestResources:
    def test_read_serves_the_digested_bytes(self, server, root):
        [entry] = _call(server, root, "skills/list")["result"]["skills"]
        for resource in entry["resources"]:
            result = _call(server, root, "resources/read", {"uri": resource["uri"]})["result"]
            [content] = result["contents"]
            data = (
                content["text"].encode("utf-8") if "text" in content
                else base64.b64decode(content["blob"])
            )
            assert _sha(data) == resource["digest"]
            assert len(data) == resource["size"]

    def test_markdown_is_text_binary_is_blob(self, server, root):
        md = _call(server, root, "resources/read",
                   {"uri": "skill://demo-skill/SKILL.md"})["result"]["contents"][0]
        assert md["mimeType"] == "text/markdown"
        assert "\r\n" in md["text"] and "Überschrift" in md["text"]
        png = _call(server, root, "resources/read",
                    {"uri": "skill://demo-skill/logo.png"})["result"]["contents"][0]
        assert "blob" in png and "text" not in png

    def test_unknown_or_escaping_uri_is_refused(self, server, root):
        for uri in ("skill://demo-skill/missing.md",
                    "skill://demo-skill/../../etc/passwd",
                    "skill://demo-skill/.hidden"):
            resp = _call(server, root, "resources/read", {"uri": uri})
            assert resp["error"]["code"] == ERR_INVALID_PARAMS, uri

    def test_list_names_every_skill_file(self, server, root):
        result = _call(server, root, "resources/list")["result"]
        uris = {r["uri"] for r in result["resources"]}
        assert "skill://demo-skill/references/checklist.md" in uris
        assert all(r["mimeType"] for r in result["resources"])


# ---------------------------------------------------------------------------
# Validation of the skill directories
# ---------------------------------------------------------------------------

class TestValidation:
    def _write(self, root, directory, frontmatter):
        d = root / directory
        d.mkdir()
        (d / "SKILL.md").write_text(f"---\n{frontmatter}\n---\nbody\n", encoding="utf-8")

    def test_name_must_match_directory(self, tmp_path):
        self._write(tmp_path, "one", "name: other\ndescription: x")
        assert mcp_skills.discover_skills(tmp_path) == []

    def test_name_must_follow_the_naming_rule(self, tmp_path):
        self._write(tmp_path, "Bad_Name", "name: Bad_Name\ndescription: x")
        assert mcp_skills.discover_skills(tmp_path) == []

    def test_description_is_required(self, tmp_path):
        self._write(tmp_path, "nodesc", "name: nodesc")
        assert mcp_skills.discover_skills(tmp_path) == []

    def test_missing_frontmatter_is_skipped(self, tmp_path):
        d = tmp_path / "plain"
        d.mkdir()
        (d / "SKILL.md").write_text("# no frontmatter\n", encoding="utf-8")
        assert mcp_skills.discover_skills(tmp_path) == []

    def test_extra_frontmatter_fields_pass_through(self, tmp_path):
        self._write(tmp_path, "extra", "name: extra\ndescription: x\nlicense: MIT")
        [skill] = mcp_skills.discover_skills(tmp_path)
        assert skill.frontmatter["license"] == "MIT"


def test_repository_skill_is_valid():
    """The skill shipped in the repository passes the checks and is served."""
    names = [s.name for s in mcp_skills.discover_skills()]
    assert "archilles-search" in names
