"""Which store section an item belongs in: a keyword guess, or what the user picked."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

OTHER = "other"
_FILLER = frozenset({"x", "of"})  # "2 x milk", "bag of rice"
DEFAULT_FILE = Path(__file__).with_name("aisles.yaml")


def normalize(name: str) -> str:
    """The key an item is remembered by: lowercase words, no counts or punctuation.

    "2 x Milk!" and "milk" are the same thing to buy.
    """
    words = re.findall(r"[a-z][a-z'&-]*", name.lower())
    return " ".join(word for word in words if word not in _FILLER)


@dataclass(frozen=True)
class Section:
    name: str
    patterns: tuple[re.Pattern[str], ...]


class Aisles:
    def __init__(self, sections: list[dict[str, Any]]) -> None:
        self.sections = [
            Section(s["name"], tuple(re.compile(rf"\b{re.escape(normalize(w))}\b") for w in s["words"]))
            for s in sections
        ]
        self.order = [s.name for s in self.sections] + [OTHER]

    @classmethod
    def load(cls, path: Path = DEFAULT_FILE) -> Aisles:
        return cls(yaml.safe_load(path.read_text())["sections"])

    def guess(self, name: str) -> str:
        """The first section (in the YAML's order) with a word in the name, else "other"."""
        key = normalize(name)
        for section in self.sections:
            if any(p.search(key) for p in section.patterns):
                return section.name
        return OTHER

    def section(self, name: str, picked: dict[str, str]) -> str:
        """The user's pick for this item if there is one, else the guess."""
        choice = picked.get(normalize(name))
        return choice if choice in self.order else self.guess(name)
