"""Agent skills served over MCP (extension ``io.modelcontextprotocol/skills``).

The repository ships skills under ``skills/<name>/SKILL.md``. Until now a user
had to copy them into their client's skills folder by hand. MCP 2026-07-28 lets
a server publish them alongside its tools: the client lists them with
``skills/list``, fetches one entry with ``skills/get`` and reads each file with
``resources/read``. The skill then updates whenever the server does.

The catalog is rebuilt from disk on every call. The files are small, and the
digest a client checks must always describe the bytes ``resources/read``
returns, so there is no cache that could fall out of step with them.

Digest and size are computed over the raw bytes on disk, and the text is those
bytes decoded without newline translation: a checkout with CRLF line endings
serves CRLF and reports the matching digest.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import yaml

logger = logging.getLogger(__name__)

SKILLS_EXTENSION = "io.modelcontextprotocol/skills"
SKILLS_ROOT = Path(__file__).resolve().parents[2] / "skills"
SKILL_FILE = "SKILL.md"

# Freshness hints, required on every cacheable result of the extension. The
# skills change only with a new release, and they are the same for everyone.
TTL_MS = 300_000
CACHE_SCOPE = "public"

# Agent Skills naming rule: lowercase letters, digits and single hyphens.
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_NAME_MAX = 64
_DESCRIPTION_MAX = 1024

# Per-skill limits the extension asks servers to stay within.
_MAX_FILES = 512
_MAX_BYTES = 16 * 1024 * 1024

_TEXT_TYPES = {"application/json", "application/x-yaml", "application/yaml"}


@dataclass
class SkillFile:
    uri: str
    path: Path
    mime_type: str
    data: bytes

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.data).hexdigest()

    def manifest_entry(self) -> dict:
        return {"uri": self.uri, "digest": self.digest, "size": len(self.data)}

    def contents(self) -> dict:
        entry = {"uri": self.uri, "mimeType": self.mime_type}
        if _is_text(self.mime_type):
            try:
                entry["text"] = self.data.decode("utf-8")
                return entry
            except UnicodeDecodeError:
                pass
        entry["blob"] = base64.b64encode(self.data).decode("ascii")
        return entry


@dataclass
class Skill:
    name: str
    frontmatter: dict
    files: list[SkillFile] = field(default_factory=list)

    @property
    def uri(self) -> str:
        return skill_uri(self.name, SKILL_FILE)

    def entry(self) -> dict:
        return {
            "uri": self.uri,
            "frontmatter": self.frontmatter,
            "resources": [f.manifest_entry() for f in self.files],
        }


def skill_uri(name: str, relative: str) -> str:
    return f"skill://{name}/{quote(relative, safe='/')}"


def _is_text(mime_type: str) -> bool:
    return mime_type.startswith("text/") or mime_type in _TEXT_TYPES


def _mime_type(path: Path) -> str:
    if path.suffix.lower() == ".md":
        return "text/markdown"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def parse_frontmatter(text: str) -> dict | None:
    """Return the YAML frontmatter at the head of ``text``, or None."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            try:
                data = yaml.safe_load("\n".join(lines[1:i]))
            except yaml.YAMLError:
                return None
            return data if isinstance(data, dict) else None
    return None


def _frontmatter_problem(directory: Path, frontmatter: dict | None) -> str | None:
    if frontmatter is None:
        return "SKILL.md does not begin with YAML frontmatter"
    name = frontmatter.get("name")
    description = frontmatter.get("description")
    if not isinstance(name, str) or not _NAME_RE.match(name) or len(name) > _NAME_MAX:
        return f"invalid name {name!r}"
    if name != directory.name:
        return f"name {name!r} does not match its directory {directory.name!r}"
    if not isinstance(description, str) or not description.strip():
        return "missing description"
    if len(description) > _DESCRIPTION_MAX:
        return f"description longer than {_DESCRIPTION_MAX} characters"
    return None


def _skill_files(directory: Path, name: str) -> list[SkillFile]:
    paths = sorted(
        p for p in directory.rglob("*")
        if p.is_file()
        and not any(part.startswith(".") or part == "__pycache__"
                    for part in p.relative_to(directory).parts)
    )
    files = []
    for path in paths:
        relative = path.relative_to(directory).as_posix()
        files.append(SkillFile(
            uri=skill_uri(name, relative),
            path=path,
            mime_type=_mime_type(path),
            data=path.read_bytes(),
        ))
    return files


def _load_skill(directory: Path) -> Skill | None:
    skill_md = directory / SKILL_FILE
    if not skill_md.is_file():
        return None
    try:
        frontmatter = parse_frontmatter(skill_md.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("Skipping skill %s: %s", directory.name, e)
        return None
    if problem := _frontmatter_problem(directory, frontmatter):
        logger.warning("Skipping skill %s: %s", directory.name, problem)
        return None
    try:
        files = _skill_files(directory, frontmatter["name"])
    except OSError as e:
        logger.warning("Skipping skill %s: %s", directory.name, e)
        return None
    total = sum(len(f.data) for f in files)
    if len(files) > _MAX_FILES or total > _MAX_BYTES:
        logger.warning(
            "Skipping skill %s: %d files, %d bytes exceed the extension's limits",
            directory.name, len(files), total,
        )
        return None
    return Skill(name=frontmatter["name"], frontmatter=frontmatter, files=files)


def discover_skills(root: Path = SKILLS_ROOT) -> list[Skill]:
    """Every valid skill directly under ``root``, sorted by name."""
    if not root.is_dir():
        return []
    skills = []
    for directory in sorted(p for p in root.iterdir() if p.is_dir()):
        if skill := _load_skill(directory):
            skills.append(skill)
    return skills


def _cacheable(payload: dict) -> dict:
    return {**payload, "ttlMs": TTL_MS, "cacheScope": CACHE_SCOPE}


def list_skills_payload(root: Path = SKILLS_ROOT) -> dict:
    """Result of ``skills/list``. One page: the catalog is far below any limit."""
    return _cacheable({"skills": [s.entry() for s in discover_skills(root)]})


def get_skill_payload(uri: str, root: Path = SKILLS_ROOT) -> dict | None:
    """Result of ``skills/get``, or None when no skill is served at ``uri``."""
    for skill in discover_skills(root):
        if skill.uri == uri:
            return _cacheable({"skill": skill.entry()})
    return None


def _all_files(root: Path) -> list[SkillFile]:
    return [f for s in discover_skills(root) for f in s.files]


def list_resources_payload(root: Path = SKILLS_ROOT) -> dict:
    """Result of ``resources/list``: the skill files are the only resources."""
    resources = [
        {
            "uri": f.uri,
            "name": f.uri.removeprefix("skill://"),
            "mimeType": f.mime_type,
            "size": len(f.data),
        }
        for f in _all_files(root)
    ]
    return _cacheable({"resources": resources})


def read_resource_payload(uri: str, root: Path = SKILLS_ROOT) -> dict | None:
    """Result of ``resources/read``, or None for a URI that is not served.

    Only URIs from the catalog resolve, so no request can reach a file outside
    the skill directories.
    """
    for f in _all_files(root):
        if f.uri == uri:
            return _cacheable({"contents": [f.contents()]})
    return None


def has_skills(root: Path = SKILLS_ROOT) -> bool:
    return bool(discover_skills(root))
