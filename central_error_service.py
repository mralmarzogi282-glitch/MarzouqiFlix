"""Central, secret-safe local error journal for MarzouqiFlix."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from threading import RLock

_LOCK = RLock()
_SECRET_RE = re.compile(r"(?i)(password|passphrase|token|secret|authorization|api[_-]?key|cookie|session)(\s*[:=]\s*)([^\s,;&]+)")
_BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=-]+")


def _redact(value: object) -> str:
    text = str(value)
    text = _BEARER_RE.sub(r"\1 [REDACTED]", text)
    text = _SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
    return text[:2000]


def log_error(log_root: str | Path, source: str, message: object, *, level: str = "error") -> dict:
    root = Path(log_root)
    root.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "level": level if level in {"warning", "error", "critical"} else "error",
        "source": _redact(source)[:200],
        "message": _redact(message),
    }
    path = root / "central-errors.jsonl"
    with _LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def read_errors(log_root: str | Path, limit: int = 50) -> list[dict]:
    path = Path(log_root) / "central-errors.jsonl"
    if not path.is_file():
        return []
    entries: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        for line in reversed(lines[-max(1, min(limit, 200)):]):
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    entries.append(item)
            except json.JSONDecodeError:
                continue
    except OSError:
        return []
    return entries
