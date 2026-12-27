"""No external binary or user profile required."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory()
os.environ.update(XOD_DATA_DIR=tmp.name, PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.services import underkeel_engine as uk, storage


class Bundle(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=tmp.name))
        self.path = self.root / "underkeel" / uk.BUNDLED_CPU
        self.path.parent.mkdir()
        self.path.write_bytes(b"example")
        pin = patch.object(uk, "BUNDLED_CPU_SHA256", hashlib.sha256(b"example").hexdigest())
        pin.start()
        self.addCleanup(pin.stop)

    def test_upgrade_and_previous_package(self):
        previous = self.path.with_name(uk.PREVIOUS_CPU)
        previous.write_bytes(b"older")
        with patch.object(uk, "PREVIOUS_CPU_SHA256", hashlib.sha256(b"older").hexdigest()):
            self.assertEqual(uk._bundled_cpu(self.root), str(self.path))
            self.path.write_bytes(b"older")
            self.assertIsNone(uk._bundled_cpu(self.root))
            self.path.unlink()
            self.assertEqual(uk._bundled_cpu(self.root), str(previous))
            self.assertEqual(uk.launch_options(str(previous))["env"]["UNDERKEEL_CPU"], "1")
            previous.write_bytes(b"changed")
            self.assertIsNone(uk._bundled_cpu(self.root))

    def test_integrity(self):
        self.assertEqual(uk._bundled_cpu(self.root), str(self.path))
        self.path.write_bytes(b"changed")
        self.assertIsNone(uk._bundled_cpu(self.root))
        self.path.rename(self.path.with_name("another.exe"))
        self.assertIsNone(uk._bundled_cpu(self.root))

    @unittest.skipUnless(os.name == "nt", "Windows distribution")
    def test_path_priority_and_profile_isolation(self):
        configured = self.root / "configured.exe"
        configured.touch()
        override = self.root / "override.exe"
        override.touch()
        module = self.root / "backend/app/services/underkeel_engine.py"
        with patch.object(uk, "__file__", str(module)), patch.dict(
                os.environ, XOD_PACKAGED="1", XOD_UNDERKEEL_PATH=str(override)), patch.object(
                storage, "get_setting", return_value=str(configured)) as get:
            self.assertEqual(uk.binary_path(), str(configured))
            get.return_value = ""
            self.assertEqual(uk.binary_path(), str(override))
            del os.environ["XOD_UNDERKEEL_PATH"]
            self.assertEqual(uk.binary_path(), str(self.path))
            self.assertEqual(uk.launch_options(str(self.path))["env"]["UNDERKEEL_CPU"], "1")
            del os.environ["XOD_PACKAGED"]
            with patch.object(uk, "_bundled_cpu", side_effect=AssertionError("packaged only")):
                self.assertNotEqual(uk.binary_path(), str(self.path))


if __name__ == "__main__":
    unittest.main()
