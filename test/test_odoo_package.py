"""Checks for staging downloaded Odoo Apps modules as validated ZIPs."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
PYSPECTOR_SRC = ROOT.parents[1] / "PySpector" / "src"
SCRIPT = ROOT / "software" / "odoo_package.py"
spec = importlib.util.spec_from_file_location("odoo_package", SCRIPT)
assert spec and spec.loader
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)
LISTING = SimpleNamespace(url="https://apps.odoo.com/apps/modules/19.0/example_module",
                          series="19.0", technical_name="example_module")


class FakeApps:
    MAX_UNPACKED_BYTES = 1024 * 1024
    MAX_MEMBERS = 100

    @staticmethod
    def materialize_archive(path: Path, _url: str, _dest: Path) -> str:
        with zipfile.ZipFile(path) as archive:
            manifest = ast.literal_eval(archive.read("example_module/__manifest__.py").decode())
        version = manifest.get("version")
        if isinstance(version, str) and version.startswith(("19.0", "20.0")) \
                and not version.startswith("19.0"):
            raise ValueError("manifest series conflicts with Apps listing")
        return hashlib.sha256(path.read_bytes()).hexdigest()


apps = FakeApps()


def addon(folder: Path, version: str = "19.0.1.0.0") -> None:
    folder.mkdir()
    (folder / "__manifest__.py").write_text(repr({"name": "Example", "version": version}))
    (folder / "__init__.py").write_text("\n")
    (folder / "models.py").write_text("VALUE = 1\n")


class PackageTest(unittest.TestCase):
    def test_expanded_folder_is_deterministic_and_has_no_finder_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "example_module"
            addon(folder)
            (folder / ".DS_Store").write_bytes(b"finder")
            (folder / "._models.py").write_bytes(b"resource fork")
            archives = root / "archives"
            status, digest = package.stage(LISTING, root, archives, apps)
            self.assertEqual(status, "staged")
            target = archives / "19.0" / "example_module.zip"
            with zipfile.ZipFile(target) as archive:
                self.assertEqual(sorted(archive.namelist()), [
                    "example_module/__init__.py", "example_module/__manifest__.py",
                    "example_module/models.py"])
            self.assertEqual(package.stage(LISTING, root, archives, apps), ("existing", digest))
            target.unlink()
            self.assertEqual(package.stage(LISTING, root, archives, apps), ("staged", digest))

    def test_wrong_series_and_symlink_are_rejected_without_staging(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "example_module"
            addon(folder, "20.0.1.0.0")
            archives = root / "archives"
            with self.assertRaisesRegex(ValueError, "series"):
                package.stage(LISTING, root, archives, apps)
            self.assertFalse((archives / "19.0" / "example_module.zip").exists())
            (folder / "__manifest__.py").write_text(repr({"version": "19.0.1"}))
            (folder / "link.py").symlink_to(folder / "models.py")
            with self.assertRaisesRegex(ValueError, "symlink"):
                package.stage(LISTING, root, archives, apps)
            self.assertFalse((archives / "19.0" / "example_module.zip").exists())

    def test_store_zip_bytes_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "example_module"
            addon(folder)
            original = root / "example_module.zip"
            with zipfile.ZipFile(original, "w") as archive:
                for file in folder.iterdir():
                    archive.write(file, "example_module/" + file.name)
            source_bytes = original.read_bytes()
            status, _ = package.stage(LISTING, root, root / "archives", apps)
            self.assertEqual(status, "staged")
            self.assertEqual((root / "archives" / "19.0" / "example_module.zip").read_bytes(),
                             source_bytes)

    def test_expanded_folder_name_must_match_listing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "another_module"
            addon(folder)
            with self.assertRaisesRegex(ValueError, "folder name"):
                package.stage(LISTING, root, root / "archives", apps, explicit=folder)
            self.assertFalse((root / "archives" / "19.0" / "example_module.zip").exists())

    def test_nonseries_manifest_version_is_accepted_by_real_pyspector(self):
        try:
            real_apps = package.apps_module(PYSPECTOR_SRC if PYSPECTOR_SRC.is_dir() else None)
        except ValueError:
            self.skipTest("PySpector is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            addon(root / "example_module", version="1.0")
            status, _ = package.stage(LISTING, root, root / "archives", real_apps)
            self.assertEqual(status, "staged")


if __name__ == "__main__":
    unittest.main()
