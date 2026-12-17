"""A self-contained smoke test. No tasks, no user settings, no real project files."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import lookup
import space_report


def demo():
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        root = base / "exhibit"
        root.mkdir()
        (root / "drafts").mkdir()
        poster = root / "poster.md"
        poster.write_text("周六，东门集合。", encoding="utf8")
        (root / "drafts/copy.md").write_bytes(poster.read_bytes())
        (root / "README.md").write_text("[展览海报](poster.md)", encoding="utf8")
        config = base / "projects.json"
        spec = {"name": "春季展览", "root": str(root), "checks": [
            {"query": "展览海报", "path": "poster.md"}]}
        config.write_text(json.dumps({"projects": [spec]}), encoding="utf8")
        with patch.object(lookup, "CONFIG", config), patch.object(lookup, "_encoder", return_value=None):
            report = lookup.refresh(base / "index")
            if not report["ok"] or report["passed"] != 1:
                raise RuntimeError("Unexpected search ranking")
            result = lookup.find(base / "index", "展览海报")
            hit = result["matches"][0]
            assert Path(hit["absolute"]) == poster and hit["kind"] == "current"
            print("找到了", hit["label"], "→", poster.name)
            spec["checks"][0]["path"] = "wrong.md"
            config.write_text(json.dumps({"projects": [spec]}), encoding="utf8")
            failed = lookup.refresh(base / "index")
            assert not failed["ok"] and failed["using_previous"]
            print("模拟一次首条命中失败，旧索引已保留。")
        groups = space_report.report(root, duplicates=True)["duplicate_groups"]
        assert len(groups) == 1 and poster.exists() and (root / "drafts/copy.md").exists()
        print("重复文件", " = ".join(groups[0]["paths"]), "（两个文件均保留）")


if __name__ == "__main__":
    demo()
