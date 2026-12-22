#!/usr/bin/python3
"""Build and verify a reproducible per-user release archive for Gnopilot (plan 7.1)."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gnopilot.doctor import VERSION
from gnopilot import installer


def ship_paths():
    files = list(installer.modules(ROOT))
    files.append("setup")
    files.extend(("LICENSE", "README.md", "docs/RECOVERY.md", "Makefile"))
    for folder in ("extension", "skills", "packaging"):
        base = ROOT / folder
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if path.is_file():
                    files.append(str(path.relative_to(ROOT)))
    return sorted(set(files))


def build_archive(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"gnopilot-{VERSION}"
    archive = out_dir / f"{stem}.tar.gz"
    with tarfile.open(archive, "w:gz", compresslevel=9) as tar:
        for rel in ship_paths():
            src = ROOT / rel
            info = tar.gettarinfo(src, arcname=f"{stem}/{rel}")
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = 0
            info.mode = 0o755 if rel in ("setup", "launcher.py") else 0o644
            with src.open("rb") as fh:
                tar.addfile(info, fh)
    digest = sha256(archive.read_bytes()).hexdigest()
    sums = out_dir / "SHA256SUMS"
    sums.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return archive, sums, digest


def verify_archive(archive: Path, sums: Path):
    """Extract outside the checkout into a disposable HOME and run install/upgrade/rollback/uninstall."""
    expected_digest, _, name = sums.read_text(encoding="utf-8").strip().partition("  ")
    assert name == archive.name and sha256(archive.read_bytes()).hexdigest() == expected_digest
    with tempfile.TemporaryDirectory(prefix="gnopilot-release-verify-") as tmp:
        tmp_path = Path(tmp)
        extracted = tmp_path / "extract"
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(extracted, filter="data")
        pkg = extracted / f"gnopilot-{VERSION}"
        home = tmp_path / "home"
        home.mkdir()
        env = dict(
            HOME=str(home),
            XDG_DATA_HOME=str(home / "data"),
            XDG_CONFIG_HOME=str(home / "config"),
            XDG_STATE_HOME=str(home / "state"),
            GSETTINGS_BACKEND="memory",
            DBUS_SESSION_BUS_ADDRESS=f"unix:path={home}/absent",
            LANG="C.UTF-8",
            PATH="/usr/bin:/bin",
        )

        def run(*args):
            res = subprocess.run([sys.executable, *args], cwd=pkg, env=env,
                                 capture_output=True, text=True, timeout=20)
            assert res.returncode == 0, f"{args} failed:\n{res.stdout}\n{res.stderr}"
            return res.stdout

        # 1. Clean install + doctor + run staged binary outside source tree.
        run(str(pkg / "setup"), "--no-key", "--extension", "--autostart")
        doc = json.loads(run(str(pkg / "setup"), "--doctor"))
        assert not doc["checks"] and doc["launcher"] == VERSION, doc
        installed = home / "data/gnopilot/launcher.py"
        assert "--background" in run(str(installed), "--help")
        # 2. Simulate upgrade from an edited/newer source tree, then roll back cleanly.
        upgraded = tmp_path / "upgrade-src"
        subprocess.run(["cp", "-a", str(pkg), str(upgraded)], check=True)
        (upgraded / "gnopilot/release_note_marker.py").write_text("MARKER = 2\n")
        old_target = (home / "data/gnopilot/current").resolve()
        run(str(upgraded / "setup"), "--no-key")
        assert (home / "data/gnopilot/current").resolve() != old_target
        assert (home / "data/gnopilot/current/gnopilot/release_note_marker.py").is_file()
        run(str(pkg / "setup"), "--rollback")
        assert (home / "data/gnopilot/current").resolve() == old_target
        # 3. Uninstall cleanly.
        run(str(pkg / "setup"), "--uninstall")
        assert not (home / "data/gnopilot/current").exists()
        assert not (home / "data/applications/io.github.Gnopilot.desktop").exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".test/dist")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    archive, sums, digest = build_archive(args.out)
    print(f"Built {archive} ({archive.stat().st_size:,} bytes) sha256={digest}")
    if args.verify:
        verify_archive(archive, sums)
        print("Clean-room archive verification (checksum -> install -> doctor -> upgrade -> rollback -> uninstall) passed!")
