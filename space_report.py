#!/usr/bin/env python3
"""Read-only inventory of one explicit, trusted local folder (Python 3.9+).

Use a quiet project folder or separately saved attachments. Avoid application
data stores and live sync folders. This is a best-effort observation, not a
filesystem snapshot. Relative names in the report may still be sensitive.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import heapq
import json
import os
from pathlib import Path
import stat
import sys
from typing import NamedTuple


TYPES = {
    category_ext: category
    for category, extensions in {
        "video": "mp4 mov m4v mkv avi ts webm flv mxf",
        "audio": "aac wav mp3 m4a flac ogg wma",
        "image": "gif jpg jpeg png bmp tiff tif webp heic svg",
        "document": "pdf doc docx xls xlsx csv ppt pptx md txt rtf odt",
        "archive": "zip 7z rar tar gz bz2 xz zst",
    }.items()
    for category_ext in extensions.split()
}
CHUNK = 1024 * 1024


class File(NamedTuple):
    path: Path
    identity: tuple
    size: int
    mtime_ns: int
    ctime_ns: int


class ChangedDuringScan(OSError):
    pass


def _skip(info):
    flags = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "link_or_reparse_point"
    if flags & stat.FILE_ATTRIBUTE_OFFLINE:
        return "offline"
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        return "special_file"
    return None


def _file(path, info):
    # Windows Python 3.12 can report different ctimes via lstat and fstat.
    # Use the creation timestamp consistently, plus identity, size and mtime.
    stamp = getattr(info, "st_birthtime_ns", info.st_ctime_ns) if os.name == "nt" else info.st_ctime_ns
    return File(path, (info.st_dev, info.st_ino), info.st_size, info.st_mtime_ns, stamp)


def _check(item, info):
    if _skip(info) or not stat.S_ISREG(info.st_mode) or _file(item.path, info) != item:
        raise ChangedDuringScan()


def _opener(name, flags):
    return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


@contextmanager
def _reader(item):
    _check(item, item.path.lstat())
    with open(item.path, "rb", opener=_opener) as stream:
        _check(item, os.fstat(stream.fileno()))
        yield stream
        _check(item, os.fstat(stream.fileno()))
    _check(item, item.path.lstat())


def _chunks(stream, expected):
    while expected:
        part = stream.read(min(CHUNK, expected))
        if not part:
            raise ChangedDuringScan()
        expected -= len(part)
        yield part
    if stream.read(1):
        raise ChangedDuringScan()


def _digest(item):
    digest = hashlib.sha256()
    with _reader(item) as stream:
        for part in _chunks(stream, item.size):
            digest.update(part)
    return digest.digest()


def _equal(left, right):
    with _reader(left) as a, _reader(right) as b:
        for part in _chunks(a, left.size):
            if part != b.read(len(part)):
                return False
        return not b.read(1)


def _groups(sizes, issue, relative):
    for items in sizes.values():
        if len(items) < 2:
            continue
        hashes = defaultdict(list)
        for item in items:
            try:
                hashes[_digest(item)].append(item)
            except OSError as exc:
                issue(item.path, "hash", exc)
        for candidates in hashes.values():
            if len(candidates) < 2:
                continue
            classes = []
            try:
                for item in candidates:
                    for group in classes:
                        if _equal(group[0], item):
                            group.append(item)
                            break
                    else:
                        classes.append([item])
                for item in candidates:
                    _check(item, item.path.lstat())
            except OSError as exc:
                # One participant or its representative changed. Suppress
                # the entire hash bucket instead of reporting a stale pair.
                for affected in candidates:
                    issue(affected.path, "comparison_group_excluded", exc)
                continue
            for group in classes:
                if len(group) > 1:
                    yield {"bytes_each": group[0].size,
                           "repeated_logical_bytes": group[0].size * (len(group) - 1),
                           "paths": sorted(relative(f.path) for f in group)}


def _age(seconds):
    if seconds < 0:
        return "future"
    days = seconds / 86400
    return "under_7d" if days < 7 else "7_to_under_30d" if days < 30 else (
        "30_to_under_90d" if days < 90 else "90d_or_more")


def _add(totals, key, size):
    bucket = totals.setdefault(key, {"files": 0, "logical_bytes": 0})
    bucket["files"] += 1
    bucket["logical_bytes"] += size


def report(root, duplicates=False, top=10, show_links=False, _inventory=None):
    if not root or top < 0:
        raise ValueError("Provide a folder and a nonnegative top count")
    root = Path(os.path.abspath(root))
    for part in (*reversed(root.parents), root):
        info = part.lstat()
        if _skip(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Expected a directory without linked or offline components")
    now = datetime.now(timezone.utc)
    data = {
        "status": "ok", "scanned_at_utc": now.isoformat().replace("+00:00", "Z"),
        "mode": "exact_duplicates" if duplicates else "metadata",
        "files": 0, "logical_bytes": 0, "by_type": {}, "by_modified_age": {},
        "largest": [], "skipped": Counter(), "issues": [],
        "limits": [
            "Logical sizes do not measure physical space or reclaimable bytes.",
            "Modification age does not measure inactivity. File types use extensions.",
            "A scan is not an atomic snapshot. Equal bytes do not imply interchangeable files.",
        ],
    }

    def relative(path):
        return path.relative_to(root).as_posix()

    def issue(path, stage, exc):
        data["status"] = "partial"
        data["issues"].append({"path": relative(path), "stage": stage,
                               "error": type(exc).__name__})

    seen, sizes, largest = set(), defaultdict(list), []
    multi = {}
    data["alias_bytes"] = 0
    todo = [root]
    while todo:
        folder = todo.pop()
        try:
            current = folder.lstat()
            if _skip(current) or not stat.S_ISDIR(current.st_mode):
                raise ChangedDuringScan()
            with os.scandir(folder) as entries:
                names = sorted(entry.name for entry in entries)
        except OSError as exc:
            issue(folder, "list", exc)
            continue
        for name in names:
            path = folder / name
            try:
                # DirEntry.stat() lacks file identity on Windows Python 3.9.
                info = path.lstat()
            except OSError as exc:
                issue(path, "stat", exc)
                continue
            reason = _skip(info)
            if reason:
                data["skipped"][reason] += 1
                continue
            if stat.S_ISDIR(info.st_mode):
                todo.append(path)
                continue
            item = _file(path, info)
            if not info.st_ino:
                issue(path, "file_identity_unavailable", OSError())
                continue
            if info.st_nlink > 1:
                group = multi.setdefault(item.identity, {"bytes": item.size, "observed": 0,
                                                          "reported_links": info.st_nlink})
                group["observed"] += 1
                if show_links:
                    group.setdefault("paths", []).append(relative(path))
            if item.identity in seen:
                data["alias_bytes"] += item.size
                data["skipped"]["hard_link_alias"] += 1
                continue
            seen.add(item.identity)
            if _inventory is not None and item.size:
                _inventory[item.identity] = item
            data["files"] += 1
            data["logical_bytes"] += item.size
            kind = TYPES.get(path.suffix[1:].lower(), "other")
            age = _age(now.timestamp() - item.mtime_ns / 1e9)
            _add(data["by_type"], kind, item.size)
            _add(data["by_modified_age"], age, item.size)
            if top:
                heapq.heappush(largest, (item.size, relative(path), age))
                if len(largest) > top:
                    heapq.heappop(largest)
            if duplicates and item.size:
                sizes[item.size].append(item)
    data["paths"] = data["files"] + data["skipped"].get("hard_link_alias", 0)
    data["files_with_unseen_links"] = sum(g["reported_links"] > g["observed"] for g in multi.values())
    if show_links:
        data["link_groups"] = sorted(multi.values(), key=lambda g: -g["bytes"])
    data["limits"].append("Aliases already share bytes. Unseen links may lie outside this scan.")
    data["largest"] = [{"path": name, "logical_bytes": size, "modified_age": age}
                       for size, name, age in sorted(largest, reverse=True)]
    if duplicates:
        groups = sorted(_groups(sizes, issue, relative),
                        key=lambda g: (-g["repeated_logical_bytes"], g["paths"]))
        data["duplicate_groups"] = groups
        data["repeated_logical_bytes"] = sum(g["repeated_logical_bytes"] for g in groups)
    return data


def compare(root, others, top=10, show_links=False, duplicates=False):
    """Compare independent files by size, SHA-256 and bytes across selected trees."""
    if not others:
        raise ValueError("Select at least one comparison folder")
    roots = [Path(os.path.abspath(v)) for v in [root, *others]]
    for i, folder in enumerate(roots):
        if any(folder.is_relative_to(base) or base.is_relative_to(folder) for base in roots[:i]):
            raise ValueError("Comparison folders must not overlap")
    primary, peers = {}, {}
    r = report(root, duplicates, top, show_links, primary)
    sizes = {f.size for f in primary.values()}
    r.update(compared=[], cross_folder_matches=[], matched_primary_bytes=0)
    for i, folder in enumerate(roots[1:], start=1):
        items = {}
        summary = report(folder, top=0, _inventory=items)
        r["compared"].append({"number": i, "files": summary["files"], "status": summary["status"],
                              "issues": summary["issues"], "skipped": summary["skipped"]})
        if summary["status"] != "ok":
            r["status"] = "partial"
        for key, item in items.items():
            if item.size in sizes and key not in primary:
                peers.setdefault(key, (i, item))
    by_size = defaultdict(list)
    for i, item in peers.values():
        by_size[item.size].append(item)
    for item in primary.values():
        if item.size in by_size:
            by_size[item.size].append(item)

    def ref(path):
        for i, folder in enumerate(roots):
            if path.is_relative_to(folder):
                return str(i) + "/" + path.relative_to(folder).as_posix()
        raise ValueError("Unknown folder")

    def issue(path, stage, exc):
        r["status"] = "partial"
        r["issues"].append({"path": ref(path), "stage": stage, "error": type(exc).__name__})

    for group in _groups(by_size, issue, ref):
        here = [v[2:] for v in group["paths"] if v.startswith("0/")]
        there = [v for v in group["paths"] if not v.startswith("0/")]
        if here and there:
            r["cross_folder_matches"].append({"primary": here, "other": there,
                                               "bytes_each": group["bytes_each"]})
            r["matched_primary_bytes"] += len(here) * group["bytes_each"]
    r["cross_folder_matches"].sort(key=lambda g: -g["bytes_each"])
    r["limits"].append("Comparison numbers follow --compare-root order. Matched bytes are not savings.")
    return r


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True, help="Single folder to inventory recursively")
    parser.add_argument("--top", type=int, default=10, help="Largest files to show (default 10)")
    parser.add_argument("--show-links", action="store_true",
                        help="Show relative names of hard links and the total link count")
    parser.add_argument("--compare-root", action="append", default=[],
                        help="Compare with a separate folder using SHA-256 and bytes, repeatable")
    parser.add_argument("--duplicates", action="store_true",
                        help="Read nonempty size matches for SHA-256 and byte comparison")
    args = parser.parse_args(argv)
    try:
        if args.compare_root:
            data = compare(args.root, args.compare_root, args.top, args.show_links, args.duplicates)
        else:
            data = report(args.root, args.duplicates, args.top, args.show_links)
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": type(exc).__name__,
                          "hint": "Check folder, access, links and top count."}))
        return 2
    print(json.dumps(data, indent=2, ensure_ascii=True))
    return 0 if data["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
