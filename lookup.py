"""Private short lookup and conservative, same-ranking output comparisons."""
import argparse
import base64
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import sysconfig
import tempfile
import types
from contextlib import contextmanager

FINDER = Path(__file__).resolve().with_name("find_files.py")
_spec = importlib.util.spec_from_file_location("personal_find_files", FINDER)
ff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ff)
CONFIG = ff.DEFAULT
CASES = None  # Tests may inject fixed probes instead of using the local project list.
ENC_HASH = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
APP_ID = 20071801


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _json(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def _encoder(state):
    # Do not call tiktoken.get_encoding: it can initiate a download on cache miss.
    cache = (os.environ.get("TIKTOKEN_CACHE_DIR") or os.environ.get("DATA_GYM_CACHE_DIR")
             or str(Path(tempfile.gettempdir()) / "data-gym-cache"))
    url = b"https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
    for file in (Path(state) / "o200k_base.tiktoken", Path(cache) / hashlib.sha1(url).hexdigest()):
        try:
            file = ff.checked_path(file, Path.cwd())
            if not file.is_file() or file.stat().st_size > 6_000_000:
                continue
            raw = file.read_bytes()
            if hashlib.sha256(raw).hexdigest() != ENC_HASH:
                continue
            site = sysconfig.get_paths()["purelib"]
            if site not in sys.path:
                sys.path.append(site)
            import tiktoken
            from tiktoken_ext.openai_public import o200k_base
            def ranks(*args, **kwargs):
                return {base64.b64decode(k): int(v) for k, v in
                        (line.split() for line in raw.splitlines() if line)}
            # Keep the installed regex & special tokens, supply only verified local ranks.
            fn = types.FunctionType(o200k_base.__code__, {
                "load_tiktoken_bpe": ranks,
                "ENDOFTEXT": "<|endoftext|>", "ENDOFPROMPT": "<|endofprompt|>",
            })
            return tiktoken.Encoding(**fn()).encode_ordinary
        except Exception:
            continue
    return None


def _config():
    src = ff.checked_path(CONFIG, Path.cwd())
    raw = src.read_bytes()
    specs = json.loads(raw.decode("utf-8-sig"))["projects"]
    roots = {}
    for spec in specs:
        root = ff.local_path(spec["root"], src.parent)
        roots[spec.get("name") or root.name] = root
    if not specs or len(roots) != len(specs):
        raise ValueError("Unexpected project list")
    return specs, roots, hashlib.sha256(raw + FINDER.read_bytes()).hexdigest()


@contextmanager
def _db(state):
    base = ff.checked_path(state, Path.cwd())
    if any(base.is_relative_to(r) for r in _config()[1].values()):
        raise ValueError("State must be outside source projects")
    base.mkdir(parents=True, exist_ok=True)
    file = ff.checked_path(base / "lookup-private.sqlite3", base)
    if file.exists() and (file.stat().st_nlink != 1 or not file.is_file()):
        raise ValueError("Unexpected state file")
    new = not file.exists()
    db = sqlite3.connect(str(file), timeout=10)
    try:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("pragma application_id").fetchone()[0] != APP_ID:
            if not new:
                raise ValueError("Foreign database")
            db.execute("pragma application_id=%d" % APP_ID)
        db.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS events(t TEXT,k TEXT,a INTEGER,b INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS checks(t TEXT,report TEXT)")
        yield db
        db.commit()
    finally:
        db.close()


def _read(db, key):
    row = db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def _save(db, key, obj):
    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, _json(obj)))


def _stats(db):
    manual = dict(found=0, missing=0, fallback=0)
    auto = dict(hit=0, fallback=0, miss=0)
    for k, count in db.execute("SELECT k,count(*) FROM events GROUP BY k"):
        if k.startswith("auto:"):
            auto[k[5:]] = count
        elif k in manual:
            manual[k] = count
    pairs, a, b = db.execute("SELECT count(a),sum(a),sum(b) FROM events WHERE k IN ('found','fallback','missing')").fetchone()
    manual.update(pairs=pairs, a_tokens=a, b_tokens=b)
    pairs, a, b = db.execute("SELECT count(a),sum(a),sum(b) FROM events WHERE k LIKE 'auto:%'").fetchone()
    payloads = dict(pairs=pairs, a_tokens=a, b_tokens=b)
    checks, failures = db.execute("SELECT COUNT(*),sum(CASE WHEN report LIKE '%\"ok\":false%' THEN 1 ELSE 0 END) FROM checks").fetchone()
    return dict(feedback=manual, automatic=auto, query_text_size=payloads, checks=checks, failed_checks=failures or 0)


def status(state):
    with _db(state) as db:
        report = _read(db, "report") or {"ok": False, "reason": "not_initialized"}
        return dict(report, **_stats(db))


def feedback(state, result, a_tokens=None, b_tokens=None):
    """Human-verified outcome; include a pair only for matched whole-turn usage."""
    if result not in ("found", "missing", "fallback"):
        raise ValueError("Unknown feedback")
    if (a_tokens, b_tokens) != (None, None):
        if not all(type(n) is int and 0 < n < 10**12 for n in (a_tokens, b_tokens)):
            raise ValueError("Supply both measured counts or neither")
    with _db(state) as db:
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (_now(), result, a_tokens, b_tokens))
        return _stats(db)


def _stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if ff.blocked(path):
        raise ValueError("Blocked file")
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, stat.S_IFMT(info.st_mode)]


def _entries(specs, roots):
    result = []
    for spec, root in zip(specs, roots.values()):
        root = ff.checked_path(root, Path.cwd())
        for rel in spec.get("entries", ff.ENTRY):
            page = ff.local_path(rel, root)
            if not ff.within(root, page):
                raise ValueError("Invalid entry")
            result.append(_stamp(page))
    return result


def _signature(row, roots):
    root = ff.checked_path(roots[row["project"]], CONFIG.parent)
    path = ff.local_path(row["path"], root)
    if path != Path(row["absolute"]) or not ff.within(root, path):
        raise ValueError("Out-of-scope result")
    return _stamp(path)


def _verified(row, roots):
    try:
        stamp = _signature(row, roots)
        if row["kind"] == "missing" or not stamp or row.get("stamp", stamp) != stamp:
            return False
        if row["dir"]:
            return stamp[-1] == stat.S_IFDIR
        if stamp[-1] != stat.S_IFREG or stamp[3] != row["size"]:
            return False
        # Verify the file is readable without copying its content into the index.
        with Path(row["absolute"]).open("rb") as stream:
            stream.read(1)
        return stamp == _signature(row, roots)
    except (OSError, KeyError, ValueError):
        return False


def _public(row):
    return {k: row[k] for k in ("project", "kind", "label", "path", "absolute")}


def _brief(hits, why=None):
    out = {"status": "fallback" if why else "hit", "matches": [
        {k: row[k] for k in ("project", "kind", "label", "absolute")} for row in hits[:2]]}
    if len(hits) > 2:
        out["more"] = True
    if why:
        out["reason"] = why
    return out


def _payloads(data, roots, hits, result):
    full = dict(projects=len(roots), files=len(data["items"]), truncated=data["truncated"],
                matches=[_public(r) for r in hits])
    a = (json.dumps(full, ensure_ascii=False, indent=2) + "\n").replace("\n", os.linesep)
    return a, _json(result) + os.linesep


def _benchmark(data, roots, enc):
    results = []
    cases = CASES
    if cases is None:
        cases = []
        for spec in _config()[0]:
            name = spec.get("name") or Path(spec["root"]).name
            for check in spec.get("checks", []):
                cases.append((check["query"], name, check["path"], check.get("kind", "current")))
    for q, title, path, kind in cases:
        if title not in roots:
            continue
        hits = ff.search(data, q, 5)
        ok = bool(hits and (hits[0]["project"], hits[0]["path"], hits[0]["kind"]) ==
                  (title, path, kind) and all(_verified(r, roots) for r in hits[:2]))
        item = dict(query=q, passed=ok)
        if ok:
            a, b = _payloads(data, roots, hits, _brief(hits))
            item.update(a_bytes=len(a.encode()), b_bytes=len(b.encode()),
                        a_tokens=len(enc(a)) if enc else None,
                        b_tokens=len(enc(b)) if enc else None)
        results.append(item)
    return results


def _key(row):
    return row["project"], row["path"]


def refresh(state):
    """Build off to the side; on an incomplete scan or failed probe keep the last good index."""
    try:
        specs, roots, signature = _config()
        before = _entries(specs, roots)
        data = ff.catalogue(specs, CONFIG.parent)
        if data["truncated"]:
            raise ValueError("partial_scan")
        for row in data["items"]:
            if row["kind"] != "missing":
                row["stamp"] = _signature(row, roots)
                if not row["stamp"]:
                    raise ValueError("changed_file")
            row.pop("href", None)
            row.pop("folder", None)
        enc = _encoder(state)
        results = _benchmark(data, roots, enc)
        if before != _entries(specs, roots) or _config()[2] != signature:
            raise ValueError("changed_scope")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        with _db(state) as db:
            report = _read(db, "report")
            report.update(ok=False, checked_at=_now(), reason="refresh_failed_" + type(exc).__name__,
                          using_previous=bool(_read(db, "index")))
            _save(db, "report", report)
            db.execute("INSERT INTO checks VALUES(?,?)", (report['checked_at'], _json(report)))
            return dict(report, **_stats(db))
    data.update(entries=before, signature=signature, probes=results)
    passed = [r for r in results if r["passed"]]
    missing = {_key(r) for r in data["items"] if r["kind"] == "missing"}
    with _db(state) as db:
        prior = _read(db, "index")
        old = {r["query"] for r in prior.get("probes", []) if r["passed"]}
        new = {r["query"] for r in passed}
        previous_missing = {_key(r) for r in prior.get("items", []) if r["kind"] == "missing"}
        existing = {_key(r) for r in data["items"] if r["kind"] != "missing"}
        missing_items = [dict(project=t, path=p, new=bool(prior and (t,p) not in previous_missing))
                         for t,p in sorted(missing)]
        report = dict(ok=len(results) == len(passed) and not (old-new), checked_at=_now(),
                      projects=len(roots), files=len(data["items"]), tested=len(results),
                      passed=len(passed), regressions=len(old-new),
                      missing_entries=len(missing), new_missing=len(missing-previous_missing) if prior else 0,
                      missing_items=missing_items, recovered_entries=len(previous_missing & existing),
                      encoding="o200k_base" if enc else None, cases=results)
        for k in ("a_bytes", "b_bytes", "a_tokens", "b_tokens"):
            report[k] = sum(r[k] for r in passed) if passed and (enc or not k.endswith("_tokens")) else None
        if report["ok"]:
            if prior:
                _save(db, "previous", prior)
            _save(db, "index", data)
        else:
            report.update(reason="fixed_probe_failed", using_previous=bool(prior))
        _save(db, "report", report)
        db.execute("INSERT INTO checks VALUES(?,?)", (report["checked_at"], _json(report)))
        return dict(report, **_stats(db))


def find(state, query):
    """Return two ranked choices, or re-run the original finder when live checks fail."""
    reason = "index_unavailable"
    sample = None
    try:
        specs, roots, signature = _config()
        with _db(state) as db:
            data = _read(db, "index")
            healthy = _read(db, "report").get("ok")
        if healthy and data.get("signature") == signature and data.get("entries") == _entries(specs, roots):
            hits = ff.search(data, query, 5)
            if hits and all(_verified(r, roots) for r in hits[:2]):
                reason = None
                sample = (data, roots, hits)
            else:
                reason = "outdated" if hits else "no_match"
        if reason:
            live = ff.catalogue(specs, CONFIG.parent)
            original = ff.search(live, query, 5)
            hits = [r for r in original if _verified(r, roots)]
            if live["truncated"]:
                reason = "partial_scan"
            else:
                sample = (live, roots, original)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        hits, reason = [], "scope_or_file_unavailable"
    result = _brief(hits, reason)
    lengths = (None, None)
    if sample is not None:
        try:
            enc = _encoder(state)
            if enc:
                lengths = tuple(len(enc(t)) for t in _payloads(*sample, result))
        except Exception:
            pass  # An unavailable optional counter must never prevent a lookup.
    with _db(state) as db:
        outcome = "miss" if not hits else result["status"]
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (_now(), "auto:"+outcome, *lengths))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=CONFIG.parent / "state/lookup")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("refresh")
    commands.add_parser("status")
    commands.add_parser("find").add_argument("query")
    record = commands.add_parser("feedback")
    record.add_argument("result", choices=("found", "missing", "fallback"))
    record.add_argument("--a-tokens", type=int)
    record.add_argument("--b-tokens", type=int)
    args = parser.parse_args()
    try:
        if args.cmd == "feedback":
            data = feedback(args.state, args.result, args.a_tokens, args.b_tokens)
        elif args.cmd == "find":
            data = find(args.state, args.query)
        else:
            data = (status if args.cmd == "status" else refresh)(args.state)
    except (sqlite3.Error, OSError, ValueError, KeyError) as exc:
        print(_json(dict(ok=False, reason=type(exc).__name__)))
        return 2
    print(_json(data))
    return 0 if data.get("ok", True) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
