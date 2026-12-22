#!/usr/bin/env python3
"""Prepare a private Odoo Apps ZIP batch for the Satori Odoo playbook.

The input is a list of canonical Odoo 19/20 Apps URLs. Existing ZIPs are
validated with PySpector's archive validator. For missing ZIPs, only download
links explicitly exposed by the store are tried. Browser/account challenges
are recorded for later authorized download; this script never answers them.

Run on the Mac with ``--pyspector-src /path/to/PySpector/src``. Copy the ZIPs
and catalog to PGX, then rerun with ``--no-download`` there: the ready manifest
contains absolute paths and must be generated on the machine running the
playbook. Set ``PYSPECTOR_ODOO_APPS_FILE`` to the stable ``ready-urls.txt`` and
``PYSPECTOR_ODOO_ARCHIVE_DIR`` to the ZIP directory for ``software/odoo.yml``.
After the playbook finishes, ``--ack-ready --state-dir RUN`` marks only completed
URL/SHA pairs; the next prepare pass selects the next batch. Browser-gated
requests are not repeated unless ``--retry-blocked`` is given.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True, help="private file of Odoo 19/20 Apps URLs")
    parser.add_argument("--archive-dir", type=Path, required=True,
                        help="ZIPs at DIR/<series>/<technical_name>.zip")
    parser.add_argument("--ready-file", type=Path, help="stable output path; default DIR/ready-urls.txt")
    parser.add_argument("--ledger", type=Path, help="SQLite checkpoint; default DIR/catalog.sqlite")
    parser.add_argument("--pyspector-src", type=Path,
                        help="PySpector src directory, if the package is not installed")
    parser.add_argument("--max-download-attempts", type=int, default=20,
                        help="maximum missing ZIPs to query this pass (default: 20)")
    parser.add_argument("--batch-size", type=int, default=100,
                        help="at most this many ZIPs in the ready list (default: 100, maximum: 100)")
    parser.add_argument("--max-consecutive-blocked", type=int, default=3,
                        help="stop store requests after this many browser/access blocks (default: 3)")
    parser.add_argument("--pause-seconds", type=float, default=2.0,
                        help="delay after each store request (default: 2)")
    parser.add_argument("--retry-after-seconds", type=float, default=3600.0,
                        help="minimum wait after a transient error (default: 3600)")
    parser.add_argument("--retry-blocked", action="store_true",
                        help="retry listings previously needing browser or account access")
    parser.add_argument("--existing-only", "--no-download", action="store_true",
                        help="validate staged ZIPs without contacting Odoo Apps")
    parser.add_argument("--ack-ready", action="store_true",
                        help="mark complete results from the current ready list; do not build the next list")
    parser.add_argument("--state-dir", type=Path,
                        help="PySpector batch state directory required by --ack-ready")
    args = parser.parse_args()
    if args.max_download_attempts < 0 or args.max_consecutive_blocked < 1:
        parser.error("attempt and block limits must be nonnegative and positive respectively")
    if args.pause_seconds < 0 or args.retry_after_seconds < 0:
        parser.error("delays must be nonnegative")
    if not 1 <= args.batch_size <= 100:
        parser.error("--batch-size must be 1..100")
    if args.ack_ready and args.state_dir is None:
        parser.error("--ack-ready requires --state-dir")
    return args


def _apps(source: Path | None) -> Any:
    if source is not None:
        if not source.is_dir():
            raise SystemExit("--pyspector-src must be a directory")
        sys.path.insert(0, str(source.resolve()))
    try:
        from pyspector.online import odoo_apps
    except ImportError as exc:
        raise SystemExit("PySpector is unavailable; set --pyspector-src to its src directory") from exc
    return odoo_apps


def _digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _sidecars(ready_file: Path) -> tuple[Path, Path]:
    """Keep custom batch manifests separate from the default catalog queue."""
    if ready_file.name == "ready-urls.txt":
        return ready_file.with_name("ready-manifest.json"), ready_file.with_name("pending.jsonl")
    return (ready_file.with_name(ready_file.name + ".manifest.json"),
            ready_file.with_name(ready_file.name + ".pending.jsonl"))


def _atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _database(path: Path) -> sqlite3.Connection:
    if path.is_symlink():
        raise ValueError("catalog ledger may not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS entries (
        url TEXT PRIMARY KEY, status TEXT NOT NULL, reason TEXT NOT NULL,
        sha256 TEXT, source TEXT NOT NULL, attempts INTEGER NOT NULL,
        updated_at REAL NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS completed (
        url TEXT PRIMARY KEY, sha256 TEXT NOT NULL, completed_at REAL NOT NULL
    )""")
    db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.commit()
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return db


def _previous(db: sqlite3.Connection, url: str) -> dict[str, Any] | None:
    row = db.execute("SELECT status, reason, sha256, source, attempts, updated_at "
                     "FROM entries WHERE url = ?", (url,)).fetchone()
    if row is None:
        return None
    return dict(zip(("status", "reason", "sha256", "source", "attempts", "updated_at"), row))


def _record(db: sqlite3.Connection, url: str, status: str, reason: str, digest: str | None,
            source: str, attempts: int) -> None:
    db.execute("""INSERT INTO entries(url, status, reason, sha256, source, attempts, updated_at)
                  VALUES (?, ?, ?, ?, ?, ?, ?)
                  ON CONFLICT(url) DO UPDATE SET status=excluded.status, reason=excluded.reason,
                  sha256=excluded.sha256, source=excluded.source, attempts=excluded.attempts,
                  updated_at=excluded.updated_at""",
               (url, status, reason[:500], digest, source, attempts, time.time()))
    db.commit()


def _archive_path(root: Path, listing: Any) -> Path | None:
    choices = (root / listing.series / (listing.technical_name + ".zip"),
               root / (listing.technical_name + "-" + listing.series + ".zip"))
    return next((path for path in choices if path.exists() or path.is_symlink()), None)


def _validate_existing(apps: Any, path: Path, url: str, old: dict[str, Any] | None) -> str:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > apps.MAX_ARCHIVE_BYTES:
        raise apps.AppsSourceError("staged ZIP is a symlink, missing, or too large")
    digest = _digest(path)
    if old is None or old["status"] != "ready" or old["sha256"] != digest:
        with tempfile.TemporaryDirectory(prefix="pyspector-odoo-catalog-") as temporary:
            checked = apps.materialize_archive(path, url, Path(temporary) / "scan")
            if checked != digest:
                raise apps.AppsSourceError("staged ZIP changed during validation")
    return digest


def _stage_download(artifact: Any, root: Path) -> Path:
    target = root / artifact.listing.series / (artifact.listing.technical_name + ".zip")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".download-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as output, artifact.archive.open("rb") as source:
            os.fchmod(output.fileno(), 0o600)
            shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
        if _digest(Path(temporary)) != artifact.sha256:
            raise ValueError("store archive changed while staging")
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def _blocked_status(reason: str, blocked: bool) -> str:
    if "HTTP 429" in reason:
        return "rate_limited"
    if "HTTP 401" in reason or "HTTP 402" in reason or "HTTP 403" in reason:
        return "access_blocked"
    if blocked:
        return "browser_required"
    return "error"


def prepare(args: argparse.Namespace, apps: Any) -> dict[str, Any]:
    catalog = args.catalog.expanduser().resolve()
    raw_root = args.archive_dir.expanduser()
    if raw_root.is_symlink():
        raise ValueError("archive directory may not be a symlink")
    root = raw_root.resolve()
    if not catalog.is_file():
        raise ValueError("catalog file is missing")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    ready_file = args.ready_file.expanduser().absolute() if args.ready_file else root / "ready-urls.txt"
    manifest_path, pending_path = _sidecars(ready_file)
    ledger = args.ledger.expanduser().absolute() if args.ledger else root / "catalog.sqlite"
    listings, errors = apps.import_urls(catalog)
    if errors:
        number, reason = errors[0]
        raise ValueError("catalog line %d is invalid: %s (%d invalid total)" % (number, reason, len(errors)))
    if not listings:
        raise ValueError("catalog has no valid URLs")

    # A stable path lets the playbook resume the same queue as new ZIPs arrive.
    available: dict[str, dict[str, str]] = {}
    pending: list[dict[str, str]] = []
    counts = {"catalog": len(listings), "existing": 0, "downloaded": 0,
              "attempted": 0, "browser_required": 0, "access_blocked": 0,
              "rate_limited": 0, "invalid_archive": 0, "transient_error": 0,
              "not_staged": 0, "completed": 0, "deferred_ready": 0, "selected": 0}
    consecutive_blocks = 0
    network_open = not args.existing_only
    with _database(ledger) as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'store_retry_at'").fetchone()
        if row is not None:
            try:
                network_open = network_open and time.time() >= float(row[0])
            except ValueError:
                network_open = False
        for listing in sorted(listings, key=lambda item: item.url):
            old = _previous(db, listing.url)
            attempts = int(old["attempts"]) if old else 0
            staged = _archive_path(root, listing)
            if staged is not None:
                try:
                    digest = _validate_existing(apps, staged, listing.url, old)
                except (OSError, ValueError, RuntimeError) as exc:
                    reason = str(exc)[:500]
                    _record(db, listing.url, "invalid_archive", reason, None, "supplied-archive", attempts)
                    pending.append({"url": listing.url, "status": "invalid_archive", "reason": reason})
                    counts["invalid_archive"] += 1
                    continue
                source = old["source"] if old and old["sha256"] == digest and old["status"] == "ready" \
                    else "supplied-archive"
                _record(db, listing.url, "ready", "", digest, source, attempts)
                available[listing.url] = {"sha256": digest, "source": source}
                counts["existing"] += 1
                continue

            skip = ""
            if old and old["status"] in ("browser_required", "access_blocked") and not args.retry_blocked:
                skip = old["status"]
            elif old and old["status"] in ("rate_limited", "error") \
                    and time.time() - float(old["updated_at"]) < args.retry_after_seconds:
                skip = old["status"]
            elif not network_open or counts["attempted"] >= args.max_download_attempts:
                skip = "not_staged"
            if skip:
                reason = str(old["reason"]) if old and skip == old["status"] else "ZIP not staged"
                pending.append({"url": listing.url, "status": skip, "reason": reason})
                counts[skip if skip in counts else "transient_error"] += 1
                continue

            counts["attempted"] += 1
            try:
                artifact = apps.acquire(listing, root / ".direct-cache")
                _stage_download(artifact, root)
                _record(db, listing.url, "ready", "", artifact.sha256, "store-direct", attempts + 1)
                available[listing.url] = {"sha256": artifact.sha256, "source": "store-direct"}
                counts["downloaded"] += 1
                consecutive_blocks = 0
            except (apps.AppsSourceError, OSError, ValueError, RuntimeError) as exc:
                reason = str(exc)[:500]
                status = _blocked_status(reason, bool(getattr(exc, "blocked", False)))
                _record(db, listing.url, status, reason, None, "store-direct", attempts + 1)
                pending.append({"url": listing.url, "status": status, "reason": reason})
                key = status if status in counts else "transient_error"
                counts[key] += 1
                consecutive_blocks = consecutive_blocks + 1 if status in ("browser_required", "access_blocked") else 0
                if status == "rate_limited" or consecutive_blocks >= args.max_consecutive_blocked:
                    network_open = False
                if status == "rate_limited":
                    db.execute("""INSERT INTO settings(key, value) VALUES ('store_retry_at', ?)
                                  ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                               (str(time.time() + args.retry_after_seconds),))
                    db.commit()
            if args.pause_seconds:
                time.sleep(args.pause_seconds)

        completed = {url: digest for url, digest in db.execute("SELECT url, sha256 FROM completed")}
    db.close()

    eligible = {url: details for url, details in available.items()
                if completed.get(url) != details["sha256"]}
    counts["completed"] = len(available) - len(eligible)
    ready = dict(sorted(eligible.items())[:args.batch_size])
    counts["selected"] = len(ready)
    counts["deferred_ready"] = len(eligible) - len(ready)

    ready_lines = "".join(url + "\n" for url in sorted(ready))
    _atomic_bytes(ready_file, ready_lines.encode("utf-8"))
    _atomic_bytes(pending_path,
                  "".join(json.dumps(row, sort_keys=True) + "\n" for row in pending).encode("utf-8"))
    manifest = {"schema_version": 1, "catalog_sha256": _digest(catalog),
                "ready_file": str(ready_file), "ready_sha256": hashlib.sha256(ready_lines.encode()).hexdigest(),
                "archive_dir": str(root), "archives": ready, "counts": counts}
    _atomic_bytes(manifest_path,
                  (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return {"ready_file": str(ready_file), "manifest": str(manifest_path),
            "pending": str(pending_path), "counts": counts}


def acknowledge(args: argparse.Namespace, apps: Any) -> dict[str, Any]:
    """Acknowledge only successful target results for the exact selected ZIPs."""
    catalog = args.catalog.expanduser().resolve()
    root = args.archive_dir.expanduser().resolve()
    ready_file = args.ready_file.expanduser().absolute() if args.ready_file else root / "ready-urls.txt"
    manifest_path, _ = _sidecars(ready_file)
    state_dir = args.state_dir.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    if state.get("status") not in ("finished", "stopped"):
        raise ValueError("online state is not finished or stopped")
    if manifest.get("schema_version") != 1 or manifest.get("archive_dir") != str(root) \
            or manifest.get("ready_file") != str(ready_file) \
            or manifest.get("catalog_sha256") != _digest(catalog):
        raise ValueError("ready manifest does not match this catalog or archive directory")
    ready_bytes = ready_file.read_bytes()
    if hashlib.sha256(ready_bytes).hexdigest() != manifest.get("ready_sha256"):
        raise ValueError("ready URL list changed after the playbook ran")
    urls = ready_bytes.decode("utf-8").splitlines()
    archives = manifest.get("archives")
    if not isinstance(archives, dict) or urls != sorted(archives):
        raise ValueError("ready list and manifest URLs differ")
    expected: dict[str, str] = {}
    for url in urls:
        listing = apps.parse_listing_url(url)
        row = archives[url]
        digest = row.get("sha256") if isinstance(row, dict) else None
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("ready manifest has an invalid archive SHA-256")
        staged = _archive_path(root, listing)
        if staged is None or staged.is_symlink() or _digest(staged) != digest:
            raise ValueError("ready archive is missing or changed: " + url)
        expected[url] = digest

    completed: set[str] = set()
    for result_path in sorted((state_dir / "runs").glob("*/result.json")):
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(result, dict) or result.get("source_kind") != "odoo_apps":
            continue
        url = result.get("source_url")
        if url in expected and result.get("revision") == "sha256:" + expected[url] \
                and result.get("outcome") in ("done", "skipped") and result.get("retryable") is False:
            completed.add(url)
    ledger = args.ledger.expanduser().absolute() if args.ledger else root / "catalog.sqlite"
    with _database(ledger) as db:
        db.executemany("""INSERT INTO completed(url, sha256, completed_at) VALUES (?, ?, ?)
                       ON CONFLICT(url) DO UPDATE SET sha256=excluded.sha256,
                       completed_at=excluded.completed_at""",
                       [(url, expected[url], time.time()) for url in sorted(completed)])
        db.commit()
    db.close()
    return {"selected": len(urls), "acknowledged": len(completed),
            "remaining": len(urls) - len(completed), "state_dir": str(state_dir)}


def main() -> int:
    args = _arguments()
    try:
        apps = _apps(args.pyspector_src)
        root = args.archive_dir.expanduser()
        if root.is_symlink():
            raise ValueError("archive directory may not be a symlink")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = root / ".catalog.lock"
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            outcome = acknowledge(args, apps) if args.ack_ready else prepare(args, apps)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print("Odoo catalog preparation failed: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(outcome, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
