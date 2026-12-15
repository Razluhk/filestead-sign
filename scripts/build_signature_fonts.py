"""Build the handwriting fonts the signature stamp renders with.

The three OFL families ship to the browser as npm packages (@fontsource/*),
which contain only per-subset woff/woff2 files. FreeType - and therefore
Pillow, which draws the stamp - needs a plain TTF, and it needs ONE file
per family: Pillow has no font fallback, so a name whose characters are
split across the `latin` and `latin-ext` subsets would render half of its
glyphs as .notdef boxes into a signed document.

So this script merges the two subsets of each family into a single TTF and
writes the result plus a machine-readable coverage map into the backend
package. Both are committed; the running container never converts fonts.

Run after changing a font, a weight or an @fontsource version:

    py -3.11 scripts/build_signature_fonts.py

Requires fontTools (`pip install fonttools`) and the frontend's
node_modules; neither is needed at runtime. woff (not woff2) is read on
purpose - it is zlib-compressed, so no brotli dependency is involved.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from fontTools.merge import Merger
from fontTools.ttLib import TTFont

REPO = Path(__file__).resolve().parent.parent
NODE_MODULES = REPO / "frontend" / "node_modules" / "@fontsource"
OUT_DIR = REPO / "backend" / "filestead_sign" / "fonts"

# family -> (npm package, weight, output stem). The weight must match the
# one the frontend preview imports in main.ts, otherwise the preview and
# the stamped result differ in stroke thickness.
FAMILIES = {
    "caveat": ("caveat", 600, "Caveat-600"),
    "allura": ("allura", 400, "Allura-400"),
    "kalam": ("kalam", 400, "Kalam-400"),
}

# Kept deliberately identical across families so switching style can never
# change WHETHER a name is renderable, only how it looks.
SUBSETS = ("latin", "latin-ext")


def _subset_woff(package: str, subset: str, weight: int) -> Path:
    path = NODE_MODULES / package / "files" / f"{package}-{subset}-{weight}-normal.woff"
    if not path.is_file():
        raise SystemExit(f"missing {path} - run `npm install` in frontend/ first")
    return path


def _coverage_ranges(codepoints: set[int]) -> list[list[int]]:
    """Compress a codepoint set into sorted [start, end] ranges."""
    ranges: list[list[int]] = []
    for cp in sorted(codepoints):
        if ranges and cp == ranges[-1][1] + 1:
            ranges[-1][1] = cp
        else:
            ranges.append([cp, cp])
    return ranges


def build(family: str, package: str, weight: int, stem: str, workdir: Path) -> dict:
    parts: list[str] = []
    for subset in SUBSETS:
        font = TTFont(_subset_woff(package, subset, weight))
        font.flavor = None  # woff container -> plain TTF; the outlines are untouched
        part = workdir / f"{family}-{subset}.ttf"
        font.save(part)
        parts.append(str(part))

    merged_path = workdir / f"{family}.ttf"
    Merger().merge(parts).save(merged_path)

    merged = TTFont(merged_path)
    codepoints = set(merged.getBestCmap())
    target = OUT_DIR / f"{stem}.ttf"
    shutil.copyfile(merged_path, target)

    license_src = NODE_MODULES / package / "LICENSE"
    if license_src.is_file():
        shutil.copyfile(license_src, OUT_DIR / f"{stem}.LICENSE.txt")

    print(
        f"{family}: {target.name} "
        f"({target.stat().st_size // 1024} KiB, {len(codepoints)} codepoints)"
    )
    return {
        "file": target.name,
        "family": merged["name"].getDebugName(1),
        "weight": weight,
        "coverage": _coverage_ranges(codepoints),
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        for family, (package, weight, stem) in FAMILIES.items():
            manifest[family] = build(family, package, weight, stem, workdir)

    (OUT_DIR / "fonts.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {OUT_DIR / 'fonts.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
