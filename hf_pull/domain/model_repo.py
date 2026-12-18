"""ModelRepo: Hub repository identity and local folder association."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelRepo:
    """Identify a Hugging Face Hub model repository by repo ID and associate
    it with its local model folder.
    """

    repo_id: str
    local_dir: Path
