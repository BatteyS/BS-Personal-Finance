"""The names the page answers, for launch.sh and the server image.

    uv run hosts.py    # print them on one line, for STREAMLIT_SERVER_ALLOWED_HOSTS

Streamlit opens the page's live connection (its WebSocket, which carries all the page shows) only when
the request's Host header names one of server.allowedHosts; static files and the health check answer
any name. It has no way to add a name from outside, so launch.sh and the Dockerfile pass the whole
list: those in .streamlit/config.toml, then each name a server's deploy gives in FINANCE_ALLOWED_HOSTS.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def allowed_hosts(environ=None) -> list[str]:
    """That whole list, no name twice; FINANCE_ALLOWED_HOSTS is separated by spaces or commas."""
    with (ROOT / ".streamlit" / "config.toml").open("rb") as file:
        hosts = list(tomllib.load(file)["server"]["allowedHosts"])
    hosts += (environ if environ is not None else os.environ).get("FINANCE_ALLOWED_HOSTS", "").replace(",", " ").split()
    return list(dict.fromkeys(hosts))


def main() -> int:
    """Print allowed_hosts() on one line."""
    print(" ".join(allowed_hosts()), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
