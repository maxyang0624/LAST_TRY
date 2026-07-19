from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict
import os


@dataclass
class Config:
    data: Dict[str, Any] = field(default_factory=dict)
    source_dir: Path = field(default_factory=Path.cwd)

    @property
    def provider(self):
        return str(self.data.get("provider", "") or "").strip().lower()

    @property
    def router_mode(self):
        # llm_first (default): the LLM is the primary planner and the deterministic
        # regex router is the offline fallback (used when no LLM is configured/reachable
        # or the LLM declines). Other modes: rules_first (regex first, LLM on miss) and
        # llm_only (no regex fallback).
        return str(self.data.get("router_mode", "llm_first") or "llm_first").strip().lower()

    @property
    def anthropic_key(self):
        return self.data.get("anthropic", {}).get("api_key")

    @property
    def anthropic_model(self):
        # Honor the model named in the evaluation config (Figure 6 of the spec)
        # and fall back to the contest-selected Claude 4.5 Haiku snapshot only
        # when the config omits it. The harness supplies the config, so ignoring
        # its model field would be a single point of failure.
        configured = self.data.get("anthropic", {}).get("model")
        return str(configured).strip() if configured else "claude-haiku-4-5-20251001"

    @property
    def openai_key(self):
        return self.data.get("openai", {}).get("api_key")

    @property
    def openai_model(self):
        configured = self.data.get("openai", {}).get("model")
        return str(configured).strip() if configured else "gpt-4o-mini"

    @property
    def temperature(self):
        v = self.data.get("generation", {}).get("temperature", 0)
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    @property
    def max_output_tokens(self):
        v = self.data.get("generation", {}).get("max_output_tokens", 1024)
        try:
            return int(v)
        except (TypeError, ValueError):
            return 1024

    @property
    def openroad_binary(self):
        return self.data.get("openroad", {}).get("binary", "openroad")

    @property
    def openroad_liberty(self):
        return self.data.get("openroad", {}).get("liberty")

    @property
    def openroad_lef(self):
        return self.data.get("openroad", {}).get("lef")

    @property
    def openroad_sdc(self):
        return self.data.get("openroad", {}).get("sdc")

    @property
    def openroad_timeout(self):
        value = self.data.get("openroad", {}).get("timeout", 60)
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return 60

    @property
    def openroad_enabled(self):
        value = str(self.data.get("openroad", {}).get("enabled", "true")).lower()
        return value not in {"0", "false", "no", "off"}

    def resolve_openroad_path(self, value, base=None):
        if not value:
            return None
        value = os.path.expandvars(os.path.expanduser(str(value)))
        path = Path(value)
        if not path.is_absolute():
            path = Path(base) / path if base is not None else self.source_dir / path
        return path.resolve()

    @property
    def yosys_binary(self):
        return self.data.get("yosys", {}).get("binary", "tools/yosys/bin/yosys")

    @property
    def yosys_timeout(self):
        value = self.data.get("yosys", {}).get("timeout", 180)
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return 180

    @property
    def yosys_enabled(self):
        value = str(self.data.get("yosys", {}).get("enabled", "true")).lower()
        return value not in {"0", "false", "no", "off"}


def _set_nested(root, key, val):
    cur = root
    parts = key.split(".")
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = val.strip().strip("'\"")


def load_config(path: str | None) -> Config:
    data: Dict[str, Any] = {}
    if not path:
        return Config(data)
    p = Path(path)
    if not p.exists():
        return Config(data)
    current = None
    for raw in p.read_text().splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not line.startswith(" ") and line.endswith(":"):
            current = line[:-1].strip()
            data.setdefault(current, {})
            continue
        if ":" in line:
            k, v = line.strip().split(":", 1)
            key = f"{current}.{k}" if current and raw.startswith(" ") else k
            _set_nested(data, key, v)
    return Config(data, p.parent.resolve())
