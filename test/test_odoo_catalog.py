"""Regression tests for the private Odoo Apps batch handoff."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


SCRIPT = Path(__file__).resolve().parents[1] / "software" / "odoo_catalog.py"
spec = importlib.util.spec_from_file_location("odoo_catalog", SCRIPT)
assert spec and spec.loader
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)


class SourceError(ValueError):
    blocked = True


class FakeApps:
    MAX_ARCHIVE_BYTES = 1024 * 1024
    AppsSourceError = SourceError

    def __init__(self, count: int, *, rate_limited: bool = False) -> None:
        self.listings = [SimpleNamespace(
            url=f"https://apps.odoo.com/apps/modules/19.0/sample_{n:03d}",
            series="19.0", technical_name=f"sample_{n:03d}") for n in range(count)]
        self.calls: list[str] = []
        self.rate_limited = rate_limited

    def import_urls(self, _path: Path):
        return self.listings, []

    def parse_listing_url(self, url: str):
        return next(item for item in self.listings if item.url == url)

    def materialize_archive(self, archive: Path, _url: str, _dest: Path):
        if archive.read_bytes() == b"bad":
            raise SourceError("invalid archive")
        return hashlib.sha256(archive.read_bytes()).hexdigest()

    def acquire(self, listing, _cache):
        self.calls.append(listing.url)
        if self.rate_limited:
            raise SourceError("store download requires access or is rate limited (HTTP 429)")
        raise SourceError("store download needs its browser/account flow")


def options(root: Path, **overrides):
    values = dict(catalog=root / "catalog.txt", archive_dir=root / "archives",
                  ready_file=None, ledger=None, existing_only=True,
                  max_download_attempts=20, max_consecutive_blocked=3,
                  pause_seconds=0, retry_after_seconds=3600,
                  retry_blocked=False, batch_size=100, state_dir=None)
    values.update(overrides)
    values["catalog"].write_text("private catalog fixture\n", encoding="utf-8")
    return SimpleNamespace(**values)


class CatalogBatchTest(unittest.TestCase):
    def test_staged_archives_are_capped_and_completed_sha_advances_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = options(root)
            apps = FakeApps(101)
            for listing in apps.listings:
                archive = args.archive_dir / "19.0" / (listing.technical_name + ".zip")
                archive.parent.mkdir(parents=True, exist_ok=True)
                archive.write_bytes(listing.technical_name.encode())
            first = catalog.prepare(args, apps)
            self.assertEqual(first["counts"]["selected"], 100)
            self.assertEqual(first["counts"]["deferred_ready"], 1)
            manifest = json.loads(Path(first["manifest"]).read_text())
            self.assertEqual(len(manifest["archives"]), 100)
            state = root / "state"
            for n, (url, item) in enumerate(manifest["archives"].items()):
                result = state / "runs" / str(n) / "result.json"
                result.parent.mkdir(parents=True, exist_ok=True)
                result.write_text(json.dumps({
                    "source_kind": "odoo_apps", "source_url": url,
                    "revision": "sha256:" + item["sha256"],
                    "outcome": "failed" if n == 99 else "done",
                    "retryable": n == 99,
                }))
            (state / "state.json").write_text('{"status":"finished"}')
            acknowledged = catalog.acknowledge(options(root, state_dir=state), apps)
            self.assertEqual(acknowledged["acknowledged"], 99)
            second = catalog.prepare(options(root), apps)
            self.assertEqual(second["counts"]["selected"], 2)
            self.assertEqual(second["counts"]["completed"], 99)
            self.assertEqual(len(Path(second["ready_file"]).read_text().splitlines()), 2)

    def test_browser_block_is_recorded_and_same_urls_are_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            apps = FakeApps(10)
            args = options(root, existing_only=False)
            first = catalog.prepare(args, apps)
            second = catalog.prepare(args, apps)
            self.assertEqual(first["counts"]["attempted"], 3)
            self.assertEqual(second["counts"]["attempted"], 3)
            self.assertEqual(len(set(apps.calls)), 6)
            pending = Path(second["pending"]).read_text().splitlines()
            self.assertEqual(len(pending), 10)
            self.assertEqual(sum(json.loads(line)["status"] == "browser_required" for line in pending), 6)

    def test_rate_limit_pauses_next_pass(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            apps = FakeApps(5, rate_limited=True)
            args = options(root, existing_only=False)
            first = catalog.prepare(args, apps)
            second = catalog.prepare(args, apps)
            self.assertEqual(first["counts"]["attempted"], 1)
            self.assertEqual(second["counts"]["attempted"], 0)
            self.assertEqual(len(apps.calls), 1)

    def test_invalid_staged_archive_cannot_enter_ready_list(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = options(root)
            apps = FakeApps(1)
            archive = args.archive_dir / "19.0" / "sample_000.zip"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b"bad")
            result = catalog.prepare(args, apps)
            self.assertEqual(result["counts"]["invalid_archive"], 1)
            self.assertEqual(Path(result["ready_file"]).read_text(), "")

    def test_custom_ready_list_keeps_its_own_manifest_and_pending_ledger(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            apps = FakeApps(1)
            default = catalog.prepare(options(root), apps)
            original_manifest = Path(default["manifest"]).read_bytes()
            original_pending = Path(default["pending"]).read_bytes()

            custom_path = root / "archives" / "pilot-ready-urls.txt"
            custom = catalog.prepare(options(root, ready_file=custom_path), apps)

            self.assertNotEqual(custom["manifest"], default["manifest"])
            self.assertNotEqual(custom["pending"], default["pending"])
            self.assertEqual(Path(default["manifest"]).read_bytes(), original_manifest)
            self.assertEqual(Path(default["pending"]).read_bytes(), original_pending)
            self.assertEqual(Path(custom["ready_file"]).read_text(), "")


if __name__ == "__main__":
    unittest.main()
