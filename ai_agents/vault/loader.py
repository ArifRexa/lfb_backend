"""
Vault loader — walks the lfb-vault filesystem mirror and parses markdown notes.

Returns VaultNote objects with frontmatter, body, headings, backlinks, and tags.
Cache is mtime-based: a note is re-parsed only when its file mtime changes.
"""
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

import frontmatter
from django.conf import settings

logger = logging.getLogger(__name__)

BACKLINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_/-]+)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)

# Directories inside the vault that should never be indexed.
SKIP_DIRS = {"graphify-out", "from_bravo", ".obsidian", ".git"}


@dataclass
class VaultNote:
    path: str              # relative path, e.g. "team/mariel.md"
    title: str
    frontmatter: dict
    body: str
    headings: list[str]
    backlinks: list[str]
    tags: list[str]
    mtime: float


class VaultLoader:
    """Singleton loader with mtime-based per-note cache."""

    _instance: Optional["VaultLoader"] = None

    def __init__(self, vault_path: Optional[str] = None) -> None:
        self.vault_path = Path(vault_path or settings.VAULT_PATH).resolve()
        self._cache: dict[str, VaultNote] = {}

    @classmethod
    def instance(cls) -> "VaultLoader":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Drop the singleton — used by tests and `vault_reindex` command."""
        cls._instance = None

    # ----- scanning -----

    def _should_skip(self, rel: Path) -> bool:
        return bool(set(rel.parts) & SKIP_DIRS)

    def _iter_markdown_paths(self) -> Iterator[Path]:
        if not self.vault_path.exists():
            logger.warning("Vault path does not exist: %s", self.vault_path)
            return
        for md in self.vault_path.rglob("*.md"):
            rel = md.relative_to(self.vault_path)
            if self._should_skip(rel):
                continue
            yield md

    def scan(self) -> list[VaultNote]:
        """Walk the vault and return parsed notes. Caches by mtime."""
        notes: list[VaultNote] = []
        seen: set[str] = set()
        for md in self._iter_markdown_paths():
            note = self.parse_note(md)
            if note:
                notes.append(note)
                seen.add(note.path)
        # Evict cache entries for files that no longer exist.
        for key in list(self._cache):
            if key not in seen:
                self._cache.pop(key, None)
        return notes

    # ----- parsing -----

    def parse_note(self, abs_path: Path) -> Optional[VaultNote]:
        try:
            stat = abs_path.stat()
        except FileNotFoundError:
            return None

        rel_path = str(abs_path.relative_to(self.vault_path))
        cached = self._cache.get(rel_path)
        if cached and cached.mtime == stat.st_mtime:
            return cached

        try:
            post = frontmatter.load(str(abs_path))
        except Exception as exc:
            logger.warning("Failed to parse vault note %s: %s", rel_path, exc)
            return None

        body = post.content or ""
        fm = dict(post.metadata) if post.metadata else {}

        # Title: explicit frontmatter > first H1 > filename stem
        title = fm.get("title")
        if not title:
            m = H1_RE.search(body)
            title = m.group(1).strip() if m else abs_path.stem

        headings = [m.group(2).strip() for m in HEADING_RE.finditer(body)]

        # Backlinks: `[[target|display]]` — strip display text
        backlinks: list[str] = []
        for m in BACKLINK_RE.finditer(body):
            target = m.group(1).split("|")[0].strip()
            if target:
                backlinks.append(target)

        # Tags: frontmatter `tags` + inline #tags (excludes markdown headings).
        tags: list[str] = []
        fm_tags = fm.get("tags")
        if isinstance(fm_tags, list):
            tags.extend(str(t) for t in fm_tags)
        elif isinstance(fm_tags, str):
            tags.extend(fm_tags.replace(",", " ").split())
        tags.extend(m.group(1) for m in TAG_RE.finditer(body))
        tags = list(dict.fromkeys(tags))  # dedupe preserving order

        note = VaultNote(
            path=rel_path,
            title=str(title),
            frontmatter=fm,
            body=body,
            headings=headings,
            backlinks=backlinks,
            tags=tags,
            mtime=stat.st_mtime,
        )
        self._cache[rel_path] = note
        return note

    def get_note(self, rel_path: str) -> Optional[VaultNote]:
        """Look up a single note by its vault-relative path, with traversal guard."""
        abs_path = (self.vault_path / rel_path).resolve()
        try:
            abs_path.relative_to(self.vault_path)
        except ValueError:
            logger.warning("Rejected vault path traversal attempt: %s", rel_path)
            return None
        return self.parse_note(abs_path)
