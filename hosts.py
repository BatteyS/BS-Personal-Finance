"""The names the page answers, for the launchers and the server image.

    uv run hosts.py    # print them on one line, for STREAMLIT_SERVER_ALLOWED_HOSTS

Streamlit answers a request only when its Host header names one of server.allowedHosts, and has no
way to add a name from outside, so the launchers and the Dockerfile pass the whole list: those in
.streamlit/config.toml, then each name a server's deploy gives in FINANCE_ALLOWED_HOSTS.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def allowed_hosts(environ=None) -> list[str]:
    """The names the page answers (server.allowedHosts): those in .streamlit/config.toml, then each
    name FINANCE_ALLOWED_HOSTS gives (separated by spaces or commas; a server's deploy sets it).
    Streamlit has no way to add to the list from outside, so the launchers pass the whole of it."""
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
