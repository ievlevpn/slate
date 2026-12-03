"""Atomic JSON session persistence and deduplicated slide asset storage."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
SAFE_ASSET_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,80}$")


def default_data_dir() -> Path:
    env = os.environ.get("SLATE_DATA_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".slate"


class SessionStore:
    """Stores lecture sessions as atomic JSON files and slide backdrops as assets."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.root = (data_dir or default_data_dir()).expanduser()
        self.sessions_dir = self.root / "sessions"
        self.assets_dir = self.root / "assets"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self._save_lock = threading.Lock()

    def _session_path(self, session_id: str) -> Path:
        if not SAFE_ID_RE.match(session_id):
            raise ValueError(f"Invalid session id: {session_id!r}")
        return self.sessions_dir / f"{session_id}.json"

    def save_session(self, payload: dict[str, Any]) -> None:
        sid = str(payload["id"])
        path = self._session_path(sid)
        tmp = path.with_suffix(".json.tmp")
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        with self._save_lock:
            tmp.write_bytes(data)
            os.replace(tmp, path)

    def load_session(self, session_id: str) -> dict[str, Any] | None:
        try:
            path = self._session_path(session_id)
        except ValueError:
            return None
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def delete_session(self, session_id: str) -> bool:
        try:
            path = self._session_path(session_id)
        except ValueError:
            return False
        if path.exists():
            path.unlink()
            return True
        return False

    def list_sessions(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for path in self.sessions_dir.glob("*.json"):
            try:
                raw = json.loads(path.read_text("utf-8"))
                pages = raw.get("pages") or []
                stroke_count = sum(len(p.get("strokes") or []) for p in pages)
                items.append(
                    {
                        "id": raw.get("id", path.stem),
                        "title": raw.get("title", "Untitled Lecture"),
                        "createdAt": raw.get("createdAt", 0),
                        "updatedAt": raw.get("updatedAt", 0),
                        "pageCount": len(pages),
                        "strokeCount": stroke_count,
                    }
                )
            except (OSError, json.JSONDecodeError):
                continue
        items.sort(key=lambda s: s.get("updatedAt", 0), reverse=True)
        return items

    def latest_session_id(self) -> str | None:
        sessions = self.list_sessions()
        return sessions[0]["id"] if sessions else None

    def make_session_id(self) -> str:
        return time.strftime("lec-%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"

    def save_asset(self, data: bytes, ext: str) -> str:
        clean_ext = re.sub(r"[^a-z0-9]", "", ext.lower().lstrip(".")) or "png"
        if clean_ext == "jpeg":
            clean_ext = "jpg"
        if clean_ext not in ("png", "jpg", "webp", "gif"):
            clean_ext = "png"
        digest = hashlib.sha256(data).hexdigest()[:16]
        filename = f"{digest}.{clean_ext}"
        dest = self.assets_dir / filename
        if not dest.exists():
            tmp = dest.with_suffix(f".{clean_ext}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        return filename

    def read_asset(self, filename: str) -> tuple[bytes, str] | None:
        if not SAFE_ASSET_RE.match(filename) or "/" in filename or ".." in filename:
            return None
        path = self.assets_dir / filename
        if not path.is_file():
            return None
        ext = path.suffix.lower().lstrip(".")
        mime = {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
            "gif": "image/gif",
        }.get(ext, "application/octet-stream")
        return path.read_bytes(), mime

    def prune_unused_assets(
        self,
        extra_urls: set[str] | None = None,
        min_age_sec: float = 60.0,
    ) -> int:
        """Delete orphaned slide/layer assets no longer referenced by any saved session."""
        referenced: set[str] = set()
        prefix = "/api/assets/"

        def _collect_url(u: Any) -> None:
            if isinstance(u, str) and u.startswith(prefix):
                referenced.add(u[len(prefix) :])

        for u in extra_urls or ():
            _collect_url(u)

        for spath in self.sessions_dir.glob("*.json"):
            try:
                raw = json.loads(spath.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                # Never prune if a session file is unreadable/corrupt
                return 0
            for pg in raw.get("pages") or []:
                _collect_url(pg.get("backdrop"))
                for ly in pg.get("layers") or []:
                    _collect_url(ly.get("src"))

        now = time.time()
        removed = 0
        for apath in self.assets_dir.iterdir():
            if not apath.is_file() or apath.name.endswith(".tmp"):
                continue
            if apath.name in referenced:
                continue
            try:
                if min_age_sec > 0 and (now - apath.stat().st_mtime) < min_age_sec:
                    continue
                apath.unlink()
                removed += 1
            except OSError:
                continue
        return removed
