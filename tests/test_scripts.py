"""Tests for install.sh and launch.sh. Most need no Mac: they parse, say how they're used, and the
installer stops on anything but macOS. The ones that build an app with osacompile run only on a
Mac, and the full install is tried by hand."""

import json
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"


@pytest.mark.parametrize("script", ["install.sh", "launch.sh"])
def test_the_scripts_parse(script):
    assert subprocess.run(["sh", "-n", str(ROOT / script)]).returncode == 0


def test_the_installer_explains_itself():
    shown = subprocess.run(["sh", str(ROOT / "install.sh"), "--help"], capture_output=True, text=True)
    assert shown.returncode == 0
    assert "raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.sh" in shown.stdout
    assert "--dir FOLDER" in shown.stdout


def test_the_installer_refuses_an_unknown_option():
    refused = subprocess.run(["sh", str(ROOT / "install.sh"), "--fast"], capture_output=True, text=True)
    assert refused.returncode == 1 and "isn't an option" in refused.stderr


@pytest.mark.skipif(platform.system() == "Darwin", reason="on a Mac this would really install")
def test_the_installer_is_for_macos_only(tmp_path):
    stopped = subprocess.run(["sh", str(ROOT / "install.sh"), "--dir", str(tmp_path / "copy"), "--no-open"],
                             capture_output=True, text=True)
    assert stopped.returncode == 1 and "This installer is for macOS" in stopped.stderr


def test_the_launcher_draws_the_phone_icon_again_once_icon_py_is_newer(tmp_path):
    """launch.sh's draw_icon on its own, with a stand-in for uv that counts drawings: it draws when
    there's no icon, leaves a current one alone, and draws again after an update changes icon.py."""
    function = re.search(r"^draw_icon\(\) \{$.*?^\}$", (ROOT / "launch.sh").read_text(encoding="utf-8"), re.M | re.S).group(0)
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\necho drawn >>drawings\nmkdir -p static && touch static/apple-touch-icon.png\n", encoding="utf-8")
    uv.chmod(0o755)
    icon = tmp_path / "icon.py"
    icon.touch()
    os.utime(icon, (1_700_000_000, 1_700_000_000))  # checked out long ago

    def launch() -> None:
        subprocess.run(["sh", "-c", f"UV={shlex.quote(str(uv))}\n{function}\ndraw_icon"], cwd=tmp_path, check=True)

    launch()  # no icon yet
    launch()  # the icon is newer than icon.py
    os.utime(icon, (time.time() + 60, time.time() + 60))  # an update brought a new icon.py
    launch()
    assert (tmp_path / "drawings").read_text(encoding="utf-8").split() == ["drawn", "drawn"]


def test_the_installer_tells_the_desktop_app_to_answer_the_launch_link():
    """The source alone, so it runs anywhere: the applet handles open location and gets the scheme."""
    installer = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "on open location" in installer
    assert 'URL_SCHEME="bs-personal-finance"' in installer
    assert "plutil -insert CFBundleURLTypes" in installer


@pytest.mark.skipif(platform.system() != "Darwin", reason="osacompile builds the app only on a Mac")
def test_the_desktop_app_answers_the_launch_link(tmp_path):
    """Builds the app with the installer's own make_app (its functions, then one call) and looks at
    what came out: the bs-personal-finance scheme in Info.plist, and an open location handler in
    the compiled script, so bs-personal-finance://launch opens the page like a double-click."""
    functions = (ROOT / "install.sh").read_text(encoding="utf-8").split('step "Personal Finance"')[0]
    app = tmp_path / "Personal Finance.app"
    log = tmp_path / "install.log"
    script = functions + "\n".join([
        "",
        f"DIR={shlex.quote(str(ROOT))}",
        f"UV={shlex.quote(shutil.which('uv') or 'false')}",
        f"LOG={shlex.quote(str(log))}",
        f"make_app {shlex.quote(str(app))}",
        "",
    ])
    try:
        built = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
        assert built.returncode == 0, log.read_text(encoding="utf-8") if log.exists() else built.stderr
        url_types = subprocess.run(
            ["plutil", "-extract", "CFBundleURLTypes", "json", "-o", "-", str(app / "Contents/Info.plist")],
            capture_output=True, text=True, check=True).stdout
        assert json.loads(url_types) == [
            {"CFBundleURLName": "io.github.batteys.bs-personal-finance", "CFBundleURLSchemes": ["bs-personal-finance"]}]
        source = subprocess.run(["osadecompile", str(app / "Contents/Resources/Scripts/main.scpt")],
                                capture_output=True, text=True, check=True).stdout
        assert "on open location" in source
    finally:
        # make_app registered this app with LaunchServices; the one on the Desktop answers the link.
        subprocess.run([LSREGISTER, "-u", str(app)], capture_output=True)


APP_ID = "io.github.batteys.bs-personal-finance"
on_a_mac = pytest.mark.skipif(platform.system() != "Darwin", reason="osacompile builds the app only on a Mac")
not_on_windows = pytest.mark.skipif(platform.system() == "Windows", reason="runs launch.sh, which needs a Mac or Linux shell")


def old_app(folder: Path, script: str = "on run\nend run\n", bundle_id: str = APP_ID) -> Path:
    """Personal Finance as install.sh made it before v1.25: an applet with the installer's bundle id
    and no CFBundleURLTypes, sealed, with Finder's info on it, as an app that has sat on the Desktop
    has."""
    source = folder / "main.applescript"
    source.write_text(script, encoding="utf-8")
    app = folder / "Personal Finance.app"
    subprocess.run(["osacompile", "-o", str(app), str(source)], check=True)
    subprocess.run(["plutil", "-replace", "CFBundleIdentifier", "-string", bundle_id,
                    str(app / "Contents/Info.plist")], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True, capture_output=True)
    # The Finder flags an app on the Desktop gets (all zeros would be no Finder info at all), which
    # codesign won't seal: "resource fork, Finder information, or similar detritus not allowed".
    subprocess.run(["xattr", "-wx", "com.apple.FinderInfo", "00" * 8 + "20" + "00" * 23, str(app)], check=True)
    return app


def url_schemes(app: Path) -> list[str]:
    shown = subprocess.run(["plutil", "-extract", "CFBundleURLTypes", "json", "-o", "-",
                            str(app / "Contents/Info.plist")], capture_output=True, text=True)
    return [scheme for url_type in json.loads(shown.stdout or "[]") for scheme in url_type["CFBundleURLSchemes"]]


def install_link(home: Path, app: Path, path_first: Path | None = None) -> subprocess.CompletedProcess:
    """sh install.sh --link APP, with its log in a home folder of the test's own."""
    (home / "Library/Logs").mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "HOME": str(home)}
    if path_first:
        env["PATH"] = f"{path_first}:{env['PATH']}"
    return subprocess.run(["sh", str(ROOT / "install.sh"), "--link", str(app)], capture_output=True, text=True, env=env)


@on_a_mac
def test_install_link_gives_an_app_made_before_the_link_the_link_and_seals_it(tmp_path):
    app = old_app(tmp_path)
    assert "com.apple.FinderInfo" in subprocess.run(["xattr", str(app)], capture_output=True, text=True).stdout
    try:
        linked = install_link(tmp_path / "home", app)
        assert linked.returncode == 0, linked.stdout + linked.stderr
        assert url_schemes(app) == ["bs-personal-finance"]
        sealed = subprocess.run(["codesign", "--verify", "--strict", str(app)], capture_output=True, text=True)
        assert sealed.returncode == 0, sealed.stderr
        again = install_link(tmp_path / "home", app)
        assert again.returncode == 0 and url_schemes(app) == ["bs-personal-finance"]
    finally:
        # --link registered this app with LaunchServices; the one on the Desktop answers the link.
        subprocess.run([LSREGISTER, "-u", str(app)], capture_output=True)


@on_a_mac
def test_install_link_leaves_the_app_as_it_was_when_it_cant_seal_it(tmp_path):
    """Info.plist goes back byte for byte, so the old seal still matches and the app still opens."""
    app = old_app(tmp_path)
    plist = (app / "Contents/Info.plist").read_bytes()
    stand_ins = tmp_path / "bin"
    stand_ins.mkdir()
    (stand_ins / "codesign").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (stand_ins / "codesign").chmod(0o755)
    failed = install_link(tmp_path / "home", app, path_first=stand_ins)
    assert failed.returncode == 1 and "Couldn't give" in failed.stderr
    assert (app / "Contents/Info.plist").read_bytes() == plist
    assert subprocess.run(["/usr/bin/codesign", "--verify", str(app)], capture_output=True).returncode == 0


@on_a_mac
def test_install_link_leaves_an_app_it_didnt_make_alone(tmp_path):
    app = old_app(tmp_path, bundle_id="com.example.someone-else")
    plist = (app / "Contents/Info.plist").read_bytes()
    refused = install_link(tmp_path / "home", app)
    assert refused.returncode == 1 and "isn't a Personal Finance this installer made" in refused.stderr
    assert (app / "Contents/Info.plist").read_bytes() == plist


@on_a_mac
def test_the_launcher_asks_for_the_link_for_the_app_that_ran_it_once_that_app_has_quit(tmp_path):
    """launch.sh's link_app on its own, run by a real applet as Personal Finance on the Desktop runs
    the launcher, with a stand-in install.sh that writes down what it was asked and whether the
    app was still running. Run from a terminal, or by an app that has the link, it asks nothing."""
    function = re.search(r"^link_app\(\) \{$.*?^\}$", (ROOT / "launch.sh").read_text(encoding="utf-8"), re.M | re.S).group(0)
    copy = tmp_path / "copy"
    copy.mkdir()
    asked = copy / "asked"
    (copy / "install.sh").write_text(
        f'pgrep -f "$3/Contents/MacOS/applet" >/dev/null && echo still running >>{shlex.quote(str(asked))}\n'
        f'echo "$@" >>{shlex.quote(str(asked))}\n', encoding="utf-8")
    launcher = copy / "launch.sh"
    launcher.write_text(f"ROOT={shlex.quote(str(copy))}\nLOG={shlex.quote(str(copy / 'launch.log'))}\n{function}\nlink_app\n", encoding="utf-8")
    app = old_app(tmp_path, f'on run\n\tdo shell script "/bin/sh " & quoted form of "{launcher}"\nend run\n',
                  bundle_id=APP_ID + ".test")

    def asked_after(seconds: float) -> str:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not asked.exists():
            time.sleep(0.2)
        return asked.read_text(encoding="utf-8") if asked.exists() else ""

    try:
        subprocess.run(["sh", str(launcher)], check=True)  # from a terminal: no app ran it
        assert asked_after(3) == ""
        subprocess.run(["open", "-W", str(app)], check=True, timeout=30)
        assert asked_after(10) == f"--link {app}\n"
        asked.unlink()
        subprocess.run(["plutil", "-insert", "CFBundleURLTypes", "-json",
                        '[{"CFBundleURLSchemes":["bs-personal-finance"]}]', str(app / "Contents/Info.plist")], check=True)
        subprocess.run(["xattr", "-d", "com.apple.FinderInfo", str(app)], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True, capture_output=True)
        subprocess.run(["open", "-W", str(app)], check=True, timeout=30)
        assert asked_after(3) == ""
    finally:
        subprocess.run([LSREGISTER, "-u", str(app)], capture_output=True)


def test_the_launcher_brings_the_copy_up_to_date_before_starting_a_page():
    launcher = (ROOT / "launch.sh").read_text(encoding="utf-8")
    assert 'run --quiet updates.py update' in launcher and "PF_NO_UPDATE" in launcher
    assert launcher.count("\n  update_copy\n") == 0  # only the one before a fresh page, below
    assert "rm -f \"$PIDFILE\"\nupdate_copy\n" in launcher  # before a fresh page, never for one already up


def run_launcher(copy: Path, *args: str, data: Path | None = None) -> subprocess.CompletedProcess:
    """launch.sh from a copy of its own, with a home of its own and no browser. PATH holds a
    stand-in uv only when the copy has a bin folder, so a run that gets past the move needs one."""
    env = {"HOME": str(copy / "home"), "PATH": f"{copy / 'bin'}:/usr/bin:/bin", "PF_NO_BROWSER": "1",
           "PF_NO_UPDATE": "1"}
    if data:
        env["FINANCE_DATA_DIR"] = str(data)
    return subprocess.run(["/bin/sh", str(copy / "launch.sh"), *args], env=env, capture_output=True, text=True,
                          timeout=30)


def test_a_copy_moved_to_a_server_opens_the_page_there(tmp_path):
    """After the move, server.url in the data folder sends Personal Finance on the Desktop to the
    server's page, without starting one here or needing uv. A file saved on Windows works too."""
    copy = tmp_path / "copy"
    (copy / "data").mkdir(parents=True)
    shutil.copy(ROOT / "launch.sh", copy / "launch.sh")
    (copy / "data" / "server.url").write_text("https://finance.example.ts.net\r\n", encoding="utf-8")
    opened = run_launcher(copy)
    assert opened.returncode == 0 and opened.stdout == "https://finance.example.ts.net\n", opened.stderr
    assert not (copy / ".page.pid").exists()

    elsewhere = tmp_path / "elsewhere"   # FINANCE_DATA_DIR names the data folder, as the page's own
    elsewhere.mkdir()
    (elsewhere / "server.url").write_text("https://other.example.ts.net\n", encoding="utf-8")
    assert run_launcher(copy, data=elsewhere).stdout == "https://other.example.ts.net\n"


@pytest.mark.parametrize("address", ["http://finance.example.ts.net", "https://"])
def test_a_server_address_that_isnt_https_is_refused_with_the_way_back(tmp_path, address):
    copy = tmp_path / "copy"
    (copy / "data").mkdir(parents=True)
    shutil.copy(ROOT / "launch.sh", copy / "launch.sh")
    (copy / "data" / "server.url").write_text(address + "\n", encoding="utf-8")
    refused = run_launcher(copy)
    assert refused.returncode == 1 and not refused.stdout
    assert "starting https://" in refused.stderr and "delete it" in refused.stderr


def test_stop_still_stops_this_copys_page_after_the_move(tmp_path):
    copy = tmp_path / "copy"
    (copy / "data").mkdir(parents=True)
    (copy / "bin").mkdir()
    shutil.copy(ROOT / "launch.sh", copy / "launch.sh")
    (copy / "bin" / "uv").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (copy / "bin" / "uv").chmod(0o755)
    (copy / "data" / "server.url").write_text("https://finance.example.ts.net\n", encoding="utf-8")
    stopped = run_launcher(copy, "--stop")
    assert stopped.returncode == 0 and "https://" not in stopped.stdout


# ---------------------------------------------------------------- phone access, taken down on update

PHONE_LABEL = "io.github.batteys.bs-personal-finance.page"


def phone_copy(tmp_path: Path, plist: bool, loaded: bool = False) -> Path:
    """A copy with launch.sh, stand-ins for uv and launchctl that write what they were asked into
    `calls`, and a home holding phone access's LaunchAgent file when `plist` (and its job loaded when
    `loaded`). Nothing real runs: no streamlit, no launchd."""
    copy = tmp_path / "copy"
    stubs = copy / "home" / ".local" / "bin"  # launch.sh puts $HOME/.local/bin first on PATH, after
    stubs.mkdir(parents=True)                 # macOS's path_helper has put /usr/bin ahead of anything else
    shutil.copy(ROOT / "launch.sh", copy / "launch.sh")
    calls = copy / "calls"
    (stubs / "uv").write_text(f'#!/bin/sh\necho "uv $*" >>"{calls}"\n', encoding="utf-8")
    (stubs / "launchctl").write_text(
        f'#!/bin/sh\necho "launchctl $*" >>"{calls}"\n'
        f'case $1 in print) [ -e "{copy}/loaded" ] ;; bootout) rm -f "{copy}/loaded" ;; esac\n', encoding="utf-8")
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    if loaded:
        (copy / "loaded").touch()
    agents = copy / "home" / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    if plist:
        (agents / f"{PHONE_LABEL}.plist").write_text("<plist/>", encoding="utf-8")
    return copy


def calls_of(copy: Path) -> list[str]:
    seen = copy / "calls"
    return seen.read_text(encoding="utf-8").splitlines() if seen.exists() else []


@not_on_windows
def test_the_old_phone_agent_s_launch_takes_it_down_instead_of_starting_a_page(tmp_path):
    """After an update, launchd runs the new launch.sh with the old --serve-always flag. It runs the
    cleanup, then takes the agent down (its file first, then the job last), and starts no page."""
    copy = phone_copy(tmp_path, plist=True, loaded=True)
    stopped = run_launcher(copy, "--serve-always", "8501")
    assert stopped.returncode == 0, stopped.stderr
    calls = calls_of(copy)
    assert calls[0] == "uv run --quiet phone_cleanup.py"  # the file is there, so launchd isn't even asked
    assert calls[-1] == "launchctl bootout gui/%d/%s" % (os.getuid(), PHONE_LABEL)
    assert not any("streamlit" in call for call in calls)
    assert not (copy / "home" / "Library" / "LaunchAgents" / f"{PHONE_LABEL}.plist").exists()
    assert not (copy / ".page.pid").exists()


@not_on_windows
def test_the_old_phone_flag_does_nothing_where_phone_access_is_gone(tmp_path):
    copy = phone_copy(tmp_path, plist=False)
    assert run_launcher(copy, "--serve-always", "8501").returncode == 0
    assert not [call for call in calls_of(copy) if "bootout" in call or "phone_cleanup" in call]


@not_on_windows
def test_a_failed_cleanup_says_how_to_turn_the_tailscale_address_off(tmp_path):
    copy = phone_copy(tmp_path, plist=True)
    (copy / "home" / ".local" / "bin" / "uv").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    done = run_launcher(copy, "--serve-always", "8501")
    assert done.returncode == 0 and "tailscale serve --https=443 off" in done.stderr
    assert not (copy / "home" / "Library" / "LaunchAgents" / f"{PHONE_LABEL}.plist").exists()


@not_on_windows
def test_the_old_phone_flag_takes_the_agent_down_even_with_no_uv(tmp_path):
    copy = phone_copy(tmp_path, plist=True)
    (copy / "home" / ".local" / "bin" / "uv").unlink()
    done = run_launcher(copy, "--serve-always", "8501")
    assert done.returncode == 0 and not (copy / "home" / "Library" / "LaunchAgents" / f"{PHONE_LABEL}.plist").exists()
    assert calls_of(copy)[-1].startswith("launchctl bootout ")


def run_retire_phone(copy: Path) -> subprocess.CompletedProcess:
    """launch.sh's retire_phone on its own, as a normal start runs it."""
    text = (ROOT / "launch.sh").read_text(encoding="utf-8")
    block = text[text.index("PHONE_LABEL="):text.index('if [ "${1:-}" = --serve-always ]')]
    stubs = copy / "home" / ".local" / "bin"
    env = {"HOME": str(copy / "home"), "PATH": f"{stubs}:/usr/bin:/bin"}
    script = f'UV="{stubs}/uv"; LOG="{copy}/log"\n{block}\nretire_phone\n'
    return subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True, text=True, timeout=30)


@not_on_windows
def test_a_normal_start_takes_down_a_phone_agent_it_finds_and_leaves_none_alone(tmp_path):
    copy = phone_copy(tmp_path, plist=False, loaded=False)
    assert run_retire_phone(copy).returncode == 0
    assert [call.split()[1] for call in calls_of(copy)] == ["print"]  # asked once, did nothing

    loaded_only = phone_copy(tmp_path / "b", plist=False, loaded=True)  # the file was deleted by hand
    assert run_retire_phone(loaded_only).returncode == 0
    assert calls_of(loaded_only)[-1].startswith("launchctl bootout ")
    assert any(call.endswith("phone_cleanup.py") for call in calls_of(loaded_only))


# ---------------------------------------------------------------- the page launch.sh starts and watches

# A stand-in for uv. Like the real one it runs the page as a child of its own, which owns the port,
# and passes a stop on to it. `calls` gets what it was asked, `pids` each process of the page, and
# the script named in `slow` takes a second and a half.
UV = """#!{python}
import signal, subprocess, sys, time
from pathlib import Path
copy = Path({copy!r})
args = sys.argv[1:]
with (copy / "calls").open("a") as calls:
    calls.write(" ".join(args) + "\\n")
if (copy / "slow").exists() and (copy / "slow").read_text() in args:
    time.sleep(1.5)
if "streamlit" in args:
    page = subprocess.Popen([sys.executable, str(copy / "page.py"), args[args.index("--server.port") + 1]])
    signal.signal(signal.SIGTERM, lambda *_: page.terminate())
    with (copy / "pids").open("a") as pids:
        pids.write(str(page.pid) + "\\n")
    page.wait()
"""
PAGE = """import http.server, sys
class Health(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # the connection stays open after an answer, as a tab's does
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")
    def log_message(self, *args):
        pass
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Health).serve_forever()
"""


def wait_until(true, seconds: float = 15) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return True
        time.sleep(0.02)
    return False


def answering(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@pytest.fixture
def page_copy(tmp_path):
    """A copy with launch.sh and a page of its own on a free port: `start(*args)` runs launch.sh
    there. The watcher's minutes don't pass until the test makes the file `clock`, then each takes
    a tenth of a second."""
    copy = tmp_path / "copy"
    stubs = copy / "home" / ".local" / "bin"
    stubs.mkdir(parents=True)
    shutil.copy(ROOT / "launch.sh", copy / "launch.sh")
    (copy / "page.py").write_text(PAGE, encoding="utf-8")
    (stubs / "uv").write_text(UV.format(python=sys.executable, copy=str(copy)), encoding="utf-8")
    (stubs / "sleep").write_text(
        f'#!/bin/sh\n[ "$1" = 60 ] || exec /bin/sleep 0.15\n'
        f'while [ -d "{copy}" ] && [ ! -e "{copy}/clock" ]; do /bin/sleep 0.05; done\n'
        f'echo minute >>"{copy}/minutes"\nexec /bin/sleep 0.1\n',
        encoding="utf-8")
    for quiet in ("launchctl", "osascript"):
        (stubs / quiet).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {"HOME": str(copy / "home"), "PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin", "PF_NO_BROWSER": "1",
           "PF_NO_UPDATE": "1", "PF_PORT": str(port), "PF_IDLE_MINUTES": "5"}
    started = []

    def start(*args: str) -> subprocess.Popen:
        started.append(subprocess.Popen(["/bin/sh", str(copy / "launch.sh"), *args], env=env, text=True,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        return started[-1]

    yield copy, port, start
    start("--stop").communicate(timeout=30)
    (copy / "clock").touch()  # the watcher sees its page gone, and ends
    for launcher in started:
        if launcher.poll() is None:
            launcher.kill()
        launcher.communicate(timeout=30)
    pids = copy / "pids"
    for pid in pids.read_text(encoding="utf-8").split() if pids.exists() else []:
        command = subprocess.run(["ps", "-ww", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout
        if str(copy / "page.py") in command:  # still this test's page, not a process given its number since
            os.kill(int(pid), signal.SIGTERM)


def lines(file: Path) -> list[str]:
    return file.read_text(encoding="utf-8").splitlines() if file.exists() else []


def pages_started(copy: Path) -> int:
    return len([call for call in lines(copy / "calls") if "streamlit run" in call])


@not_on_windows
@pytest.mark.skipif(not shutil.which("lsof", path=os.environ.get("PATH", "") + ":/usr/sbin"), reason="needs lsof")
def test_the_watcher_keeps_a_page_with_an_open_tab_and_stops_it_once_the_tab_closes(page_copy):
    """The page's Python, a child of the uv run the launcher started, owns the connections."""
    copy, port, start = page_copy
    opened = start()
    assert opened.communicate(timeout=30)[0] == f"http://localhost:{port}/\n"
    with socket.create_connection(("127.0.0.1", port)):
        (copy / "clock").touch()
        assert wait_until(lambda: len(lines(copy / "minutes")) >= 12 or not (copy / ".page.pid").exists())
        assert (copy / ".page.pid").exists() and answering(port)
    assert wait_until(lambda: not (copy / ".page.pid").exists() and not answering(port))
    assert "no open tabs for 5 minutes: stopping" in (
        copy / "home/Library/Logs/Personal Finance.log").read_text(encoding="utf-8")


@not_on_windows
def test_a_slow_start_is_waited_for_and_a_second_click_waits_for_the_same_page(page_copy):
    """Before the page itself runs, the first `uv run` may install an update's packages: the record
    is there from the start, so neither click calls it a failure or starts another page."""
    copy, port, start = page_copy
    (copy / "slow").write_text("icon.py", encoding="utf-8")
    first = start()
    assert wait_until((copy / ".page.pid").exists)
    second = start()
    for click in (first, second):
        out, err = click.communicate(timeout=30)
        assert (click.returncode, out) == (0, f"http://localhost:{port}/\n"), err
    assert pages_started(copy) == 1


@not_on_windows
@pytest.mark.parametrize("step", ["icon.py", "hosts.py"])
def test_stop_ends_a_page_that_is_still_starting(page_copy, step):
    """At icon.py the record names the watcher; at hosts.py, the shell that is about to run the page."""
    copy, port, start = page_copy
    (copy / "slow").write_text(step, encoding="utf-8")
    first = start()
    assert wait_until(lambda: any(step in call for call in lines(copy / "calls")))
    assert wait_until((copy / ".page.pid").exists, 1)
    assert start("--stop").communicate(timeout=30)[0] == f"Stopped the page on port {port}.\n"
    assert not (copy / ".page.pid").exists()
    assert "The page didn't start" in first.communicate(timeout=30)[1] and first.returncode == 1
    time.sleep(2)  # past the slow step
    assert pages_started(copy) == 0 and not answering(port) and not (copy / ".page.pid").exists()


@not_on_windows
def test_stop_ends_a_running_page_and_a_start_after_it_starts_another(page_copy):
    copy, port, start = page_copy
    for pages in (1, 2):
        assert start().communicate(timeout=30)[0] == f"http://localhost:{port}/\n"
        assert pages_started(copy) == pages
        assert start("--stop").communicate(timeout=30)[0] == f"Stopped the page on port {port}.\n"
        assert wait_until(lambda: not answering(port)) and not (copy / ".page.pid").exists()


@not_on_windows
def test_an_old_record_whose_number_another_program_has_now_stops_and_opens_nothing_of_it(page_copy):
    """.page.pid outlives a crash or a restart of the Mac, and its number is then given out again."""
    copy, port, start = page_copy
    other = subprocess.Popen(["/bin/sleep", "60"])
    try:
        (copy / ".page.pid").write_text(f"{other.pid} {port}\n", encoding="utf-8")
        assert start("--stop").communicate(timeout=30)[0] == "This copy's page isn't running.\n"
        assert other.poll() is None and not (copy / ".page.pid").exists()

        with socket.create_server(("127.0.0.1", 0)) as taken:  # and its port answers for something else
            (copy / ".page.pid").write_text(f"{other.pid} {taken.getsockname()[1]}\n", encoding="utf-8")
            assert start().communicate(timeout=30)[0] == f"http://localhost:{port}/\n"
        assert other.poll() is None and pages_started(copy) == 1
    finally:
        other.kill()
        other.wait()
