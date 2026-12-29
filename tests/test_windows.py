"""Tests for the Windows install that need no Windows: install.ps1 parses for Windows PowerShell 5.1
and PowerShell 7, says how it's used and stops on anything but Windows, and, with PowerShell's
own commands stood in for, registers bs-personal-finance under HKCU and makes the shortcut;
launch.pyw starts, finds and stops a page (with a stand-in for uv), waits for one still starting,
stops one left idle, and removes its record even while another process has it open, which
Windows won't delete; the page restarts under it; icon.py writes a Windows icon. The ones that
run install.ps1 need PowerShell 7 (pwsh), which GitHub's runners have. CI's windows job runs the
install itself on Windows, and these tests there too, so text files are read as UTF-8 by name:
Windows's Python reads them in the PC's code page otherwise."""

import ast
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

import icon
from test_updates import commit, rewrite, run

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "install.ps1"
LAUNCHER = ROOT / "launch.pyw"
ONE_LINE = "irm https://raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.ps1 | iex"
PWSH = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(not PWSH, reason="needs PowerShell 7 (pwsh)")
COPY = r"C:\Users\pat\personal-finance"  # a made-up copy, for what the installer would make


def pwsh(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([PWSH, "-NoProfile", "-NonInteractive", *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})}, timeout=120)


def quoted(text: str) -> str:
    """A PowerShell single-quoted string."""
    return "'" + text.replace("'", "''") + "'"


def installer_functions() -> str:
    """install.ps1 up to where it starts doing things: its settings and functions."""
    return INSTALLER.read_text(encoding="utf-8").split("\n# Run from inside a copy (-File install.ps1), that copy is used.\n")[0]


def run_functions(tmp_path: Path, test: str) -> list:
    """Run the installer's functions, then a test's PowerShell, which ends by printing JSON, in the installer's own scope."""
    script = tmp_path / "test.ps1"
    script.write_text(installer_functions() + "\n" + test + "\n}\n", encoding="utf-8")
    ran = pwsh("-File", str(script), env={"LOCALAPPDATA": r"C:\Users\pat\AppData\Local"})
    assert ran.returncode == 0, ran.stdout + ran.stderr
    return json.loads(ran.stdout)


# ---------------------------------------------------------------- install.ps1

def test_the_one_line_in_the_readme_is_the_installers():
    """On a line of its own: pasted into the open window, not handed to a second PowerShell."""
    for file in (ROOT / "README.md", INSTALLER):
        assert ONE_LINE in [line.strip() for line in file.read_text(encoding="utf-8").splitlines()]


def test_the_one_line_leaves_the_window_it_is_pasted_into_as_it_was():
    """Read as text, so it needs no pwsh: all of it runs in a child scope, whose preferences and strict mode end
    with it, nothing goes into the window's variables, and git's prompt setting is put back also after a stop."""
    text = INSTALLER.read_text(encoding="utf-8")
    before, body = text.split("\n& {\n")
    assert body.endswith("\n}\n") and "$script:" not in text
    for setting in ("$ErrorActionPreference =", "$ProgressPreference =", "Set-StrictMode", "$env:GIT_TERMINAL_PROMPT ="):
        assert setting not in before and setting in body
    kept, run_and_put_back = body.split("$prompt = $env:GIT_TERMINAL_PROMPT\n$env:GIT_TERMINAL_PROMPT = '0'")
    assert "$env:GIT_TERMINAL_PROMPT" not in kept
    assert "\n} finally {\n    $env:GIT_TERMINAL_PROMPT = $prompt\n}\n" in run_and_put_back


def test_the_windows_installer_is_ascii():
    """Windows PowerShell 5.1 reads a script file with no byte-order mark in the PC's code page."""
    INSTALLER.read_bytes().decode("ascii")


@needs_pwsh
def test_the_windows_installer_parses_without_powershell_7s_own_syntax():
    """No parse errors, and none of what only PowerShell 7 reads (&&, ||, ??, ?., a ? b : c): the
    one line runs it in Windows PowerShell 5.1."""
    ran = pwsh("-Command", "$t = $null; $e = $null; "
               f"[void][System.Management.Automation.Language.Parser]::ParseFile({quoted(str(INSTALLER))}, [ref]$t, [ref]$e); "
               "$seven = $t | Where-Object { $_.Kind -in 'AndAnd', 'OrOr', 'QuestionQuestion', 'QuestionQuestionEquals', "
               "'QuestionDot', 'QuestionLBracket', 'QuestionMark' }; "
               "@{ errors = @($e | ForEach-Object Message); seven = @($seven | ForEach-Object Text) } | ConvertTo-Json")
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == {"errors": [], "seven": []}


@needs_pwsh
def test_the_windows_installer_explains_itself():
    shown = pwsh("-Command", f"Get-Help {quoted(str(INSTALLER))} -Full | Out-String -Width 300")
    assert shown.returncode == 0
    assert ONE_LINE in shown.stdout
    assert "-Dir" in shown.stdout and "-NoOpen" in shown.stdout


@needs_pwsh
def test_the_windows_installer_refuses_an_unknown_option():
    refused = pwsh("-File", str(INSTALLER), "-Fast")
    assert refused.returncode == 1 and "Fast" in refused.stdout + refused.stderr


@needs_pwsh
@pytest.mark.skipif(os.name == "nt", reason="on Windows this would really install")
@pytest.mark.parametrize("route", ["file", "one line"])
def test_the_windows_installer_is_for_windows_only(route):
    """From a copy (-File) and as the one line runs it (the script's text into iex): either way it
    stops before doing anything, says why, and exits 1."""
    if route == "file":
        stopped = pwsh("-File", str(INSTALLER), "-NoOpen")
    else:
        stopped = pwsh("-Command", f"Get-Content -Raw {quoted(str(INSTALLER))} | Invoke-Expression")
    assert stopped.returncode == 1
    assert "This installer is for Windows" in stopped.stdout
    assert "picks up where this stopped" in stopped.stdout


def test_the_windows_installer_asks_for_its_uv_version():
    """In double quotes, so PowerShell fills the version in; read as text, so it needs no pwsh. In this PowerShell:
    antivirus can refuse a second one that runs a download."""
    text = INSTALLER.read_text(encoding="utf-8")
    assert 'Invoke-Installer "https://astral.sh/uv/$UvVersion/install.ps1"' in text and "-Command'" not in text
    assert "astral.sh/uv/install.ps1" not in text


@needs_pwsh
@pytest.mark.parametrize("installed", [False, True])
def test_the_windows_installer_fetches_its_uv_version_only_where_there_is_none(tmp_path, installed):
    """Install-Uv with Find-Uv and Invoke-Installer stood in for: what it would run is written down."""
    ran = run_functions(tmp_path, f"""
$script:ran = New-Object System.Collections.ArrayList
function Find-Uv {{ if ({"$true" if installed else "$script:ran.Count"}) {{ 'C:\\uv\\uv.exe' }} }}
function Invoke-Installer {{ param($Url) [void]$script:ran.Add($Url) }}
function Add-ToPath {{ }}
function Get-Output {{ 'uv' }}
function Write-Step {{ }}
function Write-Note {{ }}
function Write-Ok {{ }}
function Split-Path {{ 'C:\\uv' }}
Install-Uv
ConvertTo-Json -InputObject @{{ version = $UvVersion; ran = $script:ran }}
""")
    assert ran["ran"] == ([] if installed else [f"https://astral.sh/uv/{ran['version']}/install.ps1"])


@needs_pwsh
@pytest.mark.parametrize("ending", ["exit 3", "throw 'no room'", "Write-Error 'no room'"])
def test_a_makers_installer_that_stops_leaves_this_one_running(tmp_path, ending):
    ran = run_functions(tmp_path, f"""
$Run.Log = {quoted(str(tmp_path / "log.txt"))}
$env:PSExecutionPolicyPreference = 'before'
function Get-Installer {{ '$ErrorActionPreference = "Continue"; "unpacked under $env:PSExecutionPolicyPreference"; {ending.replace("'", "''")}' }}
Invoke-Installer 'https://uv.example/install.ps1'
ConvertTo-Json -InputObject @{{ policy = $env:PSExecutionPolicyPreference; errors = "$ErrorActionPreference"
    log = [IO.File]::ReadAllText($Run.Log) }}
""")
    assert (ran["policy"], ran["errors"]) == ("before", "Stop")
    assert "unpacked under Bypass" in ran["log"] or "throw" in ending
    assert "no room" in ran["log"] or "exit" in ending


@needs_pwsh
@pytest.mark.parametrize("copy_is", ["behind", "edited", "replaced", "offline"])
def test_the_windows_installer_updates_a_copy_with_the_repositorys_updater(tmp_path, copy_is):
    """Update-Copy on a real copy whose own updates.py can't update anything, with Get-Said running
    this Python in uv's place."""
    public, copy = tmp_path / "public", tmp_path / "copy"
    public.mkdir()
    run(public, "init", "-q", "-b", "main")
    commit(public, "updates.py", "raise SystemExit(1)")
    commit(public, "a.txt", "BS-Personal-Finance-v1.2")
    run(tmp_path, "clone", "-q", str(public), str(copy))
    before = run(copy, "rev-parse", "HEAD")
    shutil.copy(ROOT / "updates.py", public / "updates.py")
    commit(public, "b.txt", "BS-Personal-Finance-v1.3", "updates.py")
    if copy_is == "edited":
        (copy / "a.txt").write_text("mine", encoding="utf-8")
    elif copy_is == "replaced":
        rewrite(public)
    elif copy_is == "offline":
        public.rename(tmp_path / "gone")
    ran = run_functions(tmp_path, f"""
$Run.Log = $null
$script:said = New-Object System.Collections.ArrayList
$Run.Git = {quoted(shutil.which("git"))}
$Run.Uv = 'uv'
$Dir = {quoted(str(copy))}
$real = ${{function:Get-Said}}
function Get-Said([string]$FilePath, [string[]]$ArgumentList = @()) {{
    if ($FilePath -ne 'uv') {{ return (& $real $FilePath $ArgumentList) }}
    if (($ArgumentList[0..4] -join ' ') -ne "--directory $Dir run --quiet --no-project") {{ throw "uv $ArgumentList" }}
    & $real {quoted(sys.executable)} $ArgumentList[5..($ArgumentList.Count - 1)]
}}
function Write-Ok($Text) {{ [void]$script:said.Add("ok: $Text") }}
function Write-Note($Text) {{ [void]$script:said.Add($Text) }}
Update-Copy
ConvertTo-Json -InputObject @{{ said = $script:said; updated = $Run.Updated }}
""")
    [said] = ran["said"]
    if copy_is in ("behind", "replaced"):
        assert said.startswith("ok: Updated from v1.2 to v1.3.") and "Restart the page" not in said
        assert ("rewritten its history" in said) == (copy_is == "replaced")
        assert ran["updated"] and (copy / "b.txt").exists()
    else:
        assert ("changes of yours" if copy_is == "edited" else "couldn't be brought up to date just now") in said
        assert not ran["updated"] and run(copy, "rev-parse", "HEAD") == before


def installer_function(name: str) -> str:
    """One of install.ps1's functions, as text, so that looking at its order needs no pwsh."""
    text = INSTALLER.read_text(encoding="utf-8")
    return text[text.index(f"\nfunction {name} "):].split("\n}\n")[0]


def test_the_windows_installer_stops_the_old_page_before_it_installs_packages():
    """Windows won't replace a DLL that a running page has loaded."""
    steps = installer_function("Install-Copy")
    assert steps.index(" Update-Copy\n") < steps.index(" Restart-Page\n") < steps.index("'sync'")
    assert INSTALLER.read_text(encoding="utf-8").count(" Restart-Page\n") == 1


def test_mingit_reaches_its_folder_only_once_all_of_it_is_unpacked():
    """Find-Git takes the folder's git.exe for a working git, so half an unpack must never be there."""
    steps = installer_function("Install-MinGit")
    assert "ExtractToDirectory($zip, $new)" in steps and "ExtractToDirectory($zip, $MinGit)" not in steps
    assert (steps.index('$new = "$MinGit.new"') < steps.index("Remove-Item -LiteralPath $old -Recurse")
            < steps.index("ExtractToDirectory") < steps.index("Move-Item -LiteralPath $new -Destination $MinGit"))


@needs_pwsh
def test_the_installer_registers_the_launch_link_for_this_user(tmp_path):
    """Register-Link with the registry's commands stood in for: it removes the old key, then writes
    HKCU\\Software\\Classes\\bs-personal-finance as a URL protocol whose open command is the shortcut's,
    making the command's key before setting values on its parents (New-Item -Force would empty them)."""
    calls = run_functions(tmp_path, f"""
$script:calls = New-Object System.Collections.ArrayList
function Test-Path {{ param([string]$LiteralPath, [string]$Path, $PathType) return $true }}
function Remove-Item {{ param([string]$LiteralPath, [switch]$Recurse, [switch]$Force)
    [void]$script:calls.Add(@('Remove-Item', $LiteralPath)) }}
function New-Item {{ param([string]$Path, $Value, [switch]$Force, $ItemType)
    [void]$script:calls.Add(@('New-Item', $Path, "$Value")) }}
function Set-ItemProperty {{ param([string]$LiteralPath, [string]$Name, $Value)
    [void]$script:calls.Add(@('Set-ItemProperty', $LiteralPath, $Name, "$Value")) }}
function New-ItemProperty {{ param([string]$LiteralPath, [string]$Name, $Value, $PropertyType, [switch]$Force)
    [void]$script:calls.Add(@('New-ItemProperty', $LiteralPath, $Name, "$Value", $PropertyType)) }}
Register-Link (Get-Launcher {quoted(COPY)})
ConvertTo-Json -InputObject $script:calls -Depth 3
""")
    key = r"HKCU:\Software\Classes\bs-personal-finance"
    command = rf'"{COPY}\.venv\Scripts\pythonw.exe" "{COPY}\launch.pyw"'
    assert calls[0] == ["Remove-Item", key]
    assert calls[1] == ["New-Item", key + r"\shell\open\command", command]
    assert ["Set-ItemProperty", key, "(default)", "URL:Personal Finance"] in calls
    assert ["New-ItemProperty", key, "URL Protocol", "", "String"] in calls
    assert ["New-ItemProperty", key + r"\shell\open", "FriendlyAppName", "Personal Finance", "String"] in calls
    assert ["New-Item", key + r"\DefaultIcon",
            r"C:\Users\pat\AppData\Local\Personal Finance\Personal Finance.ico,0"] in calls
    assert not any(call[0] == "New-Item" and call[1] in (key, key + r"\shell\open") for call in calls)


@needs_pwsh
def test_the_installer_makes_a_shortcut_that_runs_the_launcher_with_no_window(tmp_path):
    """New-Shortcut with WScript.Shell stood in for: the shortcut runs the copy's pythonw.exe on
    launch.pyw, in the copy, with the app's icon, and Test-OurShortcut knows it again."""
    saved = run_functions(tmp_path, f"""
$script:saved = New-Object System.Collections.ArrayList
function Test-Path {{ param([string]$LiteralPath) return $LiteralPath -like '*.ico' }}
function Remove-Item {{ }}
function New-Object {{
    param([string]$ComObject)
    $shell = [pscustomobject]@{{ }}
    $shell | Add-Member ScriptMethod CreateShortcut {{
        param($Path)
        $shortcut = [pscustomobject]@{{ Path = $Path; TargetPath = ''; Arguments = ''; WorkingDirectory = '';
            Description = ''; IconLocation = '' }}
        $shortcut | Add-Member ScriptMethod Save {{ [void]$script:saved.Add($this) }}
        $shortcut
    }}
    $shell
}}
New-Shortcut 'C:\\Users\\pat\\Desktop\\Personal Finance.lnk' (Get-Launcher {quoted(COPY)})
$ours = $script:saved[0]
function New-Object {{
    param([string]$ComObject)
    $shell = [pscustomobject]@{{ }}
    $shell | Add-Member ScriptMethod CreateShortcut {{ param($Path) $ours }}
    $shell
}}
[void]$script:saved.Add(@{{ ours = (Test-OurShortcut 'C:\\Users\\pat\\Desktop\\Personal Finance.lnk') }})
ConvertTo-Json -InputObject $script:saved -Depth 3
""")
    shortcut, known = saved
    assert shortcut["Path"] == r"C:\Users\pat\Desktop\Personal Finance.lnk"
    assert shortcut["TargetPath"] == rf"{COPY}\.venv\Scripts\pythonw.exe"
    assert shortcut["Arguments"] == rf'"{COPY}\launch.pyw"'
    assert shortcut["WorkingDirectory"] == COPY
    assert shortcut["IconLocation"] == r"C:\Users\pat\AppData\Local\Personal Finance\Personal Finance.ico,0"
    assert known == {"ours": True}


# ---------------------------------------------------------------- launch.pyw

def load_launcher(path: Path = LAUNCHER) -> types.ModuleType:
    """launch.pyw as a module. Off Windows, Python imports no .pyw by name, so it's loaded by path."""
    loader = importlib.machinery.SourceFileLoader("launch_pyw", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("launch_pyw", loader))
    loader.exec_module(module)
    return module


def tcp_row_v4(state: int, local_port: int, remote_port: int) -> bytes:
    """A MIB_TCPROW_OWNER_PID: state, local address and port, remote address and port, pid."""
    return struct.pack("<II", state, 0x0100007F) + struct.pack(">H", local_port) + b"\0\0" \
        + struct.pack("<I", 0x0100007F) + struct.pack(">H", remote_port) + b"\0\0" + struct.pack("<I", 1234)


def tcp_row_v6(state: int, local_port: int, remote_port: int) -> bytes:
    """A MIB_TCP6ROW_OWNER_PID: local address, scope and port, remote address, scope and port, state, pid."""
    loopback = bytes(15) + b"\1"
    return (loopback + struct.pack("<I", 0) + struct.pack(">H", local_port) + b"\0\0"
            + loopback + struct.pack("<I", 0) + struct.pack(">H", remote_port) + b"\0\0"
            + struct.pack("<II", state, 1234))


def test_the_launcher_counts_the_pages_side_of_each_open_tab():
    """Windows's table holds both ends of a tab's connection to localhost: the page's (local port
    8501) counts, the browser's (remote port 8501) and a listening socket don't."""
    launcher = load_launcher()
    for (family, size, port_at, state_at), row in zip(launcher.TCP_TABLES, [tcp_row_v4, tcp_row_v6]):
        rows = [row(5, 8501, 50123), row(5, 50123, 8501), row(2, 8501, 0), row(5, 8501, 50124), row(5, 8502, 50125)]
        assert all(len(one) == size for one in rows)
        table = struct.pack("<I", len(rows)) + b"".join(rows)
        assert launcher.established(table, size, port_at, state_at, 8501) == 2


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.skipif(os.name == "nt", reason="the stand-in for uv is a script, which Windows won't run as uv.exe")
def test_the_launcher_starts_a_page_opens_it_again_and_stops_it(tmp_path):
    """The whole launcher, in a copy of its own, with a stand-in for uv that answers Streamlit's
    health check: the first start starts a page in the background, the second finds it, --stop
    stops it."""
    copy = tmp_path / "copy"
    copy.mkdir()
    shutil.copy(LAUNCHER, copy / "launch.pyw")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    uv = bin_ / "uv"
    uv.write_text(f"""#!{sys.executable}
import http.server, sys
args = sys.argv[1:]
if "streamlit" in args:
    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/_stcore/health" else 404)
            self.end_headers()
            self.wfile.write(b"ok")
        def log_message(self, *args):
            pass
    http.server.HTTPServer(("127.0.0.1", int(args[args.index("--server.port") + 1])), Health).serve_forever()
""", encoding="utf-8")
    uv.chmod(0o755)
    port = free_port()
    env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "LOCALAPPDATA": str(tmp_path / "local"),
           "PF_PORT": str(port), "PF_NO_BROWSER": "1", "PF_NO_UPDATE": "1",
           "HOME": str(tmp_path / "home")}  # the launcher puts ~/.local/bin first, where uv's installer puts uv
    pidfile = copy / ".page.pid"

    def launch(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(copy / "launch.pyw"), *args], env=env, capture_output=True,
                              text=True, timeout=60)

    try:
        first = launch()
        assert first.returncode == 0, first.stderr
        assert first.stdout.strip() == f"http://localhost:{port}/"
        pid, recorded_port = map(int, pidfile.read_text(encoding="utf-8").split())
        assert recorded_port == port

        again = launch()
        assert again.stdout.strip() == f"http://localhost:{port}/"
        assert pidfile.read_text(encoding="utf-8").split()[0] == str(pid)  # the same page, not a second one

        stopped = launch("--stop")
        assert stopped.stdout.strip() == f"Stopped the page on port {port}."
        assert not pidfile.exists()
        launcher = load_launcher(copy / "launch.pyw")
        for _ in range(50):
            if not launcher.answers(port, 0.2):
                break
            time.sleep(0.1)
        assert not launcher.answers(port, 0.2)
        assert launch("--stop").stdout.strip() == "This copy's page isn't running."
        assert "starting on port" in (tmp_path / "local" / "Personal Finance" / "Personal Finance.log").read_text(encoding="utf-8")
    finally:
        if pidfile.exists():
            os.kill(int(pidfile.read_text(encoding="utf-8").split()[0]), 15)


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    """launch.pyw, its record and log in a temporary folder, with uv found and no waiting."""
    module = load_launcher()
    monkeypatch.setattr(module, "PIDFILE", tmp_path / ".page.pid")
    monkeypatch.setattr(module, "LOG", tmp_path / "logs" / "Personal Finance.log")
    monkeypatch.setattr(module.shutil, "which", lambda name, path=None: "uv")
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(module, "notify", lambda text: None)
    module.LOG.parent.mkdir(parents=True)
    return module


def test_a_second_click_waits_for_the_page_the_first_is_starting(launcher, monkeypatch):
    """A record from moments ago whose process runs but doesn't answer yet is a page still
    starting: it's waited for and opened, never started a second time."""
    launcher.record(os.getpid(), 8599)
    answers = iter([False, False, False, True])
    monkeypatch.setattr(launcher, "answers", lambda port, timeout=2: next(answers))
    opened = []
    monkeypatch.setattr(launcher, "open_page", opened.append)
    monkeypatch.setattr(launcher, "start_on", lambda *args: pytest.fail("started a second page"))
    assert launcher.launch([]) == 0 and opened == [8599]


def test_an_old_record_of_a_page_that_doesnt_answer_starts_a_new_one(launcher, monkeypatch):
    """An old record whose pid now belongs to something else (say, after a restart of Windows)."""
    launcher.record(os.getpid(), 8599)
    os.utime(launcher.PIDFILE, (time.time() - 3600, time.time() - 3600))
    monkeypatch.setattr(launcher, "answers", lambda port, timeout=2: False)
    monkeypatch.setattr(launcher, "listening", lambda port: port == launcher.FIRST_PORT)  # something else has 8501
    monkeypatch.setattr(launcher, "update_copy", lambda uv, env: None)
    started, opened = [], []
    monkeypatch.setattr(launcher, "start_on", lambda port, env: started.append(port))
    monkeypatch.setattr(launcher, "open_page", opened.append)
    assert launcher.launch([]) == 0
    assert started == opened == [launcher.FIRST_PORT + 1]
    assert not launcher.PIDFILE.exists()


def test_a_page_that_is_slow_to_answer_is_opened_not_started_twice(launcher, monkeypatch):
    launcher.record(4242, 8501)
    os.utime(launcher.PIDFILE, (time.time() - 3600, time.time() - 3600))
    monkeypatch.setattr(launcher, "alive", lambda pid: True)
    monkeypatch.setattr(launcher, "answers", lambda port, timeout=2: port == 8501 and timeout >= 10)
    opened = []
    monkeypatch.setattr(launcher, "open_page", opened.append)
    for other in ("spawn", "update_copy"):
        monkeypatch.setattr(launcher, other, lambda *args, **settings: pytest.fail("started a second page"))
    assert launcher.launch([]) == 0 and opened == [8501]


def click(launcher, monkeypatch) -> tuple[list, list]:
    """A click with every port free, whose page would start at once: the ports started and opened."""
    started, opened = [], []

    def start_on(port, env):
        started.append(port)
        launcher.record(4242, port)

    monkeypatch.setattr(launcher, "listening", lambda port: False)
    monkeypatch.setattr(launcher, "start_on", start_on)
    monkeypatch.setattr(launcher, "open_page", opened.append)
    return started, opened


def test_a_click_during_the_update_waits_for_the_page_the_first_click_starts(launcher, monkeypatch):
    """The first click's record says it is updating until its page has a port, here not the first
    one. What answers on the first port meanwhile is another program, and is never opened."""
    started, opened = click(launcher, monkeypatch)
    launcher.record(os.getpid(), launcher.FIRST_PORT, launcher.UPDATING)
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            launcher.record(os.getpid(), 8599)

    monkeypatch.setattr(launcher.time, "sleep", sleep)
    monkeypatch.setattr(launcher, "answers", lambda port, timeout=2: True)
    monkeypatch.setattr(launcher, "update_copy", lambda uv, env: pytest.fail("updated a second time"))
    assert launcher.launch([]) == 0
    assert started == [] and opened == [8599] and len(waits) == 3


def test_a_click_marks_its_update_and_leaves_no_mark_when_it_fails(launcher, monkeypatch):
    started, opened = click(launcher, monkeypatch)
    marks = []
    monkeypatch.setattr(launcher, "update_copy", lambda uv, env: marks.append(
        (launcher.updating(), launcher.recorded())))
    assert launcher.launch([]) == 0
    assert marks == [(os.getpid(), None)] and started == opened == [launcher.FIRST_PORT]
    assert launcher.recorded() == (4242, launcher.FIRST_PORT)

    launcher.forget()
    monkeypatch.setattr(launcher, "listening", lambda port: True)
    with pytest.raises(SystemExit):
        launcher.launch([])
    assert len(marks) == 2 and not launcher.PIDFILE.exists()


def test_stop_during_the_update_keeps_the_page_from_starting(launcher, monkeypatch, capsys):
    """--stop takes the record away, which the launcher sees after its update; the launcher isn't
    ended, since that would cut the update short."""
    started, _ = click(launcher, monkeypatch)
    monkeypatch.setattr(launcher, "stop", lambda pid: pytest.fail("ended the launcher"))
    monkeypatch.setattr(launcher, "update_copy", lambda uv, env: launcher.stop_page())
    with pytest.raises(SystemExit) as stopped:
        launcher.launch([])
    printed = capsys.readouterr()
    assert stopped.value.code == 1 and "was stopped before it started" in printed.err
    assert printed.out == "Stopped a page that was still getting ready.\n"
    assert started == [] and not launcher.PIDFILE.exists()


def test_a_click_whose_record_another_click_took_over_opens_that_ones_page(launcher, monkeypatch):
    """Two clicks at the same moment: nobody stopped the page, so the first waits for the second's."""
    started, opened = click(launcher, monkeypatch)
    other = os.getppid()
    monkeypatch.setattr(launcher, "alive", lambda pid: True)
    monkeypatch.setattr(launcher, "answers", lambda port, timeout=2: True)
    monkeypatch.setattr(launcher, "update_copy", lambda uv, env: launcher.record(other, 8501, launcher.UPDATING))
    monkeypatch.setattr(launcher.time, "sleep", lambda seconds: launcher.record(other, 8599))
    assert launcher.launch([]) == 0
    assert started == [] and opened == [8599]


@pytest.mark.parametrize("args, runs", [([], True), ([str(os.getpid())], True), (["999999999"], False)])
def test_the_page_starts_only_while_its_launchers_record_is_there(launcher, monkeypatch, args, runs):
    """--stop can come after the launcher's last look. A launcher from before an update names no pid."""
    click(launcher, monkeypatch)
    served = []
    monkeypatch.setattr(launcher, "serve", lambda port, uv, env: served.append(port))
    launcher.record(os.getpid(), 8501, launcher.UPDATING)
    assert launcher.launch(["--serve", "8501", *args]) == 0
    assert served == ([8501] if runs else [])


def test_a_mark_that_grows_old_while_a_click_waits_holds_it_up_no_longer(launcher, monkeypatch):
    """The pid in a mark left behind can be another program's now."""
    started, opened = click(launcher, monkeypatch)
    launcher.record(os.getpid(), launcher.FIRST_PORT, launcher.UPDATING)
    monkeypatch.setattr(launcher.time, "sleep", lambda seconds: os.utime(launcher.PIDFILE, (1, 1)))
    assert launcher.launch([]) == 0
    assert started == opened == [launcher.FIRST_PORT]


def test_a_click_that_waits_for_an_update_says_so_when_no_page_comes_of_it(launcher, monkeypatch, capsys):
    started, _ = click(launcher, monkeypatch)
    launcher.record(os.getpid(), launcher.FIRST_PORT, launcher.UPDATING)
    monkeypatch.setattr(launcher.time, "sleep", lambda seconds: launcher.forget())
    with pytest.raises(SystemExit):
        launcher.launch([])
    assert "The page didn't start" in capsys.readouterr().err and started == []


@pytest.mark.parametrize("old", ["its launcher is gone", "it is an hour old"])
def test_a_mark_left_behind_holds_up_no_later_start(launcher, monkeypatch, old):
    """A launcher that was ended leaves its mark, whose number may be another program's by now."""
    started, opened = click(launcher, monkeypatch)
    launcher.record(5151, launcher.FIRST_PORT, launcher.UPDATING)
    if old == "it is an hour old":
        os.utime(launcher.PIDFILE, (time.time() - 3600, time.time() - 3600))
    monkeypatch.setattr(launcher, "alive", lambda pid: pid == os.getpid() or old == "it is an hour old")
    monkeypatch.setattr(launcher, "update_copy", lambda uv, env: None)
    monkeypatch.setattr(launcher.time, "sleep", lambda seconds: pytest.fail("waited"))
    assert launcher.launch([]) == 0 and started == opened == [launcher.FIRST_PORT]


def test_a_program_that_doesnt_speak_http_is_no_page(launcher):
    """An old record's port may belong to such a program by now: it answers, but not as a page."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        def greet():
            connection, _ = server.accept()
            with connection:
                connection.recv(1000)
                connection.sendall(b"220 ready\r\n")

        greeter = threading.Thread(target=greet)
        greeter.start()
        assert launcher.answers(server.getsockname()[1]) is False
        greeter.join(timeout=10)


class Page:
    """A stand-in for the page's process: it keeps running until stopped, or stops after `runs`
    minutes by itself."""
    pid = 4242

    def __init__(self, runs: int | None = None):
        self.minutes, self.runs, self.stopped = 0, runs, False

    def wait(self, timeout=None):
        if self.stopped or (self.runs is not None and self.minutes >= self.runs):
            return 0
        self.minutes += 1
        raise subprocess.TimeoutExpired("uv", timeout)


def test_the_watcher_stops_a_page_twenty_minutes_after_its_last_tab_closes(launcher, monkeypatch):
    page = Page()
    tabs = iter([1] * 5 + [0] * 30)
    monkeypatch.setattr(launcher, "spawn", lambda arguments, env, flags=0: page)
    monkeypatch.setattr(launcher, "draw_icon", lambda uv, env: None)
    monkeypatch.setattr(launcher, "connections", lambda port: next(tabs))
    monkeypatch.setattr(launcher, "stop", lambda pid: setattr(page, "stopped", True))
    launcher.serve(8501, "uv", {})
    assert page.stopped and page.minutes == 5 + 20
    assert not launcher.PIDFILE.exists()
    assert "no open tabs for 20 minutes: stopping" in launcher.LOG.read_text(encoding="utf-8")


def test_the_watcher_ends_with_its_page_and_leaves_a_newer_pages_record(launcher, monkeypatch):
    """After an update's restart the old page ends; a page started since keeps its record."""
    page = Page(runs=3)

    def newer_page_starts(uv, env):
        launcher.record(5151, 8501)

    monkeypatch.setattr(launcher, "spawn", lambda arguments, env, flags=0: page)
    monkeypatch.setattr(launcher, "draw_icon", newer_page_starts)
    monkeypatch.setattr(launcher, "connections", lambda port: 1)
    launcher.serve(8501, "uv", {})
    assert page.minutes == 3 and not page.stopped
    assert launcher.recorded() == (5151, 8501)


def held_open(launcher, monkeypatch, times: int, then_removed: bool = False) -> list:
    """The record as Windows treats a file another process has open: deleting it fails with a
    sharing violation (WinError 32) the first `times` tries. With `then_removed`, the process
    holding it removes it once it lets go, as a watcher does its own page's. Returns the tries."""
    unlink = Path.unlink
    tries = []

    def held(path, missing_ok=False):
        if path == launcher.PIDFILE:
            tries.append(path)
            if len(tries) <= times:
                if then_removed and len(tries) == times:
                    unlink(path)
                raise PermissionError(13, "The process cannot access the file because it is being used by "
                                          "another process", str(path), 32)
        return unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)
    return tries


def test_stop_leaves_the_process_that_has_an_old_records_number_now(launcher, monkeypatch, capsys):
    """.page.pid outlives a crash or a restart of Windows, and its pid may then be another program's."""
    launcher.record(4242, 8501)
    monkeypatch.setattr(launcher, "alive", lambda pid: True)
    stopped = []
    monkeypatch.setattr(launcher, "stop", stopped.append)
    monkeypatch.setattr(launcher, "answers", lambda port, timeout=2: False)
    os.utime(launcher.PIDFILE, (time.time() - 3600, time.time() - 3600))
    assert launcher.launch(["--stop"]) == 0
    assert capsys.readouterr().out == "This copy's page isn't running.\n"
    assert stopped == [] and not launcher.PIDFILE.exists()

    launcher.record(4242, 8501)  # as old, but the page answers, if slowly: it's stopped
    os.utime(launcher.PIDFILE, (time.time() - 3600, time.time() - 3600))
    monkeypatch.setattr(launcher, "answers", lambda port, timeout=2: port == 8501 and timeout >= 10)
    assert launcher.launch(["--stop"]) == 0
    assert stopped == [4242] and not launcher.PIDFILE.exists()


@pytest.mark.parametrize("then_removed", [False, True], ids=["--stop removes it", "the watcher removes it"])
def test_stop_waits_out_the_watcher_reading_the_record(launcher, monkeypatch, capsys, then_removed):
    """--stop ends the page; its watcher reads the record as the page ends, and on Windows --stop's
    own removal of it fails while it does (a v1.30 CI run failed so). --stop waits that out, still
    says it stopped the page, exits 0, and leaves no record, whichever side removes it."""
    launcher.record(4242, 8501)
    tries = held_open(launcher, monkeypatch, 1, then_removed)
    monkeypatch.setattr(launcher, "alive", lambda pid: True)
    stopped = []
    monkeypatch.setattr(launcher, "stop", stopped.append)
    assert launcher.main(["--stop"]) == 0
    printed = capsys.readouterr()
    assert printed.out == "Stopped the page on port 8501.\n" and printed.err == ""
    assert stopped == [4242] and len(tries) == 2
    assert not launcher.PIDFILE.exists()


def test_the_watcher_waits_out_a_launcher_reading_the_record(launcher, monkeypatch):
    """The other way round: the page ends just as a click's launcher reads the record. The watcher
    has no console, so a failure would be a message box; it waits that out and removes the record."""
    page = Page(runs=2)
    monkeypatch.setattr(launcher, "spawn", lambda arguments, env, flags=0: page)
    monkeypatch.setattr(launcher, "draw_icon", lambda uv, env: None)
    monkeypatch.setattr(launcher, "connections", lambda port: 1)
    tries = held_open(launcher, monkeypatch, 1)
    launcher.serve(8501, "uv", {})
    assert len(tries) == 2 and not launcher.PIDFILE.exists()


def test_a_record_held_for_good_is_left_and_the_log_says_so(launcher, monkeypatch, capsys):
    """Held past a couple of seconds, it's not a read: the record is left (a stale one is harmless:
    the next start finds its page gone) rather than failing --stop."""
    launcher.record(4242, 8501)
    held_open(launcher, monkeypatch, 1000)
    slept = []
    monkeypatch.setattr(launcher.time, "sleep", slept.append)
    monkeypatch.setattr(launcher, "alive", lambda pid: False)
    assert launcher.main(["--stop"]) == 0
    assert capsys.readouterr().out == "This copy's page isn't running.\n"
    assert 1 <= sum(slept) <= 3
    assert launcher.PIDFILE.exists()
    assert "stayed in use by another process, so it was left" in launcher.LOG.read_text(encoding="utf-8")


def test_the_launcher_says_what_to_do_without_uv(launcher, monkeypatch, capsys):
    monkeypatch.setattr(launcher.shutil, "which", lambda name, path=None: None)
    with pytest.raises(SystemExit) as stopped:
        launcher.launch([])
    assert stopped.value.code == 1
    assert "needs uv" in capsys.readouterr().err


def test_the_launcher_finds_uv_and_git_where_their_installers_put_them(launcher, monkeypatch, tmp_path):
    """A shortcut's PATH is from when Windows signed in, perhaps before the installer ran."""
    for folder in [".local/bin", "AppData/Local/Programs/MinGit/cmd"]:
        (tmp_path / folder).mkdir(parents=True)
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launcher, "LOCAL", tmp_path / "AppData" / "Local")
    env = launcher.environment()
    assert env["PATH"].split(os.pathsep)[:2] == [str(tmp_path / ".local" / "bin"),
                                                 str(tmp_path / "AppData" / "Local" / "Programs" / "MinGit" / "cmd")]
    assert env["PYTHONUTF8"] == "1"


# ---------------------------------------------------------------- the rest

def test_icon_py_writes_a_windows_icon_with_each_size_as_a_png():
    data = icon.ico()
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind, count) == (0, 1, len(icon.ICO_SIZES))
    for index, size in enumerate(icon.ICO_SIZES):
        width, height, _, _, planes, bits, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * index)
        assert width == height == size % 256 and (planes, bits) == (1, 32)
        image = data[offset:offset + length]
        assert image.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack_from(">II", image, 16) == (size, size)  # IHDR's width and height
    assert offset + length == len(data)


def dashboard_functions(*names: str, **namespace) -> dict:
    """Some of dashboard.py's functions, compiled from its source alone against stand-ins: importing
    it would run the page."""
    tree = ast.parse((ROOT / "dashboard.py").read_text(encoding="utf-8"))
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=body, type_ignores=[]), "dashboard.py", "exec"), namespace)
    return namespace


def test_the_page_restarts_under_the_windows_launcher(tmp_path):
    """On Windows (no os.getuid, no launchctl, no ps, no /bin/sh), the Update button's restart
    starts a fresh launch.pyw under pythonw.exe, two seconds on and opening no tab, then ends
    this page."""
    (tmp_path / ".page.pid").write_text("4242 8501\n", encoding="utf-8")
    scripts = tmp_path / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "pythonw.exe").touch()
    started, timers = [], []
    # launch.pyw records the uv run it starts; the page's Python is that uv's child
    fake_os = types.SimpleNamespace(name="nt", environ={"PATH": "x"}, getpid=lambda: 99, getppid=lambda: 4242,
                                    kill=lambda pid, sig: None)
    fake_subprocess = types.SimpleNamespace(
        DEVNULL=-3, DETACHED_PROCESS=8, CREATE_NEW_PROCESS_GROUP=512, SubprocessError=subprocess.SubprocessError,
        run=lambda *args, **kwargs: pytest.fail(f"ran {args[0]}"),
        Popen=lambda args, **kwargs: started.append((args, kwargs)))
    fake_threading = types.SimpleNamespace(Timer=lambda delay, action: types.SimpleNamespace(
        start=lambda: timers.append(delay)))
    found = dashboard_functions("how_started", "restart_page", os=fake_os, subprocess=fake_subprocess,
                                threading=fake_threading, signal=types.SimpleNamespace(SIGTERM=15), ROOT=tmp_path,
                                Path=Path, sys=types.SimpleNamespace(executable=str(scripts / "python.exe")))
    assert found["restart_page"]() == "launcher"
    [(args, kwargs)] = started
    assert args == [str(scripts / "pythonw.exe"), str(tmp_path / "launch.pyw"), "--after", "2"]
    assert kwargs["env"]["PF_NO_BROWSER"] == "1" and kwargs["creationflags"] == 8 | 512
    assert not (tmp_path / ".page.pid").exists()
    assert timers == [1.0]


def test_a_copy_moved_to_a_server_opens_the_page_there(launcher, monkeypatch, tmp_path):
    """After the move, server.url in the data folder sends the shortcut and the link to the
    server's page, without uv or a page here. Notepad's BOM and line ending are fine."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "server.url").write_text("﻿https://finance.example.ts.net\r\n", encoding="utf-8")
    monkeypatch.setenv("FINANCE_DATA_DIR", str(data))
    monkeypatch.setattr(launcher.shutil, "which", lambda name, path=None: pytest.fail("looked for uv"))
    monkeypatch.setattr(launcher, "start_on", lambda *args: pytest.fail("started a page here"))
    opened = []
    monkeypatch.setattr(launcher, "open_url", lambda url, failed: opened.append(url))
    assert launcher.launch([]) == 0 and opened == ["https://finance.example.ts.net"]


@pytest.mark.parametrize("address", ["http://finance.example.ts.net", "https://"])
def test_a_server_address_that_isnt_https_is_refused_with_the_way_back(launcher, monkeypatch, tmp_path, capsys, address):
    data = tmp_path / "data"
    data.mkdir()
    (data / "server.url").write_text(address, encoding="utf-8")
    monkeypatch.setenv("FINANCE_DATA_DIR", str(data))
    with pytest.raises(SystemExit) as stopped:
        launcher.launch([])
    assert stopped.value.code == 1
    assert "starting https://" in capsys.readouterr().err


def test_with_no_server_address_the_page_runs_here(launcher, monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCE_DATA_DIR", str(tmp_path / "data"))   # no such folder, so no server.url
    assert launcher.server_address() is None
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "server.url").write_text("\n", encoding="utf-8")   # empty: as if absent
    assert launcher.server_address() is None


def test_stop_still_stops_this_copys_page_after_the_move(launcher, monkeypatch, tmp_path, capsys):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "server.url").write_text("https://finance.example.ts.net\n", encoding="utf-8")
    monkeypatch.setenv("FINANCE_DATA_DIR", str(tmp_path / "data"))
    launcher.record(4242, 8501)
    monkeypatch.setattr(launcher, "alive", lambda pid: True)
    stopped = []
    monkeypatch.setattr(launcher, "stop", stopped.append)
    assert launcher.launch(["--stop"]) == 0
    assert capsys.readouterr().out == "Stopped the page on port 8501.\n"
    assert stopped == [4242] and not launcher.PIDFILE.exists()
