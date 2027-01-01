"""Non-destructive demonstration using synthetic files and a synthetic database."""
from pathlib import Path
import tempfile
import shutil
import sqlite3
import subprocess
import sys
import json

script = Path(__file__).with_name("release_check.py").resolve()
with tempfile.TemporaryDirectory(prefix="releaseproof-demo-") as directory:
    d = Path(directory)
    for name in ("live", "candidate", "backup"):
        (d / name).mkdir()
    (d / "live/app.py").write_text("print('version 1')\n")
    (d / "candidate/app.py").write_text("print('version 2')\n")
    shutil.copytree(d / "live", d / "backup/source")
    with sqlite3.connect(d / "backup/example.sqlite") as db:
        db.execute("CREATE TABLE example(id INTEGER PRIMARY KEY, label TEXT)")
        db.execute("INSERT INTO example(label) VALUES ('synthetic record')")
    shutil.copytree(d / "backup", d / "rehearsal")
    common = ["--baseline", str(d/"live"), "--candidate", str(d/"candidate"),
              "--backup", str(d/"backup")]
    sealed = subprocess.run([sys.executable, str(script), "seal", *common,
                         "--allow-change", "app.py", "--sqlite", "example.sqlite",
                         "--output", str(d/"plan.json")], check=True, capture_output=True, text=True)
    print(sealed.stdout.strip())
    sha = json.loads(sealed.stdout)["plan_sha256"]
    check = [sys.executable, str(script), "check", *common,
              "--plan", str(d/"plan.json"), "--plan-sha256", sha,
              "--rehearsal", str(d/"rehearsal")]
    subprocess.run(check, check=True)
    (d/"rehearsal/source/app.py").write_text("corrupted\n")
    failure = subprocess.run(check)
    assert failure.returncode == 2, "corrupted rehearsal must be blocked"
    print("DEMO PASS: verified staged release; rejected corrupted rehearsal.")
