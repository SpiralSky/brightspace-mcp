"""Campus backend connection settings, compatible with Campus Assistant."""

import os
from dataclasses import dataclass, field
from pathlib import Path


def _data_dir() -> Path:
    return Path(os.environ.get("CAMPUS_DATA_DIR") or
                Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "campus-assistant")


@dataclass
class Config:
    data_dir: Path = field(default_factory=_data_dir)
    host: str = field(default_factory=lambda: os.environ.get("CAMPUS_API_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("CAMPUS_API_PORT", "8765")))

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"
