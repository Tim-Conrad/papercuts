"""The icon URLs of a web app manifest carry the content of the icon: icon-192.png?v=<sha256>.

icon-urls.py stamp SITE OUT         write each manifest of SITE with versioned icon URLs to OUT
icon-urls.py check SITE [OVERLAY]   fail if a manifest names an icon without the version of its file,
                                    or an SVG without width and height
icon-urls.py source ICON_DIR        fail if the PNG icons were not made from this icon.svg

Owned by the app template (docs/stack.md, "Icon updates").
"""

import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


def manifests(site: Path) -> list[Path]:
    return sorted(p for p in site.rglob("*.webmanifest") if p.is_file())


def icons(manifest: dict) -> list[dict]:
    return [*manifest.get("icons", []), *(i for s in manifest.get("shortcuts", []) for i in s.get("icons", []))]


def icon_file(src: str, site: Path, folder: Path) -> Path | None:
    url = urlsplit(src)
    if url.scheme or url.netloc:
        return None
    file = site / url.path.lstrip("/") if url.path.startswith("/") else folder / url.path
    if not file.is_file():
        sys.exit(f"icon-urls: the manifest names {src}, which the site lacks")
    return file


def versioned(src: str, site: Path, folder: Path) -> str:
    file = icon_file(src, site, folder)
    return f"{urlsplit(src).path}?v={hashlib.sha256(file.read_bytes()).hexdigest()[:10]}" if file else src


def has_size(svg: str) -> bool:
    root = re.search(r"<svg\b[^>]*>", svg)
    return bool(root) and all(re.search(rf'\s{side}="[\d.]+(px)?"', root[0]) for side in ("width", "height"))


def stamp(site: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for path in manifests(site):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        for icon in icons(manifest):
            icon["src"] = versioned(icon["src"], site, path.parent)
        target = out / path.relative_to(site)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check(site: Path, overlay: Path | None) -> None:
    stale = []
    for path in manifests(site):
        name = path.relative_to(site)
        served = overlay / name if overlay and (overlay / name).is_file() else path
        for icon in icons(json.loads(served.read_text(encoding="utf-8"))):
            want = versioned(icon["src"], site, path.parent)
            if icon["src"] != want:
                stale.append(f"{name}: {icon['src']} must be {want}")
            file = icon_file(icon["src"], site, path.parent)
            if file and file.suffix == ".svg" and not has_size(file.read_text(encoding="utf-8")):
                stale.append(f"{name}: {icon['src']} needs width and height (Chrome drops the update)")
    if stale:
        sys.exit("icon-urls: an installed app would keep its old icon\n  " + "\n  ".join(stale))


def source(folder: Path) -> None:
    if not (folder / "icons/icon-192.png").is_file():
        return
    record = folder / "icons/source.sha256"
    have = record.read_text(encoding="utf-8").strip() if record.is_file() else ""
    if have != hashlib.sha256((folder / "icon.svg").read_bytes()).hexdigest():
        sys.exit("icon-urls: the PNG icons do not come from this icon.svg: run `nix run .#icons`")


if __name__ == "__main__":
    command, *paths = sys.argv[1:]
    dirs = [Path(p) for p in paths]
    if command == "stamp":
        stamp(dirs[0], dirs[1])
    elif command == "check":
        check(dirs[0], dirs[1] if len(dirs) > 1 else None)
    elif command == "source":
        source(dirs[0])
    else:
        sys.exit(__doc__)
