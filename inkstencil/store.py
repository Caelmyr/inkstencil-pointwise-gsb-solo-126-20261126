"""Keep the two captures immutable and validate same-revision updates."""

import json
from pathlib import Path
from threading import RLock
from uuid import uuid4

from image_lab.validation import Conflict, Invalid, choice, identifier, integer, object_value, text

from . import geometry

SIDES = ("reference", "impression")


class Cards:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()

    def folder(self, key):
        folder = self.root / identifier(key)
        if not (folder / "card.json").is_file():
            raise Invalid("没有找到这份印样卡")
        return folder

    def read(self, key, revision=None):
        with self.lock:
            card = json.loads((self.folder(key) / "card.json").read_text(encoding="utf-8"))
            if revision is not None and integer(revision, "工作版本", 1) != card["revision"]:
                raise Conflict("印样卡已经改动，请重新打开")
            return card

    @staticmethod
    def commit(folder, card):
        stage = folder / (uuid4().hex + ".tmp")
        stage.write_text(json.dumps(card, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        stage.replace(folder / "card.json")

    def list(self):
        with self.lock:
            rows = []
            for path in self.root.glob("*/card.json"):
                card = json.loads(path.read_text(encoding="utf-8"))
                rows.append({**{key: card[key] for key in ("id", "name", "synthetic", "revision")},
                             "modified_ns": path.stat().st_mtime_ns})
            return sorted(rows, key=lambda row: (-row["modified_ns"], row["id"]))

    def create(self, name, captures, settings=None, synthetic=False):
        name = text(name, "印样卡名称", 80, False)
        sources = {}
        for side in SIDES:
            title, (width, height), _ = captures[side]
            sources[side] = {"name": text(title, "原片名称", 140, False), "width": width, "height": height}
        key = uuid4().hex
        card = {"id": key, "revision": 1, "name": name, "synthetic": synthetic, "sources": sources}
        source_sizes = geometry.sizes(card)
        card["settings"] = geometry.normalize(settings or geometry.defaults(source_sizes), source_sizes)

        with self.lock:
            if len(self.list()) >= 120:
                raise Invalid("印样卡库已达120份")
            folder = self.root / key
            folder.mkdir()
            for side in SIDES:
                (folder / f"{side}.png").write_bytes(captures[side][2])
            self.commit(folder, card)
        return card

    def update(self, key, value):
        with self.lock:
            current = self.read(key, integer(value.get("revision"), "工作版本", 1))
            incoming = object_value(value.get("settings", {}), "印样设置")
            merged = {**current["settings"], **incoming}
            current.update(
                name=text(value.get("name", current["name"]), "印样卡名称", 80, False),
                settings=geometry.normalize(merged, geometry.sizes(current)),
                revision=current["revision"] + 1,
            )
            self.commit(self.folder(key), current)
            return current

    def mutate(self, key, revision, change):
        """Apply one locked, revision-checked change to a card."""
        with self.lock:
            current = self.read(key, integer(revision, "工作版本", 1))
            change(current)
            current["revision"] += 1
            self.commit(self.folder(key), current)
            return current

    def photo(self, key, side):
        return self.folder(key) / f"{choice(side, '图像一侧', SIDES)}.png"
