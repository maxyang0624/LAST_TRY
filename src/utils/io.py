from __future__ import annotations

from pathlib import Path


def resolve_path(path: str, cwd: Path) -> Path:
    p = Path(path.strip().strip("'\""))
    if p.is_absolute():
        return p
    if p.exists():
        return p.resolve()
    q = cwd / p
    if q.exists() or cwd.exists():
        return q
    return p

