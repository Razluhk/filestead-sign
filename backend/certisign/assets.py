"""Resolve the current hashed frontend assets from Vite's build manifest."""

from __future__ import annotations

import json
from pathlib import Path


def bundle_paths(frontend_dist: Path) -> tuple[str, str]:
    """Return current script and style paths without their extensions."""
    manifest_path = frontend_dist / ".vite" / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        module_path = Path(manifest["index.html"]["file"])
        script_path = module_path.with_suffix(".js")
        style_path = Path(manifest["style.css"]["file"])
    except (KeyError, OSError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("frontend/dist manifest is incomplete") from exc
    if not (frontend_dist / script_path).is_file() or not (
        frontend_dist / style_path
    ).is_file():
        raise RuntimeError("frontend/dist incomplete - run: cd frontend; npm run build")
    return str(script_path.with_suffix("")).replace("\\", "/"), str(
        style_path.with_suffix("")
    ).replace("\\", "/")
