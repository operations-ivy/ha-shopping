"""What the app remembers beside Home Assistant's list: section picks and how
often each thing is bought. One small JSON file on the app's volume, rewritten
atomically; a missing or unreadable file starts empty."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import brick_observe

from .aisles import normalize

log = brick_observe.get_logger(__name__)


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.picked: dict[str, str] = {}  # normalized name -> section
        self.bought: dict[str, int] = {}  # normalized name -> times checked off
        self.names: dict[str, str] = {}  # normalized name -> how it was last written
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
            picked = dict(data.get("picked", {}))
            bought = {k: int(v) for k, v in data.get("bought", {}).items()}
            names = dict(data.get("names", {}))
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, AttributeError) as error:
            log.warning("store unreadable, starting empty", path=str(self.path), error=str(error))
            return
        self.picked, self.bought, self.names = picked, bought, names

    def _save(self) -> None:
        """Write the file atomically. The caller holds the lock."""
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"picked": self.picked, "bought": self.bought, "names": self.names}, indent=1))
        tmp.replace(self.path)

    def pick(self, name: str, section: str) -> None:
        with self._lock:
            self.picked[normalize(name)] = section
            self._save()

    def record_bought(self, name: str) -> None:
        key = normalize(name)
        if not key:
            return
        with self._lock:
            self.bought[key] = self.bought.get(key, 0) + 1
            self.names[key] = name.strip()
            self._save()

    def suggestions(self, exclude: set[str], limit: int = 12) -> list[str]:
        """The most often bought things not already on the list, as last written."""
        with self._lock:
            ranked = sorted(self.bought.items(), key=lambda kv: (-kv[1], kv[0]))
            return [self.names.get(key, key) for key, _ in ranked if key not in exclude][:limit]
