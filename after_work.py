#!/usr/bin/env python3
"""Wait in the foreground for one quiet interval, print one checklist and exit.

Use a trusted local project. Polling sees metadata changes, not human presence.
Ctrl+C cancels. No background service, cleanup or automatic restart is installed.
"""
import argparse
import hashlib
import math
import os
import re
from pathlib import Path
import stat
import sys
import time

if __package__:
    from . import space_report
else:
    import space_report


BUSY = {".workspace-busy", "review/.workspace-review.lock"}
ENTRIES = {"README.md", "PROJECT_CARD.md", "review/current/ACCEPTANCE_NOTE.md", "work/CONTEXT_NOTE.md"}


def _local(value):
    if not value or str(value).replace("\\", "/").startswith("//") or ".." in Path(value).parts:
        raise ValueError("Use an explicit local path")
    return Path(os.path.abspath(value))


def _folder(path):
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if space_report._skip(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Linked or offline folder")
    return path.resolve(strict=True)


def _destination(root, value, suffix=".md"):
    path = _local(value)
    dest = _folder(path.parent) / path.name
    if dest.suffix.lower() != suffix or ":" in dest.name or dest.is_relative_to(root):
        raise ValueError("Use a new external file with the requested extension")
    try:
        dest.lstat()
    except FileNotFoundError:
        return dest
    raise FileExistsError()


def _probe(root):
    digest, entries, pending = hashlib.sha256(), [], [root]
    versions, seen = {}, set()
    _folder(root)
    while pending:
        folder = pending.pop()
        try:
            info = folder.lstat()
            if space_report._skip(info) or not stat.S_ISDIR(info.st_mode):
                return None
            if folder == root:
                digest.update(repr((info.st_dev, info.st_ino, info.st_mtime_ns)).encode("ascii"))
            with os.scandir(folder) as items:
                names = sorted(item.name for item in items)
            for name in names:
                path = folder / name
                rel = path.relative_to(root).as_posix()
                if rel.casefold() in BUSY:
                    return None
                info = path.lstat()
                if space_report._skip(info):
                    continue
                signature = (rel, info.st_dev, info.st_ino, info.st_mode, info.st_size,
                             info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)
                digest.update(repr(signature).encode("utf-8"))
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif rel in ENTRIES:
                    entries.append(rel)
                else:
                    match = re.match(r"^(work|output)/(v[0-9]{1,6})/", rel, re.I)
                    if match and info.st_ino:
                        key = "/".join(match.groups())
                        identity = (key, info.st_dev, info.st_ino)
                        if identity not in seen:
                            seen.add(identity)
                            versions[key] = versions.get(key, 0) + info.st_size
        except (FileNotFoundError, NotADirectoryError):
            return None
    return digest.digest(), entries, versions


def _size(n):
    return f"{n / 2**20:.2f} MiB" if n >= 2**20 else f"{n:,} 字节"


def _checklist(data, entries, minutes, versions):
    lines = ["# 暂停后的文件整理清单", "",
             f"连续 {minutes:g} 分钟未观察到项目变动。盘点时间为 {data['scanned_at_utc']}。",
             f"共观察到 {data['files']} 个独立文件，逻辑大小合计 {_size(data['logical_bytes'])}。",
             "现有入口为 " + "、".join(f"`{e}`" for e in entries) if entries else "未找到常用交接入口，请确认项目实际入口。",
             "", "## 最大文件", ""]
    for item in data["largest"]:
        label = " ".join(item["path"].replace("`", "｀").split())
        lines.append(f"- `{label}` · {_size(item['logical_bytes'])}")
    if not data["largest"]:
        lines.append("未观察到普通文件。")
    if versions:
        lines += ["", "## 按修订目录回看", "",
                  "各目录内按文件身份计一次。不同目录可能共用数据。版本号不能证明哪一版仍在用。", ""]
        for key in sorted(versions, key=lambda k: (k.split("/")[0], -int(k.split("/")[1][1:]))):
            lines.append(f"- `{key}` · {_size(versions[key])}")
        lines += ["", "换机前按用途选当前稿，常用回退稿和里程碑保留在主项目。先核对旧目录里的原件与验证记录。"]
    if data.get("alias_bytes"):
        lines.extend(["", f"同一实体的其他路径在按名称合计时会多算 {_size(data['alias_bytes'])}。"])
    if "duplicate_groups" in data:
        lines.extend(["", f"逐字节核对后发现 {len(data['duplicate_groups'])} 组内容相同的非空文件。"])
        for group in data["duplicate_groups"][:5]:
            shown = [" ".join(p.replace("`", "｀").split()) for p in group["paths"][:3]]
            lines.append(f"- 每份 {_size(group['bytes_each'])} · 共 {len(group['paths'])} 份 · `" +
                         "`、`".join(shown) + "`")
    else:
        lines.extend(["", "本次只读元数据，未比对文件内容。"])
    lines += [f"跳过 {sum(data['skipped'].values())} 项，记录 {len(data['issues'])} 项异常。",
              "", "## 需要人工确认", "",
              "- [ ] 打开交接入口，确认每项成果的最新可用版本和下次接手的位置。",
              "- [ ] 确认原片、工程、历史版本和验证证据能恢复，核对其他项目是否仍在引用。",
              "", "轮询可能漏掉两次检查之间的变化，也无法判断人是否仍在阅读或渲染。",
              "旧版和重复文件都不能据此判定可删除。逻辑大小不代表可回收空间。"]
    return "\n".join(lines) + "\n"


def _snapshot(root):
    import importlib.util
    script = Path(__file__).resolve().with_name("find_files.py")
    spec = importlib.util.spec_from_file_location("finder", script)
    finder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(finder)
    return finder.render(finder.catalogue([{"root": str(root)}], root.parent))


def observe(root, minutes, poll=30, duplicates=False, clock=time, finder=None):
    delay = minutes * 60
    if not all(math.isfinite(v) and v > 0 for v in (delay, poll)):
        raise ValueError("Expected positive finite intervals")
    previous, deadline = None, 0
    while True:
        state = _probe(root)
        now = clock.monotonic()
        if state is None or state != previous:
            previous, deadline = state, now + delay
        if state is not None and now >= deadline:
            data = space_report.report(root, duplicates=duplicates, top=3)
            snapshot = _snapshot(root) if finder else None
            if _probe(root) == state:
                if finder:
                    with _destination(root, finder, ".html").open("xb") as stream:
                        stream.write(snapshot)
                return _checklist(data, state[1], minutes, state[2])
            previous = None
            continue
        clock.sleep(min(poll, deadline - now))


def main(argv=None, clock=time):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True, help="Local project folder")
    parser.add_argument("--idle-minutes", type=float, help="Minutes of observed quiet (default 60, or 90 for --duplicates)")
    parser.add_argument("--poll-seconds", type=float, default=30, help="Metadata polling interval (default 30)")
    parser.add_argument("--duplicates", action="store_true", help="Confirm exact duplicate groups after waiting")
    parser.add_argument("--out", help="New external .md file instead of stdout")
    parser.add_argument("--finder", help="Also write a new external offline .html file catalogue after the quiet interval")
    args = parser.parse_args(argv)
    try:
        root = _folder(_local(args.root))
        if args.out is not None:
            _destination(root, args.out)
        if args.finder:
            _destination(root, args.finder, ".html")
        minutes = args.idle_minutes if args.idle_minutes is not None else (90 if args.duplicates else 60)
        text = observe(root, minutes, args.poll_seconds, args.duplicates, clock, args.finder)
        if args.out is None:
            sys.stdout.write(text)
        else:
            with _destination(root, args.out).open("x", encoding="utf-8") as stream:
                stream.write(text)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        print(f"{type(exc).__name__}. Check paths, access, busy state and intervals.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
