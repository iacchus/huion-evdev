#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path

from dollar_one import StrokeTemplate


class StrokeStorage:
    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path

    def load_all(self) -> list[StrokeTemplate]:
        if not self.file_path.exists():
            return []
        try:
            data = json.loads(self.file_path.read_text(encoding="utf-8"))
            return [StrokeTemplate.from_dict(item) for item in data]
        except (json.JSONDecodeError, KeyError, TypeError):
            return []

    def save_gesture(self, gesture: StrokeTemplate) -> StrokeTemplate:
        templates = self.load_all()
        max_id = max((g.id or 0 for g in templates), default=0)

        replaced = False
        for idx, existing in enumerate(templates):
            if existing.name == gesture.name and existing.profile == gesture.profile:
                gesture.id = existing.id if existing.id is not None else max_id + 1
                templates[idx] = gesture
                replaced = True
                break

        if not replaced:
            if gesture.id is None:
                gesture.id = max_id + 1
            templates.append(gesture)

        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_text(
            json.dumps([g.to_dict() for g in templates], indent=2),
            encoding="utf-8",
        )
        return gesture

    def delete_gesture(self, identifier: str) -> bool:
        templates = self.load_all()
        if identifier.isdigit():
            target_id = int(identifier)
            filtered = [g for g in templates if g.id != target_id]
        else:
            filtered = [g for g in templates if g.name != identifier]

        if len(filtered) == len(templates):
            return False

        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_text(
            json.dumps([g.to_dict() for g in filtered], indent=2),
            encoding="utf-8",
        )
        return True


def append_history(history_file: Path, entry: dict[str, object], limit: int = 50) -> None:
    if limit <= 0:
        return
    try:
        items = json.loads(history_file.read_text(encoding="utf-8")) if history_file.exists() else []
    except json.JSONDecodeError:
        items = []
    items.insert(0, entry)
    history_file.parent.mkdir(parents=True, exist_ok=True)
    history_file.write_text(json.dumps(items[:limit], indent=2), encoding="utf-8")
