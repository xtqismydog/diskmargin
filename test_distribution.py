"""Integration checks for the standalone distribution."""
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
import after_work
import demo
import contextlib
import io


class DistributionTest(unittest.TestCase):
    def test_portable_demo(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            demo.demo()
        self.assertIn("poster.md", output.getvalue())

    def test_offline_catalogue(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "poster.md").write_text("hello", encoding="utf8")
            self.assertIn(b"poster.md", after_work._snapshot(root))
