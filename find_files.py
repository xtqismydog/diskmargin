"""A small local file catalogue for people who remember a purpose, not a path."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
from urllib.parse import unquote

SAFE = set("pdf md txt doc docx xls xlsx ppt pptx png jpg jpeg webp gif mp4 mkv mov mp3 wav m4a srt zip 7z gz tar rar".split())
VISIBLE = SAFE | set("html htm csv tsv svg webm mov flac aac ass vtt wmv avi odp odt ods gz tar rar psd fig".split())
SKIP = set("node_modules vendor target cache dist build __pycache__ venv frames thumbnails tmp temp".split())
HISTORY = set("history archive archives snapshots archived review-history 历史 归档".split())
ENTRY = ["review/current/ACCEPTANCE_NOTE.md", "README.md", "PROJECT_CARD.md"]
WORDS = {"cover": "封面", "script": "口播稿 台词", "captions": "字幕", "srt": "字幕",
         "speech": "讲稿", "docx": "word 文档", "pptx": "ppt 幻灯片", "xlsx": "excel 表格",
         "video": "视频 成片", "pages": "图卡", "mp4": "视频", "zip": "压缩包"}
LINK = re.compile(r"""(?<!!)\[([^\]\n]+)\]\(\s*(<[^>\n]*>|(?:[^\s()<>"]|\([^()\n]*\))+)(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""")
STAMP = b"<!-- local-file-finder/1 "
TEMPLATE = Path(__file__).resolve().parent / "assets" / "finder.html"
DEFAULT = Path.home() / ".diskmargin" / "projects.json"


def normalize(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def local_path(value, base):
    """Reject network, device and stream paths before doing I/O."""
    s = str(value).replace("\\", "/")
    if not s or s.startswith("//") or (os.name == "nt" and s.startswith("/")) or "\x00" in s or ":" in s[2:] or s.startswith(":"):
        raise ValueError("Expected a local path")
    path = Path(s)
    if path.drive and not path.is_absolute():
        raise ValueError("Drive-relative paths are ambiguous")
    return Path(os.path.abspath(base / path))


def protected(name):
    return (name.startswith((".", "~", "$")) or name.casefold() in SKIP or
            any(part in name for part in ("密码", "密钥", "私钥", "口令")) or
            bool(re.search(r"(?i)(^|[-_. ])(secret[s]?|passwords?|credentials?|id_rsa|tokens?|private[-_]?key|api[-_]?key|密码|密钥|口令|私钥|凭证)([_. -]|$)", name)))


def blocked(path):
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return False
    flags = getattr(meta, "st_file_attributes", 0)
    return stat.S_ISLNK(meta.st_mode) or bool(flags & (0x400 | 0x1000 | 0x2 | 0x4))


def within(root, path):
    if not path.is_relative_to(root):
        return False
    here = root
    for part in path.relative_to(root).parts:
        if protected(part) or (os.path.isreserved(part) if hasattr(os.path, "isreserved") else Path(part).is_reserved()):
            return False
        here = here / part
        if blocked(here):
            return False
    return True


def checked_path(value, base):
    path = local_path(value, base)
    for part in [*reversed(path.parents), path]:
        if part != Path(path.anchor) and blocked(part):
            raise ValueError("Link or offline path rejected: " + str(part))
    return path


def parse_links(page):
    with page.open("rb") as f:
        data = f.read(262145)
    if len(data) > 262144:
        raise ValueError("Entry exceeds 256 KiB")
    sections = {}
    fenced = False
    body = re.sub(r"<!--.*?(?:-->|\Z)", "", data.decode("utf-8-sig", "replace"), flags=re.S)
    for line in body.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = re.match(r"^ {0,3}(#{1,6})\s+", line)
        if heading:
            depth = len(heading[1])
            sections = {d: v for d, v in sections.items() if d < depth}
            sections[depth] = bool(re.search(
                r"历史|旧版|旧稿|过去|最近做了什么|以往|归档|存档|history|previous|archive|timeline|recent work", line, re.I))
        historical = any(sections.values())
        line = re.sub(r"`(\[[^`]*?\]\([^`]*?\))`", "", line)
        for label, link in LINK.findall(line):
            label = label.strip("`")
            value = unquote(link.strip("<>").split("#")[0])
            if not value or re.match(r"^(?:[a-z][a-z0-9+.-]+:|[/\\])", value, re.I):
                continue
            try:
                path = local_path(value, page.parent)
            except ValueError:
                continue
            yield path, label[:140], historical or bool(re.search("上版|旧版|旧稿|历史|存档|归档|previous|archived", label, re.I))


def project(spec, base, cap, exclude):
    root = checked_path(spec["root"], base)
    title = spec.get("name") or root.name
    if not root.is_dir() or not root.name or not title:
        raise ValueError("Choose an existing project folder: " + str(root))
    found = {}
    partial = False
    visits = 0
    past = set()
    deliberate = set()

    def add(path, label="", kind="other", pin=False, aliases=(), html=False, trust=False):
        nonlocal partial
        if path == exclude or not within(root, path):
            if trust:
                raise ValueError("Shortcut outside the allowed project or skipped: " + str(path))
            return
        ext = path.suffix.lower().lstrip(".")
        directory = path.is_dir()
        rel = path.relative_to(root)
        if not directory and ext not in VISIBLE and not (label and not ext and not path.exists()):
            return
        if not trust and any(part.casefold() in HISTORY for part in (rel.parts if directory else rel.parts[:-1])):
            kind = "history"
        if path in found:
            if label and path not in deliberate and found[path]["kind"] not in (kind, "missing"):
                found[path]["kind"] = "other"
            if label:
                found[path]["terms"] += " " + label
            return
        if len(found) >= cap:
            partial = True
            return
        if kind == "other" and any(folder in past for folder in path.parents):
            kind = "history"
        if directory:
            ext = ""
        if path.is_file() or directory:
            meta = path.stat()
            size = None if directory else meta.st_size
            when = dt.datetime.fromtimestamp(meta.st_mtime, dt.timezone.utc).date().isoformat()
        elif label and not path.exists():
            kind, when, size = "missing", "", None
        else:
            return
        valid = kind != "missing"
        direct = directory or ext in SAFE or (trust and html and ext == "html")
        words = re.findall("[a-z0-9]+", path.name.casefold())
        if "pages" in rel.parts:
            words.append("pages")
        terms = [*spec.get("aliases", []), *aliases, *(WORDS[w] for w in words if w in WORDS)]
        if kind == "history":
            terms += ["旧稿 旧版 历史 当时"]
        if "publish_ready" in rel.parts or "publish_package" in rel.parts:
            terms += ["发布包"]
            if ext in ("mov", "mp4"):
                terms += ["成片"]
        found[path] = dict(project=title, kind=kind, label=label or path.name, path=rel.as_posix(),
                           ext=ext, href=path.as_uri() if valid and direct else "",
                           folder=path.parent.as_uri() if valid and path != root else "",
                           absolute=str(path), terms=" ".join(terms), mtime=when, size=size,
                           dir=directory, pin=bool(pin and valid))

    for item in spec.get("shortcuts", []):
        if item.get("kind", "other") not in ("current", "history", "other"):
            raise ValueError("Invalid shortcut kind")
        deliberate.add(local_path(item["path"], root))
        add(local_path(item["path"], root), item["label"], item.get("kind", "other"),
            item.get("pin", False), item.get("aliases", []), item.get("allow_html", False), True)

    for rel in spec.get("entries", ENTRY):
        page = local_path(rel, root)
        try:
            if not within(root, page) or page.suffix.lower() != ".md":
                if "entries" in spec:
                    partial = True
                continue
            if not page.exists() and "entries" in spec:
                add(page, page.name)
            if page.is_file():
                for path, label, history in parse_links(page):
                    try:
                        add(path, label, "history" if history else "current")
                    except (OSError, ValueError):
                        partial = True
                        continue
                    if (history and path.name.lower() in ("readme.md", "acceptance_note.md")
                            and path in found and path.parent != root and found[path]["kind"] == "history"):
                        past.add(path.parent)
        except (OSError, ValueError):
            partial = True

    def incomplete(_):
        nonlocal partial
        partial = True

    for start in spec.get("scan", ["."]):
        directory = local_path(start, root)
        if not within(root, directory) or not directory.is_dir():
            raise ValueError("Invalid scan folder: " + str(directory))
        for parent, dirs, files in os.walk(directory, onerror=incomplete):
            if len(found) >= cap or visits >= cap * 20:
                partial = True
                break
            visits += len(files) + len(dirs) + 1
            allowed = []
            for name in sorted(dirs):
                try:
                    if not protected(name) and not blocked(Path(parent) / name):
                        allowed.append(name)
                except OSError:
                    partial = True
            dirs[:] = allowed
            for name in sorted(files):
                if len(found) >= cap:
                    partial = True
                    break
                if Path(name).suffix.lower().lstrip(".") in VISIBLE and not protected(name):
                    path = Path(parent) / name
                    try:
                        add(path)
                    except OSError:
                        partial = True
    return title, list(found.values()), partial


def catalogue(specs, base, cap=2500, exclude=None):
    data = {"created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "projects": [], "items": [], "truncated": False}
    for spec in specs:
        title, items, partial = project(spec, base, cap, exclude)
        if title in data["projects"]:
            raise ValueError("Give each project a unique name")
        data["projects"].append(title)
        data["items"].extend(items)
        data["truncated"] |= partial
    data["items"].sort(key=lambda i: (not i["pin"], ["current", "other", "history", "missing"].index(i["kind"]),
                                      -int(i["mtime"].replace("-", "") or 0), i["path"]))
    return data


def joined(word, fields):
    """A project fragment immediately followed by a file description."""
    for pos in range(2, min(len(word) - 1, len(fields[-1]) + 1)):
        if word[:pos] in fields[-1] and any(word[pos:] in f for f in fields[:-1]):
            return True
    return False


def search(data, query, limit):
    keys = [s for s in map(normalize, query.split()) if s]
    if not keys:
        raise ValueError("Enter letters or numbers")
    hits = []
    for item in data["items"]:
        base = Path(item["path"]).name
        fields = [normalize(f) for f in (item["label"], Path(base).stem, base, item["terms"],
                                         item["path"], item["project"])]
        score = {"current": 18, "other": 1, "history": 5, "missing": -12}[item["kind"]]
        for key in keys:
            match = max((w + (36 if key == field else 14 if field.startswith(key) else 0)
                         for field, w in zip(fields, (115, 115, 115, 74, 54, 45)) if key in field), default=0)
            if not match and joined(key, fields):
                match = 30
            if not match:
                break
            score += match
        else:
            hits.append((item, score))
    hits.sort(key=lambda pair: (not pair[0]["pin"], -pair[1]))
    return [item for item, _ in hits[:limit]]


def render(data):
    template = TEMPLATE.read_text("utf-8")
    key = "__CATALOG_JSON__"
    if template.count(key) != 1:
        raise ValueError("Invalid finder template")
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for c in "<>&\u2028\u2029":
        raw = raw.replace(c, "\\u%04x" % ord(c))
    page = template.replace(key, raw).encode()
    return STAMP + hashlib.sha256(page).hexdigest().encode() + b" -->\n" + page


def publish(path, data, refresh):
    if path.suffix.lower() != ".html" or not path.parent.is_dir():
        raise ValueError("Use a .html file in an existing local folder")
    if not refresh or not path.exists():
        with path.open("xb") as f:
            f.write(data)
        return
    previous = path.read_bytes()
    marker, _, page = previous.partition(b"\n")
    if marker != STAMP + hashlib.sha256(page).hexdigest().encode() + b" -->":
        raise ValueError("Refusing to overwrite a modified or unrelated file")
    with tempfile.NamedTemporaryFile(delete=False, dir=path.parent) as tmp:
        temp = Path(tmp.name)
        tmp.write(data)
    try:
        if path.read_bytes() != previous or blocked(path):
            raise ValueError("File changed during refresh")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    src = cli.add_mutually_exclusive_group(required=True)
    src.add_argument("--root", action="append", help="One project per flag")
    src.add_argument("--config", help="Explicit local JSON file, or 'personal' for ~/.diskmargin/projects.json")
    cli.add_argument("--query", help="Space-separated words, all required")
    cli.add_argument("--limit", type=int, default=5)
    cli.add_argument("--cap", type=int, default=2500, help="File limit per project")
    cli.add_argument("--html", help="Create a private offline snapshot")
    cli.add_argument("--refresh", action="store_true", help="Replace an unchanged finder snapshot")
    args = cli.parse_args()
    if not (args.html or args.query) or min(args.cap, args.limit) < 1 or (args.refresh and not args.html):
        cli.error("Choose --query or --html, positive limits and use --refresh only with --html")
    try:
        base = Path.cwd()
        if args.config:
            config = checked_path(DEFAULT if args.config == "personal" else args.config, base)
            specs = json.loads(config.read_text("utf-8-sig"))["projects"]
            base = config.parent
        else:
            specs = [{"root": root} for root in args.root]
        if not specs or not isinstance(specs, list):
            raise ValueError("Select at least one project")
        target = checked_path(args.html, Path.cwd()) if args.html else None
        data = catalogue(specs, base, args.cap, target)
        result = dict(projects=len(specs), files=len(data["items"]), truncated=data["truncated"])
        if args.query:
            hits = search(data, args.query, args.limit)
            result["matches"] = [{k: hit[k] for k in ("project", "kind", "label", "path", "absolute")} for hit in hits]
        if target:
            publish(target, render(data), args.refresh)
            result["snapshot"] = str(target)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
