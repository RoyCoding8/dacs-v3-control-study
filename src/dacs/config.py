"""Runtime configuration for DACS v3.0 benchmark runs."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class RunConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    temperature: float = 0.7
    max_tokens: int = 1024
    max_workers: int = 10
    request_timeout_s: int = 120
    reasoning_effort: Optional[str] = "low"
    output_dir: Path = Path("dacs_v3_outputs")

    @classmethod
    def from_env(cls, **overrides: object) -> "RunConfig":
        defaults = {
            "base_url": os.getenv("DACS_BASE_URL", cls.base_url),
            "api_key": os.getenv("DACS_API_KEY") or os.getenv("OPENAI_API_KEY") or "",
            "temperature": cls.temperature,
            "max_tokens": cls.max_tokens,
            "max_workers": cls.max_workers,
            "request_timeout_s": cls.request_timeout_s,
            "reasoning_effort": cls.reasoning_effort,
            "output_dir": cls.output_dir,
        }
        for key, value in overrides.items():
            if value is not None:
                defaults[key] = value
        if isinstance(defaults["output_dir"], str):
            defaults["output_dir"] = Path(defaults["output_dir"])
        return cls(**defaults)
