"""Saves attachments into one folder. The email picks the file name, so nothing here trusts it."""

from __future__ import annotations

import itertools
import os
import re
from pathlib import Path

MAX_NAME_BYTES = 200  # file systems allow 255; leaves room for " (12)"


def folder() -> Path:
    """Only the user can change this folder, through the environment. No tool argument does."""
    return Path(os.environ.get("THUNDERBIRD_MCP_ATTACHMENTS") or "~/Downloads/thunderbird-attachments").expanduser()


def safe_name(name: str) -> tuple[str, str]:
    """(stem, suffix) without folders, hidden-file dots, control characters or anything odd."""
    name = re.split(r"[/\\]", name)[-1]
    name = re.sub(r"[^\w .,()+=@&'-]", "_", name).lstrip(" .-").rstrip(" .")
    stem, suffix = os.path.splitext(name)
    if len(suffix.encode()) > 20:
        stem, suffix = name, ""
    stem = stem.encode()[: MAX_NAME_BYTES - len(suffix.encode())].decode(errors="ignore")
    return stem or "attachment", suffix


def save(name: str, data: bytes) -> Path:
    """Write a new file and return its path. Never replaces a file or follows a link."""
    dest = folder()
    dest.mkdir(parents=True, exist_ok=True)
    stem, suffix = safe_name(name)
    for n in itertools.count():
        target = dest / (f"{stem} ({n}){suffix}" if n else f"{stem}{suffix}")
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with open(fd, "wb") as f:
            f.write(data)
        return target
