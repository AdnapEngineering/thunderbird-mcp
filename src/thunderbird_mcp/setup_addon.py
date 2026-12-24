"""`thunderbird-mcp install-addon`: register the native host and build the add-on file."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from . import host

PROJECT = Path(__file__).resolve().parents[2]
EXTENSION = PROJECT / "extension"


def build_xpi(dest_dir: Path) -> Path:
    version = json.loads((EXTENSION / "manifest.json").read_text())["version"]
    dest_dir.mkdir(parents=True, exist_ok=True)
    xpi = dest_dir / f"thunderbird-mcp-bridge-{version}.xpi"
    with zipfile.ZipFile(xpi, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("manifest.json", "background.js"):
            z.write(EXTENSION / name, name)
    return xpi


def register_host(manifest_dir: Path) -> Path:
    gecko_id = json.loads((EXTENSION / "manifest.json").read_text())["browser_specific_settings"]["gecko"]["id"]
    script = Path(host.__file__).resolve()
    script.chmod(0o755)
    manifest_dir.mkdir(parents=True, exist_ok=True)
    path = manifest_dir / "thunderbird_mcp.json"
    path.write_text(
        json.dumps(
            {
                "name": "thunderbird_mcp",
                "description": "Relay between Thunderbird and the thunderbird-mcp server",
                "path": str(script),
                "type": "stdio",
                "allowed_extensions": [gecko_id],
            },
            indent=2,
        )
        + "\n"
    )
    return path


def install() -> None:
    print("Native host registered:", register_host(Path.home() / ".mozilla" / "native-messaging-hosts"))
    print("Add-on built:", build_xpi(PROJECT / "dist"))
    print("Next: Thunderbird > Add-ons Manager > gear menu > Install Add-on From File, and pick that .xpi")
