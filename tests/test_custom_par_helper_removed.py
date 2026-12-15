"""Regression guard: the CustomParHelper compatibility layer stays removed."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import td_tools

SRC_ROOT = Path(td_tools.__file__).resolve().parent.parent

_PROBE = r"""
import importlib.util, json, sys
import td_tools
loaded = sorted(name for name in sys.modules if name.startswith("td_tools"))
print(json.dumps({
    "loaded": loaded,
    "spec": importlib.util.find_spec("td_tools.custom_par_helper") is not None,
    "attr": hasattr(td_tools, "CustomParHelper"),
    "all": "CustomParHelper" in td_tools.__all__,
}))
"""


class CustomParHelperRemovedTests(unittest.TestCase):
    def test_fresh_package_import_does_not_load_or_expose_compat(self):
        env = dict(os.environ, PYTHONPATH=str(SRC_ROOT), PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run(
            [sys.executable, "-c", _PROBE],
            capture_output=True, text=True, env=env, check=True,
        )
        report = json.loads(result.stdout.strip().splitlines()[-1])

        self.assertIn("td_tools", report["loaded"])
        self.assertNotIn("td_tools.custom_par_helper", report["loaded"])
        self.assertFalse(report["spec"])
        self.assertFalse(report["attr"])
        self.assertFalse(report["all"])

    def test_old_module_file_no_longer_exists(self):
        self.assertFalse((SRC_ROOT / "td_tools" / "custom_par_helper.py").exists())

    def test_old_import_paths_fail(self):
        with self.assertRaises(ModuleNotFoundError):
            __import__("td_tools.custom_par_helper")
        with self.assertRaises(ImportError):
            exec("from td_tools import CustomParHelper", {})


if __name__ == "__main__":
    unittest.main()
