"""Notes as Markdown files in one Obsidian vault. Existing files are never changed by JARVIS."""

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

log = logging.getLogger("jarvis.vault")

MAX_BYTES = 200_000
SETTLE_SECONDS = 10  # Obsidian saves while the user types, so wait for a pause
_FRONT = re.compile(r"\A---\n(.*?)\n---(?:\n|\Z)", re.DOTALL)
_ID = re.compile(r"""^jarvis_id:\s*["']?([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})["']?\s*$""", re.MULTILINE)


@dataclass(frozen=True)
class NoteFile:
    path: str  # relative to the vault
    sha256: bytes
    memory_id: str | None
    title: str
    body: str


def file_name(title: str) -> str:
    """A name that Obsidian, macOS and Windows all accept."""
    name = re.sub(r'[\x00-\x1f\\/:*?"<>|#^\[\]]+|\.{2,}', " ", title)
    name = " ".join(name.split()).strip(". ")[:80]
    # File systems count bytes.
    return name.encode()[:200].decode(errors="ignore").rstrip(". ") or "Notatka"


def render(
    *, memory_id: str, title: str, body: str, tags: list[str], project: str | None, approved_at: datetime
) -> str:
    # A JSON string is also a valid YAML string.
    front = [
        f"jarvis_id: {memory_id}",
        f"approved_at: {approved_at.isoformat(timespec='seconds')}",
        *([f"project: {json.dumps(project, ensure_ascii=False)}"] if project else []),
        f"tags: {json.dumps(tags, ensure_ascii=False)}",
    ]
    return "---\n" + "\n".join(front) + f"\n---\n\n# {title}\n\n{body}\n"


def parse(path: str, raw: bytes) -> NoteFile:
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    front = _FRONT.match(text)
    found = _ID.search(front[1]) if front else None
    body = (text[front.end() :] if front else text).strip()
    title = Path(path).stem
    if body.startswith("# "):
        first, _, rest = body.partition("\n")
        title, body = first[2:].strip() or title, rest.strip()
    return NoteFile(path, hashlib.sha256(raw).digest(), found and found[1], title, body)


class Vault:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._cache: dict[str, tuple[tuple[int, int], NoteFile]] = {}

    def _inside(self, relative: str) -> Path:
        path = self.root / relative
        if not path.parent.resolve().is_relative_to(self.root) or path.is_symlink():
            raise OSError("path leaves the vault")
        return path

    def create(self, folder: str, title: str, content: str) -> NoteFile:
        """Write a new file. Takes another name when the file exists, and never replaces it."""
        raw, name = content.encode(), file_name(title)
        # Checked before mkdir too, or a link could make folders outside.
        self._inside(f"{folder}/x")
        (self.root / folder).mkdir(parents=True, exist_ok=True)
        for n in range(1, 1000):
            relative = f"{folder}/{name}{f' ({n})' if n > 1 else ''}.md"
            try:
                fd = os.open(self._inside(relative), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            except FileExistsError:
                continue
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            return parse(relative, raw)
        raise OSError("no free file name")

    def scan(self) -> list[NoteFile]:
        """All readable notes. Hidden folders and links are skipped, and unchanged files are not read again."""
        seen = {}
        if not self.root.is_dir():
            raise OSError("the vault folder is missing")
        for folder, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                path = Path(folder, name)
                if not name.endswith(".md") or name.startswith(".") or path.is_symlink():
                    continue
                relative = path.relative_to(self.root).as_posix()
                old = self._cache.get(relative)
                try:
                    stat = path.stat()
                    key = (stat.st_mtime_ns, stat.st_size)
                    if old and (old[0] == key or time.time() - stat.st_mtime < SETTLE_SECONDS):
                        seen[relative] = old
                    elif stat.st_size <= MAX_BYTES:
                        seen[relative] = (key, parse(relative, path.read_bytes()))
                except (OSError, UnicodeDecodeError) as e:
                    log.warning("cannot read a note: %s", type(e).__name__)
                    if old:
                        seen[relative] = old
        self._cache = seen
        return [note for _, note in seen.values()]

    def trash(self, relative: str) -> str | None:
        """Move a note to the vault's own trash folder, as Obsidian does. Returns None when the file is gone."""
        source, bin_ = self._inside(relative), self._inside(".trash")
        if not source.is_file():
            return None
        bin_.mkdir(exist_ok=True)
        for n in range(1, 1000):
            target = bin_ / f"{source.stem}{f' ({n})' if n > 1 else ''}.md"
            if not target.exists():
                source.rename(target)
                return target.relative_to(self.root).as_posix()
        raise OSError("no free file name")
