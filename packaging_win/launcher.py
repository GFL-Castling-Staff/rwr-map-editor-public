"""本机单目录发行入口，图形窗口与 CLI 共用一套实现。"""

import sys


def run():
    if sys.argv[1:] == ["--mesh-worker"]:
        from rwrmap.core.mesh_worker import run as worker
        return worker()
    if len(sys.argv) == 1:
        from rwrmap.ui.workspace import start
        return start()
    if len(sys.argv) == 3 and sys.argv[1] == "--smoke":
        from rwrmap.ui.workspace import start
        return start(sys.argv[2], smoke=True)
    from rwrmap.cli.main import main
    return main()


if __name__ == "__main__":
    sys.exit(run())
