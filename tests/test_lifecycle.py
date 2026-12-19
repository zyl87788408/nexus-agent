"""Install, upgrade and uninstall must be real and reversible.

These run the actual scripts and the actual CLI in a throwaway directory, so a
regression here would be caught rather than discovered by a user.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nexus import __version__ as CURRENT_VERSION

REPO = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="these exercise the POSIX install.sh/uninstall.sh scripts",
)


def _run(argv, *, env, cwd=None):
    return subprocess.run(argv, capture_output=True, text=True, env=env,
                          cwd=str(cwd or REPO), timeout=300)


@pytest.fixture
def install_env(tmp_path):
    env = dict(os.environ)
    env.update({
        "NEXUS_PREFIX": str(tmp_path / "prefix"),
        "NEXUS_BIN_DIR": str(tmp_path / "bin"),
        "NEXUS_HOME": str(tmp_path / "data"),
    })
    env.pop("PYTHONPATH", None)
    return env


def test_install_then_uninstall_keeps_the_data(install_env, tmp_path):
    inst = _run(["bash", "install.sh"], env=install_env)
    assert inst.returncode == 0, inst.stderr[-800:]

    nexus = tmp_path / "bin" / "nexus"
    assert nexus.exists(), "the command was not linked into place"
    doctor = _run([str(nexus), "doctor"], env=install_env)
    # A clean machine may not have Ollama yet. Doctor must still prove that the
    # installed command itself runs and reports the missing engine honestly.
    assert doctor.returncode in (0, 1), doctor.stderr[-500:]
    assert "version      :" in doctor.stdout
    assert "Traceback" not in doctor.stderr
    assert "version" in doctor.stdout

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "keep-me.txt").write_text("important")

    out = _run(["bash", "uninstall.sh"], env=install_env)
    assert out.returncode == 0, out.stderr[-500:]
    assert not nexus.exists(), "the command link survived the uninstall"
    assert (data / "keep-me.txt").exists(), "user data was deleted too"


def test_uninstall_purge_removes_the_data(install_env, tmp_path):
    _run(["bash", "install.sh"], env=install_env)
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "keep-me.txt").write_text("important")

    out = _run(["bash", "uninstall.sh", "--purge"], env=install_env)
    assert out.returncode == 0, out.stderr[-500:]
    assert not data.exists(), "--purge did not remove the data directory"


def test_uninstall_dry_run_touches_nothing(install_env, tmp_path):
    _run(["bash", "install.sh"], env=install_env)
    nexus = tmp_path / "bin" / "nexus"

    out = _run(["bash", "uninstall.sh", "--dry-run"], env=install_env)
    assert out.returncode == 0
    assert "would" in out.stdout
    assert nexus.exists()
    assert (tmp_path / "prefix").exists()


def test_uninstall_refuses_an_unknown_option(install_env):
    out = _run(["bash", "uninstall.sh", "--nonsense"], env=install_env)
    assert out.returncode == 2
    assert "unknown option" in out.stderr


def test_upgrade_replaces_the_tree_and_keeps_data(tmp_path):
    source = REPO
    install = tmp_path / "install"
    install.mkdir()
    shutil.copytree(source / "nexus", install / "nexus",
                    ignore=shutil.ignore_patterns("__pycache__"))
    data = tmp_path / "data"
    data.mkdir()
    (data / "memory.db").write_text("precious")

    newer = tmp_path / "newer"
    shutil.copytree(source / "nexus", newer / "nexus",
                    ignore=shutil.ignore_patterns("__pycache__"))
    init = newer / "nexus" / "__init__.py"
    init.write_text(init.read_text().replace(
        f'"{CURRENT_VERSION}"', '"9.9.9"'))

    env = dict(os.environ)
    env["NEXUS_HOME"] = str(data)
    env["PYTHONPATH"] = str(install)
    env.pop("PYTHONSTARTUP", None)

    out = _run([sys.executable, "-m", "nexus", "upgrade", str(newer)],
               env=env, cwd=tmp_path)
    assert out.returncode == 0, out.stderr[-800:]
    assert "9.9.9" in out.stdout

    probe = _run([sys.executable, "-c",
                  "import nexus; print(nexus.__version__)"],
                 env=env, cwd=tmp_path)
    assert probe.stdout.strip() == "9.9.9"
    assert (data / "memory.db").exists()


def test_a_broken_upgrade_restores_the_previous_version(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    shutil.copytree(REPO / "nexus", install / "nexus",
                    ignore=shutil.ignore_patterns("__pycache__"))

    broken = tmp_path / "broken"
    shutil.copytree(REPO / "nexus", broken / "nexus",
                    ignore=shutil.ignore_patterns("__pycache__"))
    with (broken / "nexus" / "__init__.py").open("a") as handle:
        handle.write("\nthis is not python(\n")

    env = dict(os.environ)
    env["NEXUS_HOME"] = str(tmp_path / "data")
    env["PYTHONPATH"] = str(install)

    out = _run([sys.executable, "-m", "nexus", "upgrade", str(broken)],
               env=env, cwd=tmp_path)
    assert out.returncode == 1
    assert "restored" in out.stderr
    # The reason is one actionable line, not a pasted traceback.
    reason = [ln for ln in out.stderr.splitlines() if ln.startswith("error:")]
    assert len(reason) == 1 and len(reason[0].splitlines()) == 1
    assert "Traceback" not in reason[0]

    probe = _run([sys.executable, "-c", "import nexus; print('ok')"],
                 env=env, cwd=tmp_path)
    assert probe.returncode == 0, "the install no longer imports"
