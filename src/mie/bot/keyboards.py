from __future__ import annotations


def parse_approval_callback(data: str) -> tuple[str, int]:
    """Parse callback data like ``'publish:42'`` into ``('publish', 42)``.

    Raises ``ValueError`` if the format is invalid or the action is unknown.
    """
    parts = data.split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid callback format: {data}")
    action, raw_id = parts
    if action not in ("publish", "edit", "ignore"):
        raise ValueError(f"Unknown action: {action}")
    return action, int(raw_id)
