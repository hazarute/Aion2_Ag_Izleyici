import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import paths


def _env_without(*names):
    return {k: v for k, v in os.environ.items() if k not in names}


class PathsTest(unittest.TestCase):
    def test_data_dir_uses_xdg_data_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp}):
                self.assertEqual(paths.data_dir(), Path(tmp) / "aion2-ag-izleyici")
                self.assertTrue(paths.data_dir().is_dir())

    def test_data_dir_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _env_without("XDG_DATA_HOME")
            env["HOME"] = tmp
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(
                    paths.data_dir(), Path(tmp) / ".local/share/aion2-ag-izleyici"
                )

    def test_state_dir_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _env_without("XDG_STATE_HOME")
            env["HOME"] = tmp
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(
                    paths.state_dir(), Path(tmp) / ".local/state/aion2-ag-izleyici"
                )
                self.assertTrue(paths.state_dir().is_dir())

    def test_config_dir_uses_xdg_config_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
                self.assertEqual(paths.config_dir(), Path(tmp) / "aion2-ag-izleyici")
                self.assertTrue(paths.config_dir().is_dir())

    def test_config_dir_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _env_without("XDG_CONFIG_HOME")
            env["HOME"] = tmp
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(
                    paths.config_dir(), Path(tmp) / ".config/aion2-ag-izleyici"
                )

    def test_db_path_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AG_IZLEYICI_DB": str(Path(tmp) / "x.db")}):
                self.assertEqual(paths.db_path(), Path(tmp) / "x.db")

    def test_db_path_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _env_without("AG_IZLEYICI_DB")
            env["XDG_DATA_HOME"] = tmp
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(paths.db_path().name, "izleyici.db")
                self.assertEqual(paths.db_path().parent, Path(tmp) / "aion2-ag-izleyici")

    def test_pcap_dirs_live_under_state_dir_and_ring_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                base = Path(tmp) / "aion2-ag-izleyici" / "pcap"
                self.assertEqual(paths.pcap_ring_dir(), base / "ring")
                self.assertFalse(paths.pcap_ring_dir().exists())     # kurulum betiği açar
                self.assertEqual(paths.pcap_saved_dir(), base / "saved")
                self.assertTrue(paths.pcap_saved_dir().is_dir())
                self.assertFalse(paths.pcap_ring_dir().exists())


if __name__ == "__main__":
    unittest.main()
