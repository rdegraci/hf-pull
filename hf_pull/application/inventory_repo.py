"""inventory_repo: Hub inventory of paths, sizes, and digests."""

from __future__ import annotations

from typing import Any


def inventory_repo(repo_id: str, **kwargs: Any) -> list[Any]:
    """Inventory a Hub model repository through HubClient and return file
    paths, expected byte sizes, and any available digests.
    """
    raise NotImplementedError
