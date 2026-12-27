"""Structured JSONL trace logging and hardware-agnostic session checkpointing."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


class TraceStore:
    """Manages llm_calls.jsonl, episodes.jsonl, and atomic session_state.json."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.llm_calls_path = self.output_dir / "llm_calls.jsonl"
        self.episodes_path = self.output_dir / "episodes.jsonl"
        self.state_path = self.output_dir / "session_state.json"

    def append_llm_call(self, record: dict[str, Any]) -> None:
        entry = {"timestamp": time.time(), **record}
        with self.llm_calls_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()

    def append_episode(self, record: dict[str, Any]) -> None:
        entry = {"timestamp": time.time(), **record}
        with self.episodes_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def save_state(self, state: dict[str, Any]) -> None:
        tmp = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state_path)

    def load_state(self) -> dict[str, Any] | None:
        if not self.state_path.is_file():
            return None
        return json.loads(self.state_path.read_text(encoding="utf-8"))
