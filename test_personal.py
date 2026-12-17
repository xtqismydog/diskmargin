"""Exercise the private bridge with an isolated tree, fake clock and fake scheduler."""
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

with mock.patch.dict(sys.modules, {"dashboard": SimpleNamespace(html=lambda *args: "<html></html>"),
                                   "lookup": SimpleNamespace()}):
    import personal as app


class PersonalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / "local"
        self.state.mkdir()
        self.root = self.home / "测试项目"
        self.scope = self.root / "交付"
        self.scope.mkdir(parents=True)
        self.current = self.scope / "current.md"
        self.old = self.scope / "history.md"
        self.current.write_text("released")
        self.old.write_text("released")
        self.root.joinpath("README.md").write_text("[旧稿](交付/history.md)", "utf-8")
        self.conf = self.home / "project-list.json"
        self.project = dict(name="文档", root=str(self.root), scan=["交付"])
        self.configure([self.project])
        self.begin = datetime(2026, 12, 15, 23, 35, tzinfo=timezone.utc).timestamp()
        self.now = self.begin
        self.calls = []
        self.next = None
        self.stats = dict(ok=True, tested=2, passed=2, new_missing=0, regressions=0,missing_items=[],
                          a_tokens=61, b_tokens=43)
        self.records = dict(items=[dict(project="文档", path="交付/current.md", kind="current", dir=False),
                                   dict(project="文档", path="交付/history.md", kind="history", dir=False)])
        self.lookup = SimpleNamespace(refresh=mock.Mock(side_effect=self.fake_index),
                                      _db=lambda path:nullcontext(path),
                                      _read=lambda path,key:self.records,
                                      status=mock.Mock(side_effect=self.fake_index))
        self.fake_time = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now,
                                         sleep=self.fail)
        self.fake_timer = mock.Mock(side_effect=self.do_timer)
        self.patch("STATE", self.state)
        self.patch("INDEX", self.state/"lookup")
        self.patch("DATA", self.state/"state.json")
        self.patch("CONF", self.conf)
        self.patch("lookup", self.lookup)
        self.patch("time", self.fake_time)
        self.patch("timer", self.fake_timer)
        self.patch("subprocess", SimpleNamespace(run=mock.Mock(side_effect=AssertionError("No CLI"))))
        self.patch("dashboard", SimpleNamespace(html=lambda *args: "<html>test</html>"))
        self.before = self.contents()

    def configure(self, projects):
        self.conf.write_text(json.dumps({"projects":projects}),"utf-8")

    def patch(self, name, value):
        p = mock.patch.object(app, name, value)
        p.start()
        self.addCleanup(p.stop)

    def fake_index(self, path):
        self.assertEqual(path, self.state/"lookup")
        return self.stats.copy()

    def do_timer(self, action, due=None):
        self.calls.append((action,due))
        if action == "cancel":
            self.next = None
        elif action == "arm":
            self.next = due
        else:
            self.assertEqual(action,"status")
        return dict(ok=True, armed=bool(self.next),
                    next=app.stamp(self.next) if self.next else None)

    def run_cmd(self, op, value=None):
        return app.run(SimpleNamespace(op=op, value=str(value)))

    def advance(self, seconds):
        self.now += seconds
        return self.run_cmd("wake")

    def entry(self, key="文档"):
        return app.read_state()["projects"][key]

    def contents(self):
        return {p.relative_to(self.root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest(),
                 p.stat().st_mtime_ns, p.stat().st_size) for p in self.root.rglob("*") if p.is_file()}

    def assert_skip(self,path,reason):
        before=self.contents()
        next_due=self.next
        def state_files():
            return {p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.state.iterdir()}
        saved=state_files()
        calls=list(self.calls)
        index_calls=self.lookup.refresh.call_count,self.lookup.status.call_count
        self.assertEqual(self.run_cmd("touch",path)["skipped"],reason)
        self.assertEqual(self.calls,calls)
        self.assertEqual(index_calls,(self.lookup.refresh.call_count,self.lookup.status.call_count))
        self.assertEqual(self.next,next_due)
        self.assertEqual(state_files(),saved)
        self.assertEqual(self.contents(),before)

    def test_boundaries_and_complete_no_change(self):
        self.assertEqual(self.run_cmd("start")["next"],"2026-12-16T00:35:00Z")
        self.assertEqual(self.advance(3599)["phases"]["light"],1)
        self.assertNotIn("reports",self.entry())
        with mock.patch.object(app.space_report, "_digest",
                               side_effect=AssertionError("Light phase hashed file content")) as digest:
            self.assertEqual(self.advance(1)["next"],"2026-12-16T01:05:00Z")
            digest.assert_not_called()
        light = self.entry()
        self.assertEqual(light["base"],self.begin)
        self.assertEqual(light["checked"],"2026-12-16T00:35:00Z")
        self.assertEqual(light["reports"][0]["files"],2)
        self.assertEqual(light["reports"][0]["groups"],0)
        self.assertEqual(self.advance(1799)["phases"]["deep"],1)
        info = self.advance(1)
        self.assertIsNone(info["next"])
        self.assertEqual(info["phases"]["done"],1)
        self.assertEqual(self.entry()["reports"][0]["groups"],1)
        self.assertEqual(self.entry()["reports"][0]["repeated"],8)
        self.assertEqual(self.lookup.refresh.call_count,3)
        self.assertEqual(self.calls[-1],("cancel",None))
        self.advance(7200)
        self.assertEqual(self.lookup.refresh.call_count,3)
        self.assertEqual(self.contents(),self.before)

    def test_late_wake_runs_deep_once(self):
        self.run_cmd("start")
        self.assertEqual(self.advance(7*3600)["phases"]["done"],1)
        self.assertEqual(self.entry()["reports"][0]["groups"],1)
        self.assertEqual(self.lookup.refresh.call_count,2)
        self.assertEqual(self.contents(),self.before)

    def test_touch_new_interval_and_scope(self):
        self.assertEqual(self.run_cmd("touch",self.root)["skipped"],"disabled")
        self.run_cmd("start")
        self.now += 730
        outside = self.home/(self.root.name+"2")
        self.assertEqual(self.run_cmd("touch",outside)["skipped"],"outside_registered_roots")
        self.assertEqual(self.next,self.begin+3600)
        self.current.write_text("new version after handoff")
        with mock.patch.object(app,"signature",wraps=app.signature) as probe:
            self.run_cmd("touch",self.current)
            probe.assert_called_once()
        self.assertEqual(self.next,self.now+3600)
        self.assertEqual(self.advance(3600)["phases"]["deep"],1)
        self.old.write_text("additional change after inventory")
        after_edit=self.contents()
        self.run_cmd("touch",self.root)
        self.assertEqual(self.entry()["phase"],"light")
        self.assertNotIn("reports",self.entry())
        self.assertEqual(self.advance(1800)["phases"]["light"],1)
        self.assertEqual(self.contents(),after_edit)

    def test_read_only_touch_preserves_both_deadlines_and_final_report(self):
        self.run_cmd("start")
        self.now+=600
        self.current.read_text()
        self.assert_skip(self.root,"unchanged")
        self.assertEqual(self.next,self.begin+3600)
        self.advance(3000)
        self.now+=600
        self.assert_skip(self.current,"unchanged")
        self.assertEqual(self.next,self.begin+5400)
        self.advance(1200)
        self.assertEqual(self.entry()["phase"],"done")
        self.assert_skip(self.scope,"unchanged")
        self.assertIsNone(self.next)
        self.assertEqual(self.contents(),self.before)

    def test_new_edit_after_done_starts_once_and_duplicate_handoff_skips(self):
        self.run_cmd("start")
        self.advance(5400)
        self.current.write_text("revised")
        self.run_cmd("touch",self.root)
        initial=self.now
        self.assertEqual(self.next,initial+3600)
        self.now+=220
        self.assert_skip(self.root,"unchanged")
        self.assertEqual(self.next,initial+3600)
        self.assertEqual(self.advance(5180)["phases"]["done"],1)
        self.assertIsNone(self.next)

    def test_out_of_scope_edits_do_not_trigger(self):
        self.run_cmd("start")
        self.advance(5400)
        untracked=self.root/"README.md"
        untracked.write_text("not a monitored deliverable")
        with mock.patch.object(app,"signature") as probe:
            self.assert_skip(untracked,"outside_registered_roots")
            self.assert_skip(self.home/"other","outside_registered_roots")
            probe.assert_not_called()
        self.assert_skip(self.root,"unchanged")

    def test_busy_or_unreadable_touch_preserves_valid_baseline(self):
        self.run_cmd("start")
        self.now+=100
        before=self.entry()["sig"]
        flag=self.root/".workspace-busy"
        flag.write_text("rendering")
        self.current.write_text("different draft")
        self.assert_skip(self.root,"busy_or_unreadable")
        flag.unlink()
        with mock.patch.object(app.after_work,"_probe",side_effect=PermissionError):
            self.assert_skip(self.scope,"busy_or_unreadable")
        self.assertEqual(self.entry()["sig"],before)
        self.run_cmd("touch",self.root)
        self.assertNotEqual(self.entry()["sig"],before)
        self.assertEqual(self.next,self.now+3600)

    def test_config_unavailable_or_changed_touch_is_read_only(self):
        self.run_cmd("start")
        self.configure([])
        self.assert_skip(self.root,"config_changed")
        self.conf.write_text("{")
        self.assert_skip(self.root,"config_unavailable")
        self.conf.unlink()
        self.assert_skip(self.root,"config_unavailable")

    def test_start_remains_explicit_even_if_unchanged(self):
        self.run_cmd("start")
        self.advance(5400)
        self.assert_skip(self.root,"unchanged")
        self.assertEqual(self.run_cmd("start")["phases"]["light"],1)
        self.assertEqual(self.next,self.now+3600)

    def test_changed_between_checks(self):
        self.run_cmd("start")
        self.advance(3600)
        self.old.write_text("human changes after checklist")
        after_edit = self.contents()
        result=self.advance(1800)
        self.assertEqual(result["phases"]["light"],1)
        self.assertNotIn("reports",self.entry())
        self.assertEqual(self.next,self.now+3600)
        self.advance(5400)
        self.assertEqual(self.entry()["reports"][0]["groups"],0)
        self.assertEqual(self.contents(),after_edit)

    def test_changed_mid_scan_no_stale_output(self):
        self.run_cmd("start")
        inspect = app.inspect_project
        def race(*args):
            reports=inspect(*args)
            self.old.write_text("someone else edited during the scan")
            return reports
        with mock.patch.object(app,"inspect_project",side_effect=race):
            self.assertEqual(self.advance(5400)["phases"]["light"],1)
        self.assertNotIn("reports",self.entry())
        self.assertEqual(self.lookup.refresh.call_count,1)
        self.assertEqual(self.old.read_text(),"someone else edited during the scan")
        self.assertEqual(self.next,self.now+3600)

    def test_busy_and_hold(self):
        flag=self.root/".workspace-busy"
        flag.write_text("rendering")
        self.run_cmd("start")
        with mock.patch.object(app,"inspect_project") as inspect:
            for n in range(app.MAX_RETRIES):
                self.advance(3600)
            inspect.assert_not_called()
        self.assertEqual(self.entry()["phase"],"held")
        self.assertIsNone(self.next)
        self.assertEqual(flag.read_text(),"rendering")
        flag.unlink()
        self.assert_skip(self.scope,"no_baseline")
        self.run_cmd("start")
        self.assertEqual(self.entry()["tries"],0)
        self.advance(3600)
        self.assertEqual(self.entry()["phase"],"deep")
        self.assertEqual(self.contents(),self.before)

    def test_lock_on_root_outside_scan(self):
        flag=self.root/"review/.workspace-review.lock"
        flag.parent.mkdir()
        self.run_cmd("start")
        flag.write_text("editing")
        self.assertEqual(self.advance(3600)["phases"]["light"],1)
        self.assertIsNone(self.entry()["sig"])
        flag.unlink()
        self.assert_skip(self.scope,"unchanged")
        self.assertEqual(self.advance(3600)["phases"]["light"],1)
        self.assertEqual(self.advance(3600)["phases"]["deep"],1)

    def test_unreadable_scope_cannot_release(self):
        self.run_cmd("start")
        self.scope.rename(self.root/"renamed")
        self.assertEqual(self.advance(5400)["phases"]["light"],1)
        self.assertNotIn("reports",self.entry())
        self.assertFalse(self.scope.exists())
        self.assertEqual((self.root/"renamed/current.md").read_text(),"released")

    def test_scope_change_stops_and_no_reactivation(self):
        self.run_cmd("start")
        self.configure([dict(self.project, scan=["."])])
        self.assertFalse(self.advance(3600)["enabled"])
        self.assertIsNone(self.next)
        self.assertEqual(self.run_cmd("touch",self.scope)["skipped"],"disabled")
        self.assertEqual(self.contents(),self.before)

    def test_stop_is_sticky(self):
        self.run_cmd("start")
        self.assertFalse(self.run_cmd("stop")["enabled"])
        self.assertEqual(self.advance(5400)["skipped"],"disabled")
        self.assertIsNone(self.next)
        self.assertEqual(self.run_cmd("touch",self.root)["skipped"],"disabled")
        self.assertEqual(self.contents(),self.before)

    def test_audit_flags_only_changes(self):
        self.assertEqual(self.run_cmd("start")["alerts"],0)
        self.stats.update(new_missing=1)
        self.assertEqual(self.advance(3600)["alerts"],1)
        self.stats.update(new_missing=0, passed=1, regressions=1)
        self.assertEqual(self.advance(1800)["alerts"],2)
        self.assertEqual(app.read_state()["alerts"][0]["new_missing"],1)
        self.assertEqual(app.read_state()["alerts"][1]["regressions"],1)
        self.assertEqual(self.contents(),self.before)

    def test_one_timer_batches_only_after_both_deadlines(self):
        project=self.home/"second"
        project.mkdir()
        self.configure([self.project,dict(name="second",root=str(project))])
        self.run_cmd("start")
        self.now+=60
        (project/"output.md").write_text("new")
        self.run_cmd("touch",project)
        self.assertEqual(self.next,self.begin+3660)
        self.assertEqual(self.advance(3600)["phases"]["deep"],2)
        self.assertEqual(self.next,self.begin+5460)
        self.assertEqual(self.advance(1800)["phases"]["done"],2)
        self.assertIsNone(self.next)

    def test_previous_link_dropped_even_if_fixed_questions_still_pass(self):
        self.stats["missing_items"]=[dict(project="文档",path="missing.md")]
        self.assertEqual(self.run_cmd("start")["tracked"],2)
        old = self.records["items"].pop()
        self.stats["missing_items"].append(dict(project="文档",path="newly-missing.md"))
        info = self.advance(3600)
        self.assertEqual((info["new_broken"],info["not_indexed"],info["alerts"]),(1,1,1))
        self.records["items"].append(old)
        self.stats["missing_items"].pop()
        info = self.advance(1800)
        self.assertEqual((info["new_broken"],info["not_indexed"],info["alerts"]),(0,0,1))
        self.assertEqual(self.contents(),self.before)

    def test_invalid_scope_rejected(self):
        for item in (dict(self.project, scan=[".."]),dict(self.project, root=str(self.state),scan=["."]),
                     dict(self.project, scan=["xwechat_files"]),dict(self.project,scan=["WeChat Files"])):
            self.configure([item])
            with self.assertRaises(ValueError):
                app.specs()
        self.fake_timer.assert_not_called()
        self.assertEqual(self.contents(),self.before)

    def test_arm_error_records_failure_and_keeps_sources(self):
        self.fake_timer.side_effect=RuntimeError("test timer offline")
        with self.assertRaises(RuntimeError):
            self.run_cmd("start")
        self.assertIn("test timer offline",str(app.read_state()['history']))
        self.assertEqual(self.contents(),self.before)


if __name__=="__main__":
    unittest.main()
