from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

from .memory import listen
from .server import App, make_server, watch_idle
from .store import ROOT, Store, default_save_dir, game_running


def open_ui(url: str):
    for env, rel in (("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
                     ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"),
                     ("ProgramFiles", r"Google\Chrome\Application\chrome.exe")):
        exe = Path(os.environ.get(env, "")) / rel
        if exe.is_file():
            subprocess.Popen([str(exe), f"--app={url}", "--window-size=1320,860"])
            return
    webbrowser.open(url)


def main():
    ap = argparse.ArgumentParser(description="F1 Manager 2024 单机存档修改器")
    ap.add_argument("--save-dir", type=Path, default=None, help="存档目录，默认是游戏自己的目录")
    ap.add_argument("--backup-dir", type=Path, default=ROOT / "backups")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-browser", action="store_true", help="只打印地址，不开窗口")
    ap.add_argument("--game", nargs=argparse.REMAINDER, help="放最后：Steam 的 %%command%%，关掉界面后启动它")
    a = ap.parse_args()

    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        logging.handlers.RotatingFileHandler(ROOT / "logs" / "trainer.log", maxBytes=1 << 20, backupCount=3, encoding="utf-8"),
        logging.StreamHandler()])
    save_dir = a.save_dir or default_save_dir()
    if not save_dir.is_dir():
        raise SystemExit(f"找不到存档目录：{save_dir}")

    app = App(Store(save_dir, a.backup_dir), a.game)
    threading.Thread(target=listen, args=(app.tuner,), daemon=True).start()
    srv = make_server(app, a.port)
    url = f"http://127.0.0.1:{srv.server_address[1]}/#{app.token}"
    print(f"\nF1 Manager 2024 修改器已打开：{url}\n关掉界面窗口后，这个窗口会自动退出。\n", flush=True)
    if not a.no_browser:
        open_ui(url)
        threading.Thread(target=watch_idle, args=(app, srv), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        return
    if a.game:
        app.launch()
        # 陪到游戏退出，Steam 才会正确计时长、在退出后同步云存档
        app.proc.wait()
        while game_running():
            time.sleep(3)


if __name__ == "__main__":
    main()
