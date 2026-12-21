import subprocess
import sys

import pytest

import rwrmap
from rwrmap.cli.main import main


def test_版本号存在():
    assert rwrmap.__version__


def test_version_参数退出码为零(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert rwrmap.__version__ in capsys.readouterr().out


def test_无参数打印帮助():
    assert main([]) == 0


def test_python_m_rwrmap_可执行():

    proc = subprocess.run(
        [sys.executable, "-m", "rwrmap", "--version"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert rwrmap.__version__ in proc.stdout
