import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from rwrmap.cli.main import build_parser, main  # noqa: E402


def test_五个子命令都在():
    parser = build_parser()
    actions = [a for a in parser._actions if a.dest == "command"]
    assert set(actions[0].choices) == {"check", "preview", "bake", "new", "batch"}


def test_packages选项可重复且三选二都有():
    """check 与 preview 都要能补包根目录——preview 的状态栏也会跑校验。"""
    parser = build_parser()
    for command in ("check", "preview"):
        args = parser.parse_args([command, "m", "--packages", "a", "--packages", "b"])
        assert args.packages == ["a", "b"]


def test_未知子命令报错():
    with pytest.raises(SystemExit):
        main(["nonexistent"])


def test_管道在非UTF8环境也能返回中文和JSON(tmp_path):
    project = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONIOENCODING="gbk", PYTHONPATH=str(project / "src"))

    def run(*args):
        result = subprocess.run([sys.executable, "-m", "rwrmap", *args],
                                cwd=tmp_path, env=env, capture_output=True, timeout=60)
        assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
        return result.stdout.decode("utf-8")

    assert "自检通过" in run("new", "demo")
    assert json.loads(run("check", "demo", "--json"))["counts"]["error"] == 0
    assert "dry-run" in run("bake", "demo", "--dry-run")
