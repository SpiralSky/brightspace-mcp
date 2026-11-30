"""Read the backend-created local token; never create or rotate credentials."""

from pathlib import Path


def read_token(data_dir: Path) -> str | None:
    try:
        return (data_dir / ".daemon-token").read_text().strip() or None
    except OSError:
        return None
