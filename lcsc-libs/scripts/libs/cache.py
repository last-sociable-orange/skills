"""On-disk response cache so re-runs and ``--offline`` never touch the network.

Entries are keyed by a hash of the URL and stored as raw bytes with a small JSON
sidecar, so a cached STEP file can be re-used verbatim and an API response can be
re-parsed after a parser change.

If the configured directory is not writable — a sandboxed ``%LOCALAPPDATA%`` is the
usual case — entries go to ``./.lcsc-libs-cache`` instead of switching the cache off,
which is what a strict read-only cache would otherwise have to do.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TTL = 7 * 24 * 3600.0
FALLBACK_DIRNAME = ".lcsc-libs-cache"


def default_cache_dir() -> Path:
    override = os.environ.get("LCSC_LIBS_CACHE", "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME")
    if base:
        return Path(base) / "lcsc-libs" / "cache"
    return Path.home() / ".cache" / "lcsc-libs"


@dataclass
class CacheEntry:
    path: Path
    meta: dict


class ResponseCache:
    """Content cache with a TTL; ``ttl=0`` disables reads and writes entirely."""

    def __init__(self, directory: Path | str | None = None, *, ttl: float = DEFAULT_TTL) -> None:
        self.directory = Path(directory).expanduser() if directory else default_cache_dir()
        self.ttl = max(0.0, float(ttl))
        #: Directories the cache fell back to after the primary refused a write.
        self.fallbacks: list[Path] = []

    @property
    def enabled(self) -> bool:
        return self.ttl > 0

    @property
    def directories(self) -> list[Path]:
        """Every directory reads consult, primary first.

        The cwd fallback joins the list whenever it exists on disk, not only once
        ``put()`` has fallen back to it: a later process starts with empty
        ``fallbacks``, and without this the entries an earlier run parked there —
        the only runs that needed the fallback — would never be read again.
        """
        directories = [self.directory]
        cwd_fallback = Path.cwd() / FALLBACK_DIRNAME
        if cwd_fallback != self.directory and cwd_fallback.is_dir():
            directories.append(cwd_fallback)
        for directory in self.fallbacks:
            if directory not in directories:
                directories.append(directory)
        return directories

    def _paths(self, directory: Path, url: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
        return directory / f"{digest}.bin", directory / f"{digest}.json"

    def _read(self, directory: Path, url: str) -> bytes | None:
        body, meta = self._paths(directory, url)
        if not body.exists() or not meta.exists():
            return None
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if info.get("url") != url:
            return None
        stored = float(info.get("stored_at") or 0)
        if self.ttl and (time.time() - stored) > self.ttl:
            return None
        try:
            return body.read_bytes()
        except OSError:
            return None

    def _write(self, directory: Path, url: str, payload: bytes, extension: str) -> bool:
        body, meta = self._paths(directory, url)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            body.write_bytes(payload)
            meta.write_text(json.dumps({
                "url": url,
                "stored_at": time.time(),
                "bytes": len(payload),
                "extension": extension,
            }), encoding="utf-8")
            return True
        except OSError:
            return False

    def get(self, url: str) -> bytes | None:
        if not self.enabled:
            return None
        for directory in self.directories:
            hit = self._read(directory, url)
            if hit is not None:
                return hit
        return None

    def put(self, url: str, payload: bytes, *, extension: str = ".bin") -> None:
        if not self.enabled:
            return
        if self._write(self.directory, url, payload, extension):
            return
        fallback = Path.cwd() / FALLBACK_DIRNAME
        if self._write(fallback, url, payload, extension):
            if fallback not in self.fallbacks:
                self.fallbacks.append(fallback)
                print(f"lcsc-libs: {self.directory} is not writable; caching responses in "
                      f"{fallback}", file=sys.stderr)
            return
        # Nothing writable anywhere: a broken cache must never break a fetch.
        self.ttl = 0.0

    def clear(self) -> int:
        removed = 0
        for directory in self.directories:
            if not directory.is_dir():
                continue
            for entry in directory.glob("*"):
                try:
                    entry.unlink()
                    removed += 1
                except OSError:
                    continue
        return removed
