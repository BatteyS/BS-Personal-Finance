"""Tests for a page that is older than its files, and for how a page restarts.

A page whose copy moved under it (a pull in Terminal, Flightdeck bringing the checkout up to date,
Update pressed on another page) shows a Restart button rather than crashing, and a restart acts on
this page's own process, never another page's. The restart functions are compiled from
dashboard.py's source against stand-ins, as tests/test_windows.py does, so no test can signal a
real process or touch phone access's real LaunchAgent; the page itself runs under AppTest on an
empty data folder.
"""

import ast
import contextlib
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
AGENT = "io.github.batteys.bs-personal-finance.page"


def dashboard_functions(*names: str, **namespace) -> dict:
    """Some of dashboard.py's functions, compiled from its source alone against stand-ins: importing
    it would run the page."""
    tree = ast.parse((ROOT / "dashboard.py").read_text(encoding="utf-8"))
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in body} == set(names)
    exec(compile(ast.Module(body=body, type_ignores=[]), "dashboard.py", "exec"), namespace)
    return namespace


# ---------------------------------------------------------------- which page this is

def mac(tmp_path: Path, agent: int | None = None, recorded: int | None = None, pid: int = 900, ppid: int = 800):
    """dashboard.py's restart functions on a made-up Mac: phone access's LaunchAgent running as
    `agent` (None: not loaded), .page.pid naming `recorded`, and this page's Python `pid`, started
    by `ppid` (uv run). What they would have done is recorded, not done."""
    did = {"killed": [], "ran": [], "started": [], "timers": [], "said": []}
    if recorded is not None:
        (tmp_path / ".page.pid").write_text(f"{recorded} 8501\n", encoding="utf-8")

    def run(args, **kwargs):
        did["ran"].append(args)
        if args[:2] == ["launchctl", "print"]:
            if agent is None:
                return subprocess.CompletedProcess(args, 113, "", "Could not find service")
            shown = f"gui/501/{AGENT} = {{\n\tactive count = 1\n\tstate = running\n\tpid = {agent}\n\trun = 4\n}}\n"
            return subprocess.CompletedProcess(args, 0, shown, "")
        if args[:3] == ["ps", "-o", "ppid="]:
            return subprocess.CompletedProcess(args, 0, "700\n", "")             # the launcher's watcher
        if args[:3] == ["ps", "-o", "command="]:
            return subprocess.CompletedProcess(args, 0, "/bin/sh launch.sh --serve 8501\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    fake_os = types.SimpleNamespace(name="posix", environ={}, getpid=lambda: pid, getppid=lambda: ppid,
                                    getuid=lambda: 501, kill=lambda process, sig: did["killed"].append(process))
    fake_subprocess = types.SimpleNamespace(run=run, Popen=lambda args, **kwargs: did["started"].append(args),
                                            DEVNULL=-3, SubprocessError=subprocess.SubprocessError)
    fake_threading = types.SimpleNamespace(Timer=lambda delay, action: types.SimpleNamespace(
        start=lambda: did["timers"].append(delay)))
    found = dashboard_functions("agent_pid", "how_started", "restart_page", "restarted",
                                os=fake_os, re=re, subprocess=fake_subprocess, threading=fake_threading,
                                signal=types.SimpleNamespace(SIGTERM=15), ROOT=tmp_path, Path=Path, sys=sys,
                                AGENT=AGENT, contextlib=contextlib,
                                st=types.SimpleNamespace(success=lambda text: did["said"].append(text)))
    return found, did


KICKSTART = ["launchctl", "kickstart", "-k", f"gui/501/{AGENT}"]


def test_phone_access_s_own_page_restarts_itself_under_launchd(tmp_path):
    """The agent runs uv run as its pid; this page's Python is its child. It stops only itself,
    after the answer is sent, and launchd starts it again."""
    found, did = mac(tmp_path, agent=800, recorded=800, ppid=800)
    assert found["how_started"]() == "phone"
    found["restarted"]("Updated.")
    assert did["timers"] == [1.0] and did["killed"] == [] and did["started"] == []
    assert KICKSTART not in did["ran"]
    assert did["said"] == ["Updated. The page is restarting; it comes back by itself in a few seconds."]


def test_a_flightdeck_page_beside_phone_access_stops_nothing_and_restarts_the_phone_s_page(tmp_path):
    """Flightdeck runs a page from the same copy while the agent runs its own: .page.pid is the
    agent's. This page is neither, so it signals no process, says how to restart it, and has
    launchd restart the phone's page so that one runs the new code."""
    found, did = mac(tmp_path, agent=500, recorded=500, pid=900, ppid=800)
    assert found["how_started"]() == "other"
    found["restarted"]("Updated.")
    assert did["killed"] == [] and did["timers"] == [] and did["started"] == []
    assert KICKSTART in did["ran"]
    assert (tmp_path / ".page.pid").read_text(encoding="utf-8") == "500 8501\n"     # the agent's record stays
    [said] = did["said"]
    assert said.startswith("Updated. This page can't restart itself") and "in Flightdeck, its Restart button" in said


def test_the_launcher_s_page_stops_itself_and_its_watcher_and_starts_a_fresh_launcher(tmp_path):
    found, did = mac(tmp_path, agent=None, recorded=800, ppid=800)
    assert found["how_started"]() == "launcher"
    found["restarted"]("Updated.")
    assert did["killed"] == [700, 800]                       # its watcher, then its own uv run
    [fresh] = did["started"]
    assert fresh[:2] == ["/bin/sh", "-c"] and fresh[-1] == str(tmp_path / "launch.sh")
    assert str(tmp_path) not in fresh[2]  # the path is an argument, not shell text
    assert not (tmp_path / ".page.pid").exists() and did["timers"] == [1.0]
    assert KICKSTART not in did["ran"]


def test_a_page_pid_naming_another_process_is_not_this_page_s(tmp_path):
    found, did = mac(tmp_path, agent=None, recorded=555, ppid=800)
    assert found["how_started"]() == "other"
    assert found["restart_page"]() == "other"
    assert did["killed"] == [] and did["started"] == [] and (tmp_path / ".page.pid").exists()


def test_a_page_started_by_hand_with_nothing_else_running(tmp_path):
    found, did = mac(tmp_path)
    assert found["how_started"]() == "other"
    found["restarted"]("Updated.")
    assert did["killed"] == [] and KICKSTART not in did["ran"]


# ---------------------------------------------------------------- noticing a stale page

def stale_check(own: set[str]):
    """dashboard.py's stale_modules over a made-up sys.modules, with nothing seen yet."""
    modules: dict[str, types.ModuleType] = {}
    found = dashboard_functions("file_stamp", "stale_modules", os=os, sys=types.SimpleNamespace(modules=modules),
                                OWN_MODULES=own, SEEN={})
    return found["stale_modules"], modules


def module_at(path: Path, name: str) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__file__ = str(path)
    return module


def test_a_module_is_stale_once_its_file_changes_after_the_page_saw_it(tmp_path):
    stale_modules, modules = stale_check({"categorize", "receipts"})
    source = tmp_path / "categorize.py"
    source.write_text("def old(): pass\n", encoding="utf-8")
    modules["categorize"] = module_at(source, "categorize")
    modules["pandas"] = module_at(tmp_path / "pandas.py", "pandas")              # not the app's: never asked about
    assert stale_modules() == []                                                  # first seen: taken as it is
    assert stale_modules() == []
    info = source.stat()
    os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))    # a pull: same size, newer
    assert stale_modules() == ["categorize"]
    modules["categorize"] = module_at(source, "categorize")                      # Streamlit's watcher reloaded it
    assert stale_modules() == []
    source.unlink()
    assert stale_modules() == ["categorize"]


def test_a_module_imported_after_a_change_is_not_stale(tmp_path):
    stale_modules, modules = stale_check({"receipts"})
    source = tmp_path / "receipts.py"
    source.write_text("x = 1\n", encoding="utf-8")
    assert stale_modules() == []                                                  # not imported yet
    source.write_text("x = 2  # changed\n", encoding="utf-8")
    modules["receipts"] = module_at(source, "receipts")
    assert stale_modules() == [] and stale_modules() == []


def test_only_errors_about_the_app_s_own_modules_count_as_stale():
    stale_code = dashboard_functions("stale_code", ModuleType=types.ModuleType,
                                     OWN_MODULES={"categorize", "receipts"})["stale_code"]
    own, other = types.ModuleType("categorize"), types.ModuleType("pandas")
    for module, expected in ((own, True), (other, False)):
        with pytest.raises(AttributeError) as caught:
            module.rule_matches
        assert stale_code(caught.value) is expected
    with pytest.raises(AttributeError) as caught:
        None.rule_matches
    assert stale_code(caught.value) is False                                       # a bug, not a stale module
    assert stale_code(ImportError("cannot import name 'rule_matches' from 'categorize'", name="categorize"))
    assert stale_code(ModuleNotFoundError("No module named 'receipts'", name="receipts"))
    assert not stale_code(ImportError("No module named 'numpy'", name="numpy"))
    assert not stale_code(KeyError("categorize"))


def test_phone_access_s_guard_comes_first_even_when_phone_py_is_stale(monkeypatch, tmp_path):
    """A request through Tailscale is never shown the Restart button when phone.py can't check it."""
    import phone
    monkeypatch.setattr(phone, "PHONE", tmp_path / "phone.json")                  # no phone access set up
    headers = {}
    namespace = dashboard_functions("refused", "stale_code", ModuleType=types.ModuleType, OWN_MODULES={"phone"},
                                    st=types.SimpleNamespace(context=types.SimpleNamespace(headers=headers)))
    assert namespace["refused"]() is None                                         # on the Mac
    headers["Tailscale-User-Login"] = "someone@example.com"
    assert namespace["refused"]() == "Phone access isn't set up on this Mac, so the page answers the Mac alone."
    monkeypatch.delattr(phone, "refusal")                                         # a phone.py from before an update
    assert "needs a restart" in namespace["refused"]()
    del headers["Tailscale-User-Login"]
    assert namespace["refused"]() is None


# ---------------------------------------------------------------- the page itself

def open_page(tmp_path, monkeypatch):
    """The page on an empty data folder, with no phone access and no word from GitHub."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    import phone
    import updates

    monkeypatch.setattr(phone, "PHONE", tmp_path / "phone.json")
    monkeypatch.setattr(updates, "check", lambda root=ROOT: None)
    st.cache_data.clear()
    return AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)


RESTART = "This page was updated while it was running, and needs a restart to use the new version."


def stale_panel(page) -> bool:
    return ([warning.value for warning in page.warning] == [RESTART]
            and [button.label for button in page.button] == ["Restart"] and not page.tabs)


def test_a_page_whose_module_changed_since_it_saw_it_offers_a_restart(tmp_path, monkeypatch):
    page = open_page(tmp_path, monkeypatch).run()
    assert not page.exception and not any(warning.value == RESTART for warning in page.warning)
    seen = sys.modules["finance_page_seen"].modules
    module, _ = seen["categorize"]
    monkeypatch.setitem(seen, "categorize", (module, (0, 0)))                     # as if its file moved on since
    page.run()
    assert not page.exception and stale_panel(page)
    assert page.caption[0].value == "(What it ran into: categorize.py changed since the page started)"


def test_an_import_from_a_module_older_than_its_file_offers_a_restart(tmp_path, monkeypatch):
    """What happened on the Mac: an old categorize in memory, and the new receipts.py importing a
    function categorize gained since. The import sits at the top of the page."""
    import categorize
    open_page(tmp_path, monkeypatch).run()                                        # everything seen as it is
    monkeypatch.delattr(categorize, "rule_matches")
    monkeypatch.delitem(sys.modules, "receipts")
    page = open_page(tmp_path, monkeypatch).run()
    assert not page.exception and stale_panel(page)
    assert "cannot import name 'rule_matches' from 'categorize'" in page.caption[0].value


def test_a_module_older_than_the_page_s_frame_offers_a_restart(tmp_path, monkeypatch):
    import tokens
    monkeypatch.delattr(tokens, "css")
    page = open_page(tmp_path, monkeypatch).run()
    assert not page.exception and stale_panel(page)


def test_a_bug_that_isn_t_a_stale_module_still_shows_as_one(tmp_path, monkeypatch):
    import tokens
    monkeypatch.setattr(tokens, "css", lambda: None.missing)
    page = open_page(tmp_path, monkeypatch).run()
    assert page.exception and not stale_panel(page)
