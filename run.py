"""Start Filewise:  python run.py  ->  opens http://127.0.0.1:5000 in your browser.

--background (or CONVERTER_OPEN=0): don't open a browser tab (used by the converterpro:// launcher).
If the server is already running, exits quietly.
"""
import logging
import os
import socket
import sys
import threading
import webbrowser

from backend import settings
from backend.app import create_app


def already_running() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((settings.HOST, settings.PORT)) == 0


if __name__ == "__main__":
    if already_running():
        print(f"Filewise is already running on port {settings.PORT}")
        sys.exit(0)
    logging.basicConfig(level=logging.INFO)
    url = f"http://{settings.HOST}:{settings.PORT}"
    if "--background" not in sys.argv and os.environ.get("CONVERTER_OPEN", "1") == "1":
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    print(f"Filewise running at {url}")
    create_app().run(host=settings.HOST, port=settings.PORT, debug=settings.DEBUG, threaded=True)
