"""Takes down what phone access (removed 18 Dec 2026) left running on a Mac.

    uv run phone_cleanup.py    # safe to run again, and where phone access was never on

Phone access kept the page running under a LaunchAgent and pointed the Mac's Tailscale address at it.
Where either is still there, this removes them: the Tailscale address (when it forwards to the
page's own port, or to a port nothing listens on), the old service worker, the LaunchAgent's file,
and last the LaunchAgent itself, which stops its page. Where neither is there it does nothing and prints nothing. The launchers and
install.sh run it as a copy updates (launch.sh, install.sh), so it also runs on its own.

data/phone.json is left alone: nothing reads it now, but export_public.py keeps checking an export
for what it holds, and it can be deleted by hand.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import config
import icon

LABEL = "io.github.batteys.bs-personal-finance.page"
LOG = Path.home() / "Library" / "Logs" / "Personal Finance.log"
TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
LOOPBACK = re.compile(r"http://(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)/?")  # a proxy to a port on this Mac
OLD_WORKER = "// Personal Finance has no service worker."  # what sw.js began with, written by phone.py
DONE = "Phone access was removed in this version: stopped its LaunchAgent and took down its Tailscale address."
DONE_AGENT_ONLY = "Phone access was removed in this version: stopped its LaunchAgent."


def say(text: str) -> None:
    print(text, flush=True)


def plist_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)


def agent_loaded() -> bool:
    try:
        return launchctl("print", f"gui/{os.getuid()}/{LABEL}").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def agent_present(home: Path | None = None) -> bool:
    """Whether phone access's LaunchAgent is there: its file, or the job loaded without its file."""
    return plist_path(home).exists() or agent_loaded()


def page_port(home: Path | None = None) -> int | None:
    """The port phone access kept the page on: the agent's `--serve-always <port>`, else the port in
    phone.json. None when neither says (then the address is not turned off: it may be another app's)."""
    try:
        args = plistlib.loads(plist_path(home).read_bytes()).get("ProgramArguments") or []
        return int(args[args.index("--serve-always") + 1])
    except (OSError, ValueError, IndexError, TypeError, AttributeError, plistlib.InvalidFileException):
        pass
    try:
        return int(json.loads((config.DATA_DIR / "phone.json").read_text()).get("port"))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def find_tailscale() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return TAILSCALE_APP if os.path.isfile(TAILSCALE_APP) else None


def tailscale(cli: str, *args: str) -> dict | None:
    """What `tailscale <args>` prints as JSON, or None when it can't say. With no --json in args,
    it only runs the command and returns {} when it worked."""
    try:
        result = subprocess.run([cli, *args], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        if result.returncode != 0:
            return None
        return json.loads(result.stdout) if "--json" in args else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def own_host(cli: str) -> str | None:
    """This Mac's tailnet name: phone.json's, else the one Tailscale says."""
    try:
        host = json.loads((config.DATA_DIR / "phone.json").read_text()).get("host")
    except (OSError, ValueError, AttributeError):
        host = None
    if host:
        return str(host).lower()
    me = ((tailscale(cli, "status", "--json") or {}).get("Self") or {})
    return (me.get("DNSName") or "").rstrip(".").lower() or None


def web_site(serve: dict, host: str) -> dict:
    return next((site for name, site in (serve.get("Web") or {}).items() if name.lower() == f"{host}:443"), {})


def loopback_port(serve: dict, host: str) -> int | None:
    """The port on this Mac that the root of https://<host>/ proxies to, with Funnel off for it;
    None for anything else (not ours to touch)."""
    if any(on and name.lower() == f"{host}:443" for name, on in (serve.get("AllowFunnel") or {}).items()):
        return None
    root = (web_site(serve, host).get("Handlers") or {}).get("/") or {}
    found = LOOPBACK.fullmatch(root.get("Proxy") or "")
    return int(found.group(1)) if found else None


def port_in_use(port: int) -> bool:
    """Whether something on this Mac is listening on the port."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def take_down_address(port: int | None = None, in_use=port_in_use) -> tuple[bool, str | None]:
    """Turn off the Tailscale address phone access made, when it is still there. Returns (whether it
    was turned off, a line to say when it was left forwarding or couldn't be asked). The root can
    point at another port on this Mac, because phone access moved it to whichever page ran last: that
    is left when something listens there, and turned off when nothing does (a dead mapping)."""
    cli = find_tailscale()
    serve = tailscale(cli, "serve", "status", "--json") if cli else None
    manual = "turn it off with: tailscale serve --https=443 off"
    if serve is None:
        if cli:
            return False, f"Tailscale couldn't be asked just now (is it on?); if it still forwards to this Mac's old page, {manual}"
        return False, None  # no Tailscale on this Mac: no address to take down
    host = own_host(cli)
    if not host:
        return False, None
    target = loopback_port(serve, host)
    if target is None:
        return False, None
    if port is None:
        return False, f"Tailscale forwards {host} to a page on this Mac, but which port the old page used isn't known, so it was left: if it is the old Personal Finance page, {manual}"
    if target != port and in_use(target):
        return False, f"Tailscale forwards {host} to port {target} on this Mac, not the old page's {port}, so it was left: if that is a Personal Finance page, {manual}"
    handlers = web_site(serve, host).get("Handlers") or {}
    if set(handlers) == {"/"}:
        command = ["serve", "--https=443", "off"]
    else:  # other paths on the address are someone else's: turn off the root alone
        command = ["serve", "--https=443", "--set-path=/", "off"]
    tailscale(cli, *command)
    after = tailscale(cli, "serve", "status", "--json")
    if after is None or loopback_port(after, host) == target:
        return False, f"Tailscale still forwards {host} to this Mac's old page: {manual}"
    return True, None


def remove_service_worker(static: Path | None = None) -> bool:
    """Delete the sw.js phone.py wrote into Streamlit's static folder, only when it is that one."""
    static = static or icon.streamlit_static()
    file = static / "sw.js" if static else None
    try:
        if file is None or not file.is_file() or not file.read_text(encoding="utf-8").startswith(OLD_WORKER):
            return False
        file.unlink()
        return True
    except OSError:
        return False


def run(home: Path | None = None) -> list[str]:
    """Do it all; returns what was said (also printed). The LaunchAgent goes last, because stopping
    it ends the page that may have called this."""
    said: list[str] = []

    def tell(text: str) -> None:
        said.append(text)
        say(text)

    remove_service_worker()
    if sys.platform != "darwin" or not agent_present(home):
        return said
    taken, problem = False, None
    try:
        taken, problem = take_down_address(page_port(home), port_in_use)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        problem = f"Tailscale wasn't asked: {error}. If it still forwards to this Mac's old page: tailscale serve --https=443 off"
    plist_path(home).unlink(missing_ok=True)
    if problem:
        tell(problem)
    tell(DONE if taken else DONE_AGENT_ONLY)
    try:
        launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")  # a job already gone is as good
    except (OSError, subprocess.SubprocessError):
        pass
    return said


def main() -> int:
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
