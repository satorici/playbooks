#!/usr/bin/env python3
"""Stage Odoo Apps downloads for odoo_catalog.py.

Safari may leave a store download as a ZIP or expand it into an addon directory.
This tool keeps original ZIP bytes when available and packages expanded directories
deterministically. It validates every staged ZIP with PySpector before publication.

Example::

    python3 software/odoo_package.py \
      --catalog /private/apps-urls.txt \
      --download-dir ~/Downloads \
      --archive-dir /private/odoo-archives \
      --pyspector-src /Users/me/repos/PySpector/src

Only exact ``<technical_name>.zip`` or ``<technical_name>/`` downloads are
selected automatically. Use ``--url URL --source PATH`` for a ZIP elsewhere.
An expanded folder must retain the technical name as its directory name.
"""
from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True,
                        help="private file of canonical Odoo Apps URLs")
    parser.add_argument("--download-dir", type=Path, default=Path.home() / "Downloads",
                        help="directory holding Safari downloads")
    parser.add_argument("--archive-dir", type=Path, required=True,
                        help="output ZIPs at DIR/<series>/<technical_name>.zip")
    parser.add_argument("--pyspector-src", type=Path, help="PySpector src directory")
    parser.add_argument("--url", help="stage only this catalog URL")
    parser.add_argument("--source", type=Path, help="explicit ZIP or expanded addon directory; requires --url")
    args = parser.parse_args()
    if args.source is not None and args.url is None:
        parser.error("--source requires --url")
    return args


def apps_module(source: Path | None):
    if source is not None:
        if not source.is_dir():
            raise ValueError("--pyspector-src must be a directory")
        sys.path.insert(0, str(source.resolve()))
    try:
        from pyspector.online import odoo_apps
    except ImportError as exc:
        raise ValueError("PySpector is unavailable; set --pyspector-src") from exc
    return odoo_apps


def _files(root: Path, apps) -> list[tuple[Path, str]]:
    """List real files without following symlinks or including Finder metadata."""
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError("expanded download must be a real directory")
    result: list[tuple[Path, str]] = []
    total = 0

    def visit(directory: Path, prefix: str) -> None:
        nonlocal total
        for child in sorted(directory.iterdir(), key=lambda item: item.name):
            mode = child.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise ValueError("expanded download contains a symlink: %s" % child)
            if child.name in (".DS_Store", "__MACOSX") or child.name.startswith("._"):
                continue
            name = prefix + child.name
            if stat.S_ISDIR(mode):
                visit(child, name + "/")
            elif stat.S_ISREG(mode):
                total += child.stat().st_size
                if total > apps.MAX_UNPACKED_BYTES:
                    raise ValueError("expanded download exceeds PySpector's size limit")
                result.append((child, name))
                if len(result) > apps.MAX_MEMBERS:
                    raise ValueError("expanded download exceeds PySpector's member limit")
            else:
                raise ValueError("expanded download contains a special file: %s" % child)

    visit(root, root.name + "/")
    return result


def _package_folder(folder: Path, target: Path, listing, apps) -> None:
    if folder.name != listing.technical_name:
        raise ValueError("expanded download folder name does not match Apps listing")
    if not (folder / "__manifest__.py").is_file() or not (folder / "__init__.py").is_file():
        raise ValueError("expanded download has no addon manifest or __init__.py")
    files = _files(folder, apps)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source, name in files:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with source.open("rb") as input_file, archive.open(info, "w", force_zip64=True) as output:
                shutil.copyfileobj(input_file, output, length=1024 * 1024)


def _verify(path: Path, listing, apps) -> str:
    with tempfile.TemporaryDirectory(prefix="pyspector-odoo-package-") as temporary:
        scan = Path(temporary) / "scan"
        return apps.materialize_archive(path, listing.url, scan)


def _source(listing, downloads: Path, explicit: Path | None) -> Path | None:
    if explicit is not None:
        if not explicit.exists() or explicit.is_symlink():
            raise ValueError("explicit source is missing or a symlink")
        return explicit
    original = downloads / (listing.technical_name + ".zip")
    expanded = downloads / listing.technical_name
    if original.exists() or original.is_symlink():
        return original
    if expanded.exists() or expanded.is_symlink():
        return expanded
    return None


def stage(listing, downloads: Path, archives: Path, apps, explicit: Path | None = None) -> tuple[str, str]:
    target = archives / listing.series / (listing.technical_name + ".zip")
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_file():
            raise ValueError("staged archive path is not a regular file")
        return "existing", _verify(target, listing, apps)
    source = _source(listing, downloads, explicit)
    if source is None:
        return "missing", ""
    if source.is_symlink() or not (source.is_file() or source.is_dir()):
        raise ValueError("download source is not a regular ZIP or directory")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".odoo-package-", suffix=".zip", dir=target.parent)
    os.close(fd)
    staged = Path(temporary)
    try:
        if source.is_dir():
            _package_folder(source, staged, listing, apps)
        else:
            if source.suffix.lower() != ".zip":
                raise ValueError("download file must be a ZIP")
            shutil.copyfile(source, staged)
        digest = _verify(staged, listing, apps)
        # Link rather than replace: another run's staged bytes must not be overwritten.
        os.link(staged, target)
        return "staged", digest
    finally:
        staged.unlink(missing_ok=True)


def main() -> int:
    args = arguments()
    apps = apps_module(args.pyspector_src)
    listings, errors = apps.import_urls(args.catalog.expanduser())
    if errors:
        number, reason = errors[0]
        raise ValueError("catalog line %d: %s" % (number, reason))
    if args.url is not None:
        selected = apps.parse_listing_url(args.url)
        listings = [item for item in listings if item.url == selected.url]
        if not listings:
            raise ValueError("--url is absent from the catalog")
    failed = False
    for listing in listings:
        try:
            status, digest = stage(listing, args.download_dir.expanduser(),
                                   args.archive_dir.expanduser(), apps,
                                   args.source.expanduser() if args.source else None)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            print("ERROR %s: %s" % (listing.url, exc), file=sys.stderr)
            failed = True
            continue
        print("%s %s %s" % (status.upper(), listing.url, digest))
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
