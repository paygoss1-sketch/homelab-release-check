#!/usr/bin/env python3
"""Read-only release evidence checker for staged application trees."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import sys

VERSION = "0.1.0"
HEX = re.compile(r"[0-9a-f]{64}")
UTC = dt.timezone.utc


class CheckError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckError(message)


def canonical(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def path_key(s):
    require(isinstance(s, str) and s and "\\" not in s and "\x00" not in s,
            "invalid relative path")
    p = PurePosixPath(s)
    require(not p.is_absolute() and p.as_posix() == s and
            all(x not in ("", ".", "..") for x in s.split("/")),
            "invalid relative path")
    return s


def regular_digest(p):
    # The input trees must be static and operator-controlled. NOFOLLOW protects
    # the final directory entry. We also detect ordinary concurrent changes.
    before = p.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
            "unsupported file (not regular or has hard links): " + str(p))
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(p, flags)
    with os.fdopen(fd, "rb") as f:
        start = os.fstat(f.fileno())
        require((start.st_dev, start.st_ino) == (before.st_dev, before.st_ino) and
                stat.S_ISREG(start.st_mode), "file changed while opening")
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
        end = os.fstat(f.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_mode")
    after = p.lstat()
    require(all(getattr(before, k) == getattr(start, k) == getattr(end, k) ==
                getattr(after, k) for k in fields), "file changed during hashing")
    return {"size": end.st_size, "sha256": h.hexdigest()}


def inventory(root):
    root = Path(root)
    require(root.is_dir() and not root.is_symlink(), "root must be a real directory")
    result = {}
    root_dev = root.stat().st_dev

    def visit(directory):
        before = directory.lstat()
        require(stat.S_ISDIR(before.st_mode) and not directory.is_symlink()
                and before.st_dev == root_dev, "unsupported directory or nested mount")
        for p in sorted(directory.iterdir(), key=lambda x: x.name):
            rel = path_key(p.relative_to(root).as_posix())
            s = p.lstat()
            require(s.st_dev == root_dev, "nested mount or cross-device entry")
            if stat.S_ISDIR(s.st_mode):
                visit(p)
            else:
                result[rel] = regular_digest(p)
        after = directory.lstat()
        require((before.st_ino, before.st_mtime_ns, before.st_ctime_ns) ==
                (after.st_ino, after.st_mtime_ns, after.st_ctime_ns),
                "directory changed during hashing")
    visit(root)
    require(result, "empty tree is not evidence")
    return result


def same(label, actual, expected):
    missing = sorted(expected.keys() - actual.keys())
    extra = sorted(actual.keys() - expected.keys())
    changed = sorted(k for k in actual.keys() & expected.keys() if actual[k] != expected[k])
    require(not (missing or extra or changed),
            f"{label} mismatch: missing={len(missing)}, extra={len(extra)}, changed={len(changed)}")


def changed_paths(a, b):
    return sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))


def source_in_backup(backup_manifest):
    return {k[len("source/"):]: v for k, v in backup_manifest.items()
            if k.startswith("source/")}


def check_sqlite(root, paths, manifest):
    results = []
    for rel in paths:
        path_key(rel)
        require(rel in manifest, "declared database does not exist in backup")
        # A copied live WAL database can look internally valid while losing commits.
        # Require a closed, consolidated backup produced by SQLite backup tooling.
        require(not any(rel + x in manifest for x in ("-wal", "-shm", "-journal")),
                "SQLite sidecar found; use a consolidated backup")
        p = Path(root) / rel
        uri = p.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
        try:
            with sqlite3.connect(uri, uri=True) as db:
                db.execute("PRAGMA query_only=ON")
                rows = db.execute("PRAGMA quick_check").fetchall()
        except sqlite3.Error as e:
            raise CheckError("SQLite validation failed") from e
        require(rows == [("ok",)], "SQLite quick_check did not pass")
        results.append(rel)
    return results


def validate_manifest(m):
    require(isinstance(m, dict) and m, "invalid manifest")
    for p, f in m.items():
        path_key(p)
        require(isinstance(f, dict) and set(f) == {"size", "sha256"} and
                type(f["size"]) is int and f["size"] >= 0 and
                isinstance(f["sha256"], str) and HEX.fullmatch(f["sha256"]),
                "invalid manifest entry")


def validate_plan(plan, max_age_minutes):
    require(isinstance(plan, dict) and set(plan) ==
            {"schema", "created_utc", "baseline", "candidate", "backup",
             "allowed_changes", "sqlite", "no_sqlite"},
            "invalid plan fields")
    require(type(plan["schema"]) is int and plan["schema"] == 1, "unsupported schema")
    require(type(max_age_minutes) is int and max_age_minutes > 0, "invalid max age")
    created = dt.datetime.fromisoformat(plan["created_utc"])
    require(created.tzinfo is not None, "missing timestamp timezone")
    age = (dt.datetime.now(UTC) - created).total_seconds()
    require(0 <= age <= max_age_minutes * 60, "plan is expired or dated in the future")
    for k in ("baseline", "candidate", "backup"):
        validate_manifest(plan[k])
    for key in ("allowed_changes", "sqlite"):
        paths = plan[key]
        require(isinstance(paths, list) and all(isinstance(x, str) for x in paths)
                and len(set(paths)) == len(paths), "invalid or duplicate path list")
        for p in paths:
            path_key(p)
    require(type(plan["no_sqlite"]) is bool and
            (bool(plan["sqlite"]) != plan["no_sqlite"]),
            "declare databases or explicitly use --no-sqlite")
    require(plan["allowed_changes"] and
            sorted(plan["allowed_changes"]) == changed_paths(plan["baseline"], plan["candidate"]),
            "candidate differs from approved change list")
    same("source in backup", source_in_backup(plan["backup"]), plan["baseline"])


def roots_distinct(roots):
    resolved = [Path(p).resolve(strict=True) for p in roots]
    for i, p in enumerate(resolved):
        for q in resolved[i + 1:]:
            require(p != q and p not in q.parents and q not in p.parents,
                    "input roots must be separate, non-nested directories")


def make_plan(a):
    roots_distinct([a.baseline, a.candidate, a.backup])
    baseline, candidate, backup = map(inventory, (a.baseline, a.candidate, a.backup))
    plan = {"schema": 1, "created_utc": dt.datetime.now(UTC).isoformat(),
            "baseline": baseline, "candidate": candidate, "backup": backup,
            "allowed_changes": sorted(a.allow_change),
            "sqlite": sorted(a.sqlite or []), "no_sqlite": a.no_sqlite}
    validate_plan(plan, 1)
    check_sqlite(a.backup, plan["sqlite"], backup)
    # Refresh the inventory to detect ordinary changes during SQLite checks.
    same("backup", inventory(a.backup), backup)
    data = canonical(plan)
    out = Path(a.output).resolve()
    for root in (a.baseline, a.candidate, a.backup):
        require(out != Path(root).resolve() and Path(root).resolve() not in out.parents,
                "plan output must not be inside an input tree")
    # Exclusive creation; never overwrites an existing release plan.
    fd = os.open(a.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    return {"status": "SEALED", "plan_sha256": digest(data),
            "changes": len(plan["allowed_changes"]), "backup_files": len(backup)}


def verify(a):
    roots_distinct([a.baseline, a.candidate, a.backup, a.rehearsal])
    require(HEX.fullmatch(a.plan_sha256), "invalid trusted plan hash")
    data = Path(a.plan).read_bytes()
    require(digest(data) == a.plan_sha256, "plan SHA-256 does not match trusted reference")
    plan = json.loads(data)
    validate_plan(plan, a.max_age_minutes)
    for label, root, expected in (("current source", a.baseline, plan["baseline"]),
                                   ("candidate", a.candidate, plan["candidate"]),
                                   ("backup", a.backup, plan["backup"]),
                                   ("restore rehearsal", a.rehearsal, plan["backup"])):
        same(label, inventory(root), expected)
    for root in (a.backup, a.rehearsal):
        check_sqlite(root, plan["sqlite"], plan["backup"])
        same("backup or rehearsal after SQLite validation", inventory(root), plan["backup"])
    return {"status": "PASS", "version": VERSION, "plan_sha256": a.plan_sha256,
            "checked_utc": dt.datetime.now(UTC).isoformat(),
            "baseline_files": len(plan["baseline"]),
            "candidate_files": len(plan["candidate"]),
            "backup_files": len(plan["backup"]),
            "rehearsal_files": len(plan["backup"]),
            "sqlite_databases_per_copy": len(plan["sqlite"]),
            "changes": len(plan["allowed_changes"]),
            "scope": "staged file and SQLite evidence only; not deployment authorization"}


def cli(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="action", required=True)
    for command in ("seal", "check"):
        s = sub.add_parser(command)
        for arg in ("baseline", "candidate", "backup"):
            s.add_argument("--" + arg, required=True)
        if command == "seal":
            s.add_argument("--output", required=True)
            s.add_argument("--allow-change", action="append", required=True)
            group = s.add_mutually_exclusive_group(required=True)
            group.add_argument("--sqlite", action="append")
            group.add_argument("--no-sqlite", action="store_true")
        else:
            s.add_argument("--rehearsal", required=True)
            s.add_argument("--plan", required=True)
            s.add_argument("--plan-sha256", required=True)
            s.add_argument("--max-age-minutes", type=int, default=1440)
    a = p.parse_args(argv)
    try:
        result = make_plan(a) if a.action == "seal" else verify(a)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (CheckError, OSError, ValueError, TypeError, KeyError) as e:
        print(json.dumps({"status": "BLOCK", "reason": str(e)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(cli())
