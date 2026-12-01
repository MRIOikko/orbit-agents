"""Starts the Orbit Agents backend.

  python launcher.py          browser mode: opens http://127.0.0.1:8000 in your browser
  python launcher.py --app    desktop mode (used by the Electron app): port from ORBIT_PORT,
                              data in ORBIT_HOME, exits when the app closes its stdin
"""
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from app import config

APP_MODE = "--app" in sys.argv
PORT = int(os.getenv("ORBIT_PORT", "8000"))
URL = f"http://127.0.0.1:{PORT}"


def port_open() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def open_when_ready():
    for _ in range(100):
        if port_open():
            return webbrowser.open(URL)
        time.sleep(0.2)


def exit_when_parent_closes(server):
    """The desktop app holds our stdin open; EOF means it quit or crashed."""
    sys.stdin.read()
    server.should_exit = True


def main():
    if os.getenv("ORBIT_HOME"):
        config.seed(config.home())
    else:
        exe_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
        os.environ["ORBIT_HOME"] = str(exe_dir)
    home = config.home()
    os.chdir(home)  # profile.json, resume.pdf, orbit.db live here

    log = open(home / "orbit.log", "a", buffering=1, encoding="utf-8")
    if APP_MODE or getattr(sys, "frozen", False) or sys.stdout is None:
        sys.stdout = sys.stderr = log  # no console to print to: keep everything in orbit.log
    logging.basicConfig(stream=log, level=logging.INFO)

    if not APP_MODE and port_open():  # already running: just show it
        webbrowser.open(URL)
        return
    config.load_settings(home / "settings.env")

    import uvicorn

    from app.main import create_app

    from app import phone

    server = uvicorn.Server(uvicorn.Config(app=None, host="127.0.0.1", port=PORT, log_config=None))
    phone_server = None

    def start_phone() -> bool:
        """Second server for the Android app, on every network interface. Started once; turning
        phone access off just deletes the code, which locks phones out without stopping it."""
        nonlocal phone_server
        if phone_server and phone_server.started:
            return True
        phone_server = uvicorn.Server(uvicorn.Config(phone.mark(app), host="0.0.0.0", port=phone.PORT, log_config=None, lifespan="off"))
        t = threading.Thread(target=phone_server.run, daemon=True)  # uvicorn skips signal handlers off the main thread
        t.start()
        for _ in range(50):
            if phone_server.started:
                return True
            if not t.is_alive():  # e.g. the port is taken
                break
            time.sleep(0.1)
        logging.error("Phone server did not start on port %s", phone.PORT)
        return False

    app = create_app(on_shutdown=lambda: setattr(server, "should_exit", True), start_phone=start_phone)
    server.config.app = app
    if phone.get_code(home):
        start_phone()
    if APP_MODE:
        threading.Thread(target=exit_when_parent_closes, args=(server,), daemon=True).start()
    else:
        threading.Thread(target=open_when_ready, daemon=True).start()
    server.run()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        logging.exception("Orbit Agents backend crashed")
        raise
