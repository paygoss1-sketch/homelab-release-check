import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "release_check.py"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        for name in ("live", "candidate", "backup"):
            (self.d / name).mkdir()
        (self.d/"live/app.py").write_text("v1")
        (self.d/"candidate/app.py").write_text("v2")
        (self.d/"live/keep.txt").write_text("unchanged")
        (self.d/"candidate/keep.txt").write_text("unchanged")
        shutil.copytree(self.d/"live", self.d/"backup/source")
        with sqlite3.connect(self.d/"backup/example.sqlite") as db:
            db.execute("CREATE TABLE example(x TEXT)")
            db.execute("INSERT INTO example VALUES ('demo')")
        shutil.copytree(self.d/"backup", self.d/"rehearsal")
        self.plan = self.d/"plan.json"
        self.common = ["--baseline", str(self.d/"live"), "--candidate",
                       str(self.d/"candidate"), "--backup", str(self.d/"backup")]

    def run_cli(self, command, *args, expected=0, common=None):
        p = subprocess.run([sys.executable, str(SCRIPT), command,
                           *(self.common if common is None else common), *args],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, expected, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def seal(self, *args, expected=0):
        result = self.run_cli("seal", "--output", str(self.plan),
                              *(args or ("--allow-change", "app.py", "--sqlite", "example.sqlite")),
                              expected=expected)
        if expected == 0:
            self.sha = result["plan_sha256"]
            self.assertEqual(result["status"], "SEALED")
        return result

    def check(self, *args, expected=0):
        return self.run_cli("check", "--rehearsal", str(self.d/"rehearsal"),
                            "--plan", str(self.plan), "--plan-sha256", self.sha,
                            *args, expected=expected)

    def test_valid(self):
        self.seal()
        before = {p: p.read_bytes() for p in (self.d/"backup").rglob("*") if p.is_file()}
        with self.subTest("successful check"):
            result = self.check()
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(result["sqlite_databases_per_copy"], 1)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual(set(before), {p for p in (self.d/"backup").rglob("*") if p.is_file()})

    def test_baseline_changed(self):
        self.seal()
        (self.d/"live/app.py").write_text("modified")
        self.assertIn("current source mismatch", self.check(expected=2)["reason"])

    def test_candidate_changed(self):
        self.seal()
        (self.d/"candidate/app.py").write_text("modified")
        self.assertIn("candidate mismatch", self.check(expected=2)["reason"])

    def test_backup_changed(self):
        self.seal()
        (self.d/"backup/example.sqlite").write_bytes(b"bad")
        self.assertIn("backup mismatch", self.check(expected=2)["reason"])

    def test_rehearsal_changed(self):
        self.seal()
        (self.d/"rehearsal/source/app.py").write_text("modified")
        self.assertIn("restore rehearsal mismatch", self.check(expected=2)["reason"])

    def test_rehearsal_missing(self):
        self.seal()
        (self.d/"rehearsal/source/app.py").unlink()
        self.assertIn("missing=1", self.check(expected=2)["reason"])

    def test_extra_file(self):
        self.seal()
        (self.d/"candidate/unknown").write_text("unexpected")
        self.assertIn("extra=1", self.check(expected=2)["reason"])

    def test_change_list_rejects_unapproved(self):
        (self.d/"candidate/keep.txt").write_text("modified")
        self.assertIn("approved change", self.seal(expected=2)["reason"])

    def test_added_removed_source_paths(self):
        (self.d/"candidate/keep.txt").unlink()
        (self.d/"candidate/added.txt").write_text("new")
        self.seal("--allow-change", "app.py", "--allow-change", "keep.txt",
                  "--allow-change", "added.txt", "--sqlite", "example.sqlite")
        self.assertEqual(self.check()["changes"],3)

    def test_backup_does_not_match_baseline(self):
        (self.d/"backup/source/app.py").write_text("not baseline")
        self.assertIn("source in backup mismatch", self.seal(expected=2)["reason"])

    def test_plan_changed(self):
        self.seal()
        self.plan.write_bytes(self.plan.read_bytes()+b" ")
        self.assertIn("SHA-256", self.check(expected=2)["reason"])

    def test_expired_plan(self):
        self.seal()
        plan = json.loads(self.plan.read_text())
        plan["created_utc"] = (dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=2)).isoformat()
        body = json.dumps(plan).encode()
        self.plan.write_bytes(body)
        self.sha = hashlib.sha256(body).hexdigest()
        self.assertIn("expired", self.check(expected=2)["reason"])

    def test_future_plan(self):
        self.seal()
        plan = json.loads(self.plan.read_text())
        plan["created_utc"] = (dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=2)).isoformat()
        body = json.dumps(plan).encode()
        self.plan.write_bytes(body)
        self.sha = hashlib.sha256(body).hexdigest()
        self.assertIn("future", self.check(expected=2)["reason"])

    def test_symlink(self):
        (self.d/"candidate/escape").symlink_to(self.d/"live/app.py")
        self.assertIn("unsupported file", self.seal(expected=2)["reason"])

    def test_directory_symlink(self):
        (self.d/"candidate/escape").symlink_to(self.d/"live", target_is_directory=True)
        self.assertIn("unsupported file", self.seal(expected=2)["reason"])

    def test_hardlink(self):
        os.link(self.d/"live/app.py", self.d/"candidate/link")
        self.assertIn("hard links", self.seal(expected=2)["reason"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX only")
    def test_fifo_rejected(self):
        os.mkfifo(self.d/"candidate/fifo")
        self.assertIn("unsupported file", self.seal(expected=2)["reason"])

    def test_bad_sqlite(self):
        (self.d/"backup/example.sqlite").write_bytes(b"not sqlite database")
        self.assertIn("SQLite", self.seal(expected=2)["reason"])

    def test_sqlite_wal_sidecar(self):
        (self.d/"backup/example.sqlite-wal").write_bytes(b"not consolidated")
        self.assertIn("sidecar", self.seal(expected=2)["reason"])

    def test_sqlite_missing(self):
        self.assertIn("does not exist", self.seal("--allow-change", "app.py",
                     "--sqlite", "missing.sqlite",expected=2)["reason"])

    def test_no_sqlite(self):
        (self.d/"backup/example.sqlite").unlink()
        (self.d/"rehearsal/example.sqlite").unlink()
        self.seal("--allow-change", "app.py", "--no-sqlite")
        self.assertEqual(self.check()["sqlite_databases_per_copy"],0)

    def test_cannot_reuse_same_root_as_rehearsal(self):
        self.seal()
        self.assertIn("non-nested", self.check("--rehearsal", str(self.d/"backup"),
                                                expected=2)["reason"])

    def test_plan_output_never_overwrites(self):
        self.seal()
        old = self.plan.read_bytes()
        self.seal(expected=2)
        self.assertEqual(old, self.plan.read_bytes())

    def test_path_traversal_rejected(self):
        self.assertIn("invalid relative path", self.seal("--allow-change", "../bad",
                      "--sqlite", "example.sqlite",expected=2)["reason"])


if __name__ == "__main__":
    unittest.main()
