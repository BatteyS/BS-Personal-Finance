"""Tests for install.sh and launch.sh. Most need no Mac: they parse, say how they're used, and the
installer stops on anything but macOS. The ones that build an app with osacompile run only on a
Mac, and the full install is tried by hand."""

import json
import os
import platform
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from test_updates import commit, rewrite, run

ROOT = Path(__file__).resolve().parent.parent
not_on_windows = pytest.mark.skipif(platform.system() == "Windows", reason="runs launch.sh, which needs a Mac or Linux shell")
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


def test_the_installers_and_the_image_name_one_uv_version():
    """Raised together: the uv both installers fetch is the one the image runs."""
    pins = {"install.sh": r"^UV_VERSION=(\d+\.\d+\.\d+)\b", "install.ps1": r"^\$UvVersion = '(\d+\.\d+\.\d+)'",
            "Dockerfile": r"^COPY --from=ghcr\.io/astral-sh/uv:(\d+\.\d+\.\d+) "}
    found = {name: re.findall(pin, (ROOT / name).read_text(encoding="utf-8"), re.MULTILINE) for name, pin in pins.items()}
    assert all(len(versions) == 1 for versions in found.values()), found
    assert len({versions[0] for versions in found.values()}) == 1, found


def test_the_server_runs_in_a_time_zone_and_not_on_utc():
    """The page's "today" is the container's: on UTC, an evening in the US is already tomorrow."""
    compose, example = ((ROOT / name).read_text(encoding="utf-8") for name in ("docker-compose.yml", "deploy/env.example"))
    [zone] = re.findall(r"^      TZ: \$\{FINANCE_TZ:-(\S+)\}$", compose, re.MULTILINE)
    assert ZoneInfo(zone).key == "America/Chicago" and "FINANCE_TZ=" in example


@pytest.mark.parametrize("installed", [False, True])
def test_the_installer_fetches_its_uv_version_only_where_there_is_none(tmp_path, installed):
    """ensure_uv with curl and find_uv stood in for: curl writes down what it was asked for."""
    script = (ROOT / "install.sh").read_text(encoding="utf-8")
    version = re.search(r"^UV_VERSION=\S+", script, re.MULTILINE).group()
    ensure = re.search(r"^ensure_uv\(\) \{.*?^\}", script, re.MULTILINE | re.DOTALL).group()
    asked = tmp_path / "asked"
    asked.touch()
    ran = subprocess.run(["sh", "-c", f"""
set -u
{version}
LOG=/dev/null; UV=true
step() {{ :; }}; note() {{ :; }}; ok() {{ :; }}
curl() {{ printf '%s\\n' "$*" >>{shlex.quote(str(asked))}; }}
find_uv() {{ {"true" if installed else f"[ -s {shlex.quote(str(asked))} ]"}; }}
{ensure}
ensure_uv"""], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    address = f"https://astral.sh/uv/{version.partition('=')[2]}/install.sh"
    assert asked.read_text(encoding="utf-8").split() == ([] if installed else ["-LsSf", address])


@pytest.mark.parametrize("option, said", [
    (["--dir"], "--dir needs a folder after it."),
    (["--fast"], "--fast isn't an option"),
    (["--no-open", "--fast"], "--fast isn't an option"),
    (["--help"], "The options are --dir FOLDER, --no-open and --link APP."),
    (["-h"], "The options are --dir FOLDER, --no-open and --link APP."),
])
def test_an_option_after_the_one_line_install_is_read(option, said):
    """/bin/bash -c "$(curl ...)" --dir FOLDER: bash hands the script the first word as $0."""
    script = (ROOT / "install.sh").read_text(encoding="utf-8").split("# ------------------------------------------------------------------ checks")[0]
    ran = subprocess.run(["/bin/bash", "-c", script, *option], capture_output=True, text=True)
    assert said in ran.stdout + ran.stderr and ran.returncode == (0 if option in (["--help"], ["-h"]) else 1)


@pytest.mark.parametrize("option", [["--dir", "elsewhere"], ["--no-open", "--dir", "elsewhere"], ["--", "--dir", "elsewhere"],
                                    ["--no-open"], []])
def test_the_one_line_install_takes_its_folder_and_no_open(tmp_path, option):
    """Run from inside a copy, the one line still means ~/personal-finance unless --dir names another."""
    script = (ROOT / "install.sh").read_text(encoding="utf-8").split("# ------------------------------------------------------------------ checks")[0]
    for name in ("dashboard.py", "launch.sh"):
        (tmp_path / name).touch()
    ran = subprocess.run(["/bin/bash", "-c", script + '\nprintf "%s|%s" "$DIR" "$OPEN"', *option], cwd=tmp_path,
                         env={**os.environ, "HOME": "/home/pat"}, capture_output=True, text=True)
    folder = f"{tmp_path.resolve()}/elsewhere" if "--dir" in option else "/home/pat/personal-finance"
    assert (ran.stdout, ran.stderr) == (f"{folder}|{'' if '--no-open' in option else 1}", "")


@not_on_windows
@pytest.mark.parametrize("shell", [["sh"], ["bash", "--posix"], ["bash"]], ids=" ".join)
def test_the_installer_goes_on_without_a_log_it_cant_write(tmp_path, shell):
    """preflight with the Mac's own commands stood in for, and a folder where the log should be."""
    preflight = re.search(r"^preflight\(\) \{.*?^\}", (ROOT / "install.sh").read_text(encoding="utf-8"), re.M | re.S).group()
    (tmp_path / "log").mkdir()
    ran = subprocess.run([*shell, "-c", f"""
LOG={shlex.quote(str(tmp_path / "log"))}; MIN_MACOS=13
uname() {{ [ "$1" = -s ] && echo Darwin || echo arm64; }}
id() {{ echo 501; }}
sw_vers() {{ echo 14.1; }}
ok() {{ :; }}; die() {{ echo "$*"; exit 1; }}
{preflight}
preflight
echo "$LOG"
"""], env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True)
    assert (ran.returncode, ran.stdout, ran.stderr) == (0, "/dev/null\n", "")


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
    assert launcher.count("\nupdate_copy\n") == 1
    # before a fresh page, never for one already up, and with a record another click can wait for
    assert (launcher.index("port=$(starting_port); then") < launcher.index('updating" >"$PIDFILE"')
            < launcher.index("\nupdate_copy\n") < launcher.index('start_on "$port"'))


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
    there, with any `settings` in its environment. The watcher's minutes don't pass until the test makes the file `clock`, then each takes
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
    port = free_ports()
    env = {"HOME": str(copy / "home"), "PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin", "PF_NO_BROWSER": "1",
           "PF_NO_UPDATE": "1", "PF_PORT": str(port), "PF_IDLE_MINUTES": "5"}
    started = []

    def start(*args: str, **settings: str) -> subprocess.Popen:
        started.append(subprocess.Popen(["/bin/sh", str(copy / "launch.sh"), *args], env={**env, **settings}, text=True,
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


def free_ports() -> int:
    """A port that is free, as is the one after it. Below the range the system hands ports out from, or
    another test running beside this one could be given the second before the launcher tries it."""
    for port in random.sample(range(20000, 32000, 2), 200):
        with socket.socket() as first, socket.socket() as second:
            try:
                first.bind(("127.0.0.1", port))
                second.bind(("127.0.0.1", port + 1))
            except OSError:
                continue
            return port
    raise AssertionError("no two free ports in a row")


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
def test_a_port_another_program_holds_on_ipv6_alone_is_not_taken(page_copy):
    """A browser may try ::1 first for localhost, and would open that program instead of the page."""
    _, port, start = page_copy
    with socket.socket(socket.AF_INET6) as other:
        try:
            other.bind(("::1", port))
        except OSError:
            pytest.skip("no IPv6 here")
        other.listen()
        opened = start().communicate(timeout=30)[0]
    assert re.fullmatch(r"http://localhost:\d+/\n", opened) and opened != f"http://localhost:{port}/\n"


@not_on_windows
def test_a_long_log_is_cut_in_place_since_a_running_page_writes_to_it(page_copy):
    copy, _, start = page_copy
    log = copy / "home/Library/Logs/Personal Finance.log"
    log.parent.mkdir(parents=True)
    log.write_text("a line\n" * 160_000, encoding="utf-8")
    before = log.stat().st_ino
    start("--stop").communicate(timeout=30)
    assert log.stat().st_ino == before and 100_000 < log.stat().st_size < 300_000
    assert [file.name for file in log.parent.iterdir()] == [log.name]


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


def updating(copy: Path) -> bool:
    """Whether a launcher is in its update."""
    return any("updates.py" in call for call in lines(copy / "calls"))


@not_on_windows
@pytest.mark.parametrize("first_port_taken", [False, True])
def test_a_click_during_the_update_waits_for_the_page_the_first_click_starts(page_copy, first_port_taken):
    """The update comes before the page has a port, and another program may hold the first one."""
    copy, port, start = page_copy
    (copy / "slow").write_text("updates.py", encoding="utf-8")
    with socket.socket() as other:
        if first_port_taken:
            other.bind(("127.0.0.1", port))
            other.listen()
        first = start(PF_NO_UPDATE="")
        assert wait_until(lambda: updating(copy))
        second = start(PF_NO_UPDATE="")
        opened = []
        for click in (first, second):
            out, err = click.communicate(timeout=60)
            assert click.returncode == 0, err
            opened.append(out)
        assert opened[0] == opened[1] and (opened[0] == f"http://localhost:{port}/\n") != first_port_taken
        assert pages_started(copy) == 1
        assert start("--stop").communicate(timeout=30)[0].startswith("Stopped the page on port ")


@not_on_windows
def test_stop_during_the_update_keeps_the_page_from_starting(page_copy):
    copy, port, start = page_copy
    (copy / "slow").write_text("updates.py", encoding="utf-8")
    first = start(PF_NO_UPDATE="")
    assert wait_until(lambda: updating(copy))
    waiting = start(PF_NO_UPDATE="")
    time.sleep(0.5)
    assert start("--stop").communicate(timeout=30)[0] == "Stopped a page that was still getting ready.\n"
    assert "was stopped before it started" in first.communicate(timeout=30)[1] and first.returncode == 1
    assert "The page didn't start" in waiting.communicate(timeout=30)[1] and waiting.returncode == 1
    assert pages_started(copy) == 0 and not answering(port) and not (copy / ".page.pid").exists()


@not_on_windows
def test_two_clicks_at_the_same_moment_open_one_page(page_copy):
    """Both can pass the wait before either has a record; the one whose record is taken over waits."""
    copy, port, start = page_copy
    (copy / "slow").write_text("updates.py", encoding="utf-8")
    first = start(PF_NO_UPDATE="")
    assert wait_until(lambda: updating(copy))
    (copy / ".page.pid").unlink()  # as the second click finds it when both come at once
    second = start(PF_NO_UPDATE="")
    for click in (first, second):
        out, err = click.communicate(timeout=60)
        assert (click.returncode, out) == (0, f"http://localhost:{port}/\n"), err
    assert pages_started(copy) == 1


@not_on_windows
def test_a_page_whose_launchers_record_is_gone_does_not_start(page_copy):
    """--stop between the launcher's last look at its record and the page's own."""
    copy, port, start = page_copy
    assert start("--serve", str(port), "12345").wait(timeout=30) == 0
    assert pages_started(copy) == 0 and not (copy / ".page.pid").exists()


@not_on_windows
def test_a_launcher_that_was_killed_during_the_update_holds_up_no_later_start(page_copy):
    copy, port, start = page_copy
    (copy / "slow").write_text("updates.py", encoding="utf-8")
    first = start(PF_NO_UPDATE="")
    assert wait_until(lambda: updating(copy))
    first.kill()
    first.wait(timeout=30)
    assert (copy / ".page.pid").exists()
    assert start().communicate(timeout=30)[0] == f"http://localhost:{port}/\n"
    assert pages_started(copy) == 1


@not_on_windows
def test_a_launcher_that_finds_no_free_port_leaves_no_record(page_copy):
    """curl stood in for says that something answers on every port."""
    copy, port, start = page_copy
    curl = copy / "home" / ".local" / "bin" / "curl"
    curl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    curl.chmod(0o755)
    failed = start()
    assert "are all taken by other programs" in failed.communicate(timeout=30)[1] and failed.returncode == 1
    assert not (copy / ".page.pid").exists()


@not_on_windows
def test_the_launcher_asks_its_own_page_past_a_proxy(page_copy):
    """A proxy answers for every port, so asked through one, none would look free."""
    copy, port, start = page_copy
    with socket.create_server(("127.0.0.1", 0)) as proxy:
        opened = start(http_proxy=f"http://127.0.0.1:{proxy.getsockname()[1]}")
        out, err = opened.communicate(timeout=60)
    assert out == f"http://localhost:{port}/\n", err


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


@not_on_windows
def test_stop_still_stops_this_copys_page_after_the_move(page_copy):
    """server.url sends a start to the server's page, never a --stop."""
    copy, port, start = page_copy
    assert start().communicate(timeout=30)[0] == f"http://localhost:{port}/\n"
    (copy / "data").mkdir()
    (copy / "data" / "server.url").write_text("https://finance.example.ts.net\n", encoding="utf-8")
    assert start("--stop").communicate(timeout=30)[0] == f"Stopped the page on port {port}.\n"
    assert wait_until(lambda: not answering(port)) and not (copy / ".page.pid").exists()
    assert start().communicate(timeout=30)[0] == "https://finance.example.ts.net\n"


# ---------------------------------------------------------------- the installer on a copy already there

@pytest.fixture
def installed(tmp_path):
    """A public repository and a copy of it as an earlier install left it, with an updates.py that
    can't update anything; `again()` runs install.sh's step for the copy, with a stand-in for uv."""
    public, copy, uv = tmp_path / "public", tmp_path / "copy", tmp_path / "uv"
    public.mkdir()
    run(public, "init", "-q", "-b", "main")
    for name in ("dashboard.py", "launch.sh"):
        commit(public, name, f"Add {name}")
    commit(public, "updates.py", "raise SystemExit(1)")
    commit(public, "a.txt", "BS-Personal-Finance-v1.2")
    run(tmp_path, "clone", "-q", str(public), str(copy))
    shutil.copy(ROOT / "updates.py", public / "updates.py")
    commit(public, "b.txt", "BS-Personal-Finance-v1.3", "updates.py")
    uv.write_text(f"""#!/bin/sh
[ "$1" = sync ] && exit 0
[ "$1 $2 $3" = "run --quiet --no-project" ] || exit 2
shift 3
exec {shlex.quote(sys.executable)} "$@"
""", encoding="utf-8")
    uv.chmod(0o755)
    functions = (ROOT / "install.sh").read_text(encoding="utf-8").split('step "Personal Finance"')[0]

    def again() -> str:
        script = "\n".join([functions, f"DIR={shlex.quote(str(copy))}", f"UV={shlex.quote(str(uv))}",
                            f"LOG={shlex.quote(str(tmp_path / 'install.log'))}", "ensure_copy", 'echo "restart: $UPDATED"'])
        ran = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env={**os.environ, "TMPDIR": str(tmp_path)})
        assert ran.returncode == 0 and "packages installed" in ran.stdout, ran.stdout + ran.stderr
        assert not list(tmp_path.glob("personal-finance-update.*"))
        return ran.stdout

    return public, copy, again


@not_on_windows
def test_the_installer_brings_a_copy_that_is_behind_up_to_date(installed):
    public, copy, again = installed
    said = again()
    assert "Updated from v1.2 to v1.3.\n" in said and "restart: yes" in said and "Restart the page" not in said
    assert run(copy, "rev-parse", "HEAD") == run(public, "rev-parse", "HEAD") and (copy / "b.txt").exists()
    said = again()
    assert "Already up to date (v1.3).\n" in said and "restart: \n" in said


@not_on_windows
def test_the_installer_moves_a_copy_onto_a_replaced_history(installed):
    """A copy from before December 2026 shares no commit with the repository, and its own updates.py
    knows nothing of that: the repository's does it."""
    public, copy, again = installed
    old = run(copy, "rev-parse", "HEAD").strip()
    rewrite(public)
    said = again()
    assert "Updated from v1.2 to v1.3. The repository had rewritten its history" in said and "restart: yes" in said
    assert run(copy, "rev-parse", "HEAD") == run(public, "rev-parse", "HEAD")
    assert run(copy, "rev-parse", f"before-rewrite-{old[:7]}").strip() == old


@not_on_windows
@pytest.mark.parametrize("replaced", [False, True])
def test_the_installer_leaves_an_edited_copy_as_it_is(installed, replaced):
    public, copy, again = installed
    before = run(copy, "rev-parse", "HEAD")
    (copy / "a.txt").write_text("mine", encoding="utf-8")
    if replaced:
        rewrite(public)
    said = again()
    assert "changes of yours to its files, so it wasn't updated" in said and "restart: \n" in said
    assert run(copy, "rev-parse", "HEAD") == before and (copy / "a.txt").read_text(encoding="utf-8") == "mine"


@not_on_windows
def test_the_installer_goes_on_with_the_copy_as_it_is_when_offline(installed):
    public, copy, again = installed
    before = run(copy, "rev-parse", "HEAD")
    public.rename(public.with_name("gone"))
    said = again()
    assert "couldn't be brought up to date just now" in said and "restart: \n" in said
    assert run(copy, "rev-parse", "HEAD") == before


@not_on_windows
@pytest.mark.parametrize("updated", [True, False])
def test_the_installer_stops_a_page_only_when_it_updated_the_copy(tmp_path, updated):
    """restart_page, with a launch.sh and a uv that write down what they were asked."""
    restart = re.search(r"^restart_page\(\) \{.*?^\}", (ROOT / "install.sh").read_text(encoding="utf-8"), re.M | re.S).group()
    (tmp_path / "launch.sh").write_text(f'echo "launch.sh $*" >>{shlex.quote(str(tmp_path / "calls"))}\n', encoding="utf-8")
    ran = subprocess.run(["sh", "-c", f"""
DIR={shlex.quote(str(tmp_path))}; UV=uv; UPDATED={"yes" if updated else ""}
quiet() {{ "$@"; }}
uv() {{ echo "uv $*" >>calls; }}
{restart}
restart_page"""], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert lines(tmp_path / "calls") == (["uv run phone_cleanup.py", "launch.sh --stop"] if updated else [])


@not_on_windows
@pytest.mark.parametrize("there", ["nothing", "another copy's", "broken", "the user's own link", "a folder"])
def test_the_inbox_link_never_replaces_one_of_the_users_own(tmp_path, there):
    """A Finance inbox that leads to a folder of the user's own (FINANCE_INBOX_DIR) stays."""
    script = (ROOT / "install.sh").read_text(encoding="utf-8")
    ensure = re.search(r"^ensure_inbox_link\(\) \{.*?^\}", script, re.MULTILINE | re.DOTALL).group()
    copy, desktop, own, moved = (tmp_path / name for name in ("copy", "Desktop", "Saved exports", "moved/data/inbox"))
    for folder in (copy, desktop, own, moved):
        folder.mkdir(parents=True)
    link = desktop / "Finance inbox"
    if there == "a folder":
        link.mkdir()
    elif there != "nothing":
        link.symlink_to({"another copy's": moved, "broken": tmp_path / "gone", "the user's own link": own}[there])
    ran = subprocess.run(["sh", "-c", f"""
set -u
DIR={shlex.quote(str(copy))}; DESKTOP={shlex.quote(str(desktop))}
note() {{ echo "note $*"; }}; ok() {{ echo "ok $*"; }}
{ensure}
ensure_inbox_link"""], capture_output=True, text=True)
    assert ran.returncode == 0 and not ran.stderr, ran.stderr
    if there in ("the user's own link", "a folder"):
        assert ran.stdout.startswith(f"note {link} is something else")
        assert link.is_dir() and (there == "a folder" or link.resolve() == own.resolve()) and not list(own.iterdir())
    else:
        assert ran.stdout == f"ok {link}\n" and link.resolve() == (copy / "data/inbox").resolve()
