import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import lookup


class LookupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source = self.folder / "workspace"
        self.source.mkdir()
        self.state = self.folder / "counts"
        self.spec = self.folder / "projects.json"
        self.entry = self.source / "README.md"
        self.target = self.source / "final.md"
        self.source.joinpath("找文件.html").write_text("existing static catalogue")
        self.entry.write_text("[答案](final.md)\n[已有坏链](missing.md)", "utf8")
        self.target.write_text("first version")
        self.spec.write_text(json.dumps({"projects": [{"name": "练习", "root": str(self.source)}]}))
        for name, value in [("CONFIG", self.spec), ("CASES", [("答案", "练习", "final.md", "current")])]:
            p = mock.patch.object(lookup, name, value)
            p.start()
            self.addCleanup(p.stop)

    def digest(self):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.source.iterdir()}

    def test_unchanged_entries_and_tool_output(self):
        before = self.digest()
        with mock.patch.object(lookup, "_encoder", return_value=None):
            result = lookup.refresh(self.state)
        self.assertEqual((result["passed"],result["tested"]), (1,1))
        self.assertIsNone(result["a_tokens"])
        self.assertLess(result["b_bytes"],result["a_bytes"])
        self.assertEqual(result["new_missing"], 0)
        self.assertEqual(result["missing_items"], [dict(project="练习",path="missing.md",new=False)])
        answer = lookup.find(self.state,"答案")
        self.assertEqual(answer["status"], "hit")
        self.assertEqual(Path(answer["matches"][0]["absolute"]), self.target)
        self.assertEqual(before, self.digest())

    def test_renamed_replaced_then_restored(self):
        lookup.refresh(self.state)
        self.target.write_text("replacement contents")
        stale = lookup.find(self.state,"答案")
        self.assertEqual(stale["status"], "fallback")
        self.assertTrue(stale["matches"])
        self.target.rename(self.source/"saved.md")
        self.assertFalse(lookup.find(self.state,"答案")["matches"])
        failed = lookup.refresh(self.state)
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["using_previous"])
        self.assertEqual((failed["regressions"],failed["new_missing"]), (1,1))
        with lookup._db(self.state) as db:
            self.assertTrue(lookup._read(db,"index")["probes"][0]["passed"])
        self.target.write_text("new")
        self.assertTrue(lookup.refresh(self.state)["ok"])
        with lookup._db(self.state) as db:
            self.assertTrue(lookup._read(db,"previous")["probes"][0]["passed"])
        check = lookup.status(self.state)
        self.assertEqual((check["checks"],check["failed_checks"]), (3,1))
        self.assertEqual(check["automatic"],dict(hit=0,fallback=1,miss=1))

    def test_new_entry_invalidates(self):
        lookup.refresh(self.state)
        self.entry.write_text("[答案](final.md)\n[再试](gone.txt)", "utf8")
        self.assertEqual(lookup.find(self.state,"答案")["status"],"fallback")
        changed = lookup.refresh(self.state)
        self.assertEqual((changed["new_missing"],changed["recovered_entries"]),(1,0))
        self.assertTrue(changed["missing_items"][0]["new"])
        self.source.joinpath("gone.txt").write_text("found")
        self.assertEqual(lookup.refresh(self.state)["recovered_entries"],1)

    def test_unrelated_file_untouched(self):
        self.state.mkdir()
        existing = self.state/"lookup-private.sqlite3"
        existing.write_bytes(b"customized")
        with self.assertRaises(sqlite3.DatabaseError):
            lookup.status(self.state)
        self.assertEqual(existing.read_bytes(),b"customized")
        with self.assertRaises(ValueError):
            lookup.refresh(self.source/"unexpected")
        self.assertFalse(self.source.joinpath("unexpected").exists())

    def test_raw_output_lengths_match_original_cli(self):
        report = lookup.refresh(self.state)
        argv = ["find_files.py","--config",str(self.spec),"--query","答案"]
        output = io.StringIO(newline=os.linesep)
        with mock.patch("sys.argv",argv), mock.patch("sys.stdout",output):
            lookup.ff.main()
        short = lookup._json(lookup.find(self.state,"答案")) + os.linesep
        self.assertEqual(report["a_bytes"],len(output.getvalue().encode()))
        self.assertEqual(report["b_bytes"],len(short.encode()))

    def test_metrics(self):
        self.assertEqual(lookup.find(self.state,"secret query abc")["matches"],[])
        result = lookup.feedback(self.state,"fallback")
        self.assertIsNone(result["feedback"]["a_tokens"])
        with self.assertRaises(ValueError):
            lookup.feedback(self.state,"found",1,None)
        result = lookup.feedback(self.state,"found",42,49)
        self.assertEqual(result["feedback"],dict(fallback=1,found=1,missing=0,pairs=1,a_tokens=42,b_tokens=49))
        self.assertNotIn(b"secret query abc", (self.state/"lookup-private.sqlite3").read_bytes())

    def test_lookup_cost_cannot_be_counted_as_a_human_turn(self):
        with mock.patch.object(lookup,"_encoder",return_value=lambda t: t.encode()):
            result = lookup.refresh(self.state)
            self.assertEqual(lookup.find(self.state,"答案")["status"],"hit")
            stats = lookup.feedback(self.state,"fallback",42,99)
            self.assertEqual(stats["query_text_size"],dict(pairs=1,a_tokens=result["a_bytes"],b_tokens=result["b_bytes"]))
            self.assertEqual(stats["feedback"]["pairs"],1)
            self.assertEqual(stats["feedback"]["b_tokens"],99)
            lookup.find(self.state,"this phrase has no result")
            self.assertEqual(lookup.status(self.state)["query_text_size"]["pairs"],2)
            self.assertNotIn(b"this phrase has no result",(self.state/"lookup-private.sqlite3").read_bytes())

    def test_count_failure_does_not_hide_files(self):
        with mock.patch.object(lookup,"_encoder",side_effect=ImportError):
            self.assertEqual(lookup.find(self.state,"答案")["matches"][0]["absolute"],str(self.target))
            self.assertEqual(lookup.status(self.state)["query_text_size"]["pairs"],0)


if __name__ == "__main__":
    unittest.main()
