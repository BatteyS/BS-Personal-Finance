"""Tests for phone_cleanup.py, which takes down what phone access left on a Mac. launchctl, Tailscale,
the home folder and Streamlit's static folder are all stood in: nothing real runs, and the names
are made up."""

import json
import subprocess

import pytest

import config
import phone_cleanup

HOST = "mymac.example-tailnet.ts.net"


def serving(proxy="http://127.0.0.1:8501", funnel=False, **more):
    handlers = {"/": {"Proxy": proxy}, **more}
    return {"Web": {f"{HOST}:443": {"Handlers": handlers}}, "AllowFunnel": {f"{HOST}:443": funnel}}


class Mac:
    """A made-up Mac: its launchd, its Tailscale and its folders; `log` is what was run, in order."""

    def __init__(self, monkeypatch, tmp_path, plist=True, loaded=None, serve=None, tailscale_found=True,
                 tailscale_works=True, phone_json=True, static=True):
        self.log: list[str] = []
        self.home = tmp_path / "home"
        self.loaded = plist if loaded is None else loaded
        self.serve = serve
        self.works = tailscale_works
        self.listening: set[int] = set()  # ports something is listening on; no real socket is opened
        data = tmp_path / "data"
        data.mkdir()
        if phone_json:
            (data / "phone.json").write_text(json.dumps({"host": HOST, "login": "pat@example.com", "port": 8501}))
        self.static = tmp_path / "static"
        self.static.mkdir()
        if plist:
            phone_cleanup.plist_path(self.home).parent.mkdir(parents=True)
            phone_cleanup.plist_path(self.home).write_bytes(phone_cleanup.plistlib.dumps(
                {"ProgramArguments": ["/bin/sh", "launch.sh", "--serve-always", "8501"]}))
        monkeypatch.setattr(config, "DATA_DIR", data)
        monkeypatch.setattr(phone_cleanup.sys, "platform", "darwin")
        monkeypatch.setattr(phone_cleanup.os, "getuid", lambda: 501, raising=False)  # Windows has none
        monkeypatch.setattr(phone_cleanup, "launchctl", self.launchctl)
        monkeypatch.setattr(phone_cleanup, "tailscale", self.tailscale)
        monkeypatch.setattr(phone_cleanup, "port_in_use", lambda port: port in self.listening)
        monkeypatch.setattr(phone_cleanup, "find_tailscale", lambda: "/bin/tailscale" if tailscale_found else None)
        monkeypatch.setattr(phone_cleanup.icon, "streamlit_static", lambda: self.static if static else None)
        monkeypatch.setattr(phone_cleanup.Path, "home", lambda: self.home)

    def launchctl(self, *args):
        self.log.append("launchctl " + " ".join(args[:1]))
        if args[0] == "print":
            return subprocess.CompletedProcess(args, 0 if self.loaded else 113, "", "")
        if args[0] == "bootout":
            assert not phone_cleanup.plist_path(self.home).exists(), "the file goes before the job"
            self.loaded = False
        return subprocess.CompletedProcess(args, 0, "", "")

    def tailscale(self, cli, *args):
        if not self.works:
            return None
        if args[:3] == ("serve", "status", "--json"):
            return self.serve
        self.log.append("tailscale " + " ".join(args))
        self.serve = {}  # turned off
        return {}

    def run(self):
        return phone_cleanup.run(self.home)


def test_nothing_is_run_where_phone_access_was_never_on(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, plist=False, serve=serving())
    assert mac.run() == []
    assert mac.log == ["launchctl print"]  # asked once; no Tailscale, no bootout


def test_the_agent_file_goes_before_the_job_and_the_job_goes_last(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving())
    said = mac.run()
    assert mac.log == ["tailscale serve --https=443 off", "launchctl bootout"]
    assert not phone_cleanup.plist_path(mac.home).exists() and not mac.loaded
    assert said == [phone_cleanup.DONE]


def test_a_job_loaded_without_its_file_is_taken_down_too(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, plist=False, loaded=True, serve={})
    mac.run()
    assert mac.log == ["launchctl print", "launchctl bootout"] and not mac.loaded


def test_other_paths_on_the_address_survive(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving(**{"/other": {"Proxy": "http://127.0.0.1:9000"}}))
    mac.run()
    assert mac.log[0] == "tailscale serve --https=443 --set-path=/ off"


@pytest.mark.parametrize("serve", [
    serving(proxy="http://192.168.1.5:8501"),            # forwarding to another machine
    serving(proxy="https://example.com"),
    serving(funnel=True),                                # on the internet: not ours to change
    {"Web": {"other.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8501"}}}}},  # another name
    {},
])
def test_tailscale_is_left_alone_unless_it_forwards_to_a_page_on_this_mac(monkeypatch, tmp_path, serve):
    mac = Mac(monkeypatch, tmp_path, serve=serve)
    mac.run()
    assert mac.log == ["launchctl bootout"] and not mac.loaded  # still removed, Tailscale untouched


def test_tailscale_being_off_says_the_one_command_and_still_removes_the_agent(monkeypatch, tmp_path, capsys):
    mac = Mac(monkeypatch, tmp_path, tailscale_works=False)
    said = mac.run()
    assert mac.log == ["launchctl bootout"] and not mac.loaded
    assert "tailscale serve --https=443 off" in said[0]
    assert "tailscale serve --https=443 off" in capsys.readouterr().out


def test_no_tailscale_on_the_mac_is_nothing_to_take_down(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, tailscale_found=False)
    assert mac.run() == [phone_cleanup.DONE_AGENT_ONLY]  # and no claim about an address


def test_a_failed_turn_off_is_said(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving())
    monkeypatch.setattr(mac, "tailscale", lambda cli, *a: mac.serve if a[:2] == ("serve", "status") else {})
    monkeypatch.setattr(phone_cleanup, "tailscale", mac.tailscale)
    said = mac.run()
    assert "still forwards" in said[0] and not mac.loaded


def test_phone_json_stays_and_a_second_run_does_nothing(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving())
    before = (config.DATA_DIR / "phone.json").read_bytes()
    mac.run()
    assert (config.DATA_DIR / "phone.json").read_bytes() == before
    mac.log.clear()
    assert mac.run() == [] and mac.log == ["launchctl print"]


def test_the_host_comes_from_tailscale_when_there_is_no_phone_json(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving(), phone_json=False)
    original = mac.tailscale
    monkeypatch.setattr(phone_cleanup, "tailscale", lambda cli, *a: (
        {"Self": {"DNSName": HOST + "."}} if a[:2] == ("status", "--json") else original(cli, *a)))
    mac.run()
    assert mac.log[0] == "tailscale serve --https=443 off"


def test_only_the_old_service_worker_is_removed(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, plist=False)
    worker = mac.static / "sw.js"
    worker.write_text(phone_cleanup.OLD_WORKER + "\nself.addEventListener(...)\n")
    mac.run()
    assert not worker.exists()
    worker.write_text("// someone else's worker\n")
    mac.run()
    assert worker.read_text() == "// someone else's worker\n"


def test_off_a_mac_only_the_service_worker_step_runs(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving())
    monkeypatch.setattr(phone_cleanup.sys, "platform", "win32")
    (mac.static / "sw.js").write_text(phone_cleanup.OLD_WORKER + "\n")
    assert mac.run() == [] and mac.log == []
    assert not (mac.static / "sw.js").exists()


def test_a_proxy_to_another_apps_port_is_left_alone(monkeypatch, tmp_path):
    """The job search tool's phone access can take over the same address; its port isn't ours."""
    mac = Mac(monkeypatch, tmp_path, serve=serving(proxy="http://127.0.0.1:8443"))
    mac.listening = {8443}
    said = mac.run()
    assert mac.log == ["launchctl bootout"] and not mac.loaded
    assert mac.serve == serving(proxy="http://127.0.0.1:8443")
    assert said == [
        f"Tailscale forwards {HOST} to port 8443 on this Mac, not the old page's 8501, so it was left: "
        "if that is a Personal Finance page, turn it off with: tailscale serve --https=443 off",
        phone_cleanup.DONE_AGENT_ONLY]
    assert not any("took down its Tailscale address" in line for line in said)


def test_a_proxy_to_another_port_with_nothing_listening_is_turned_off(monkeypatch, tmp_path):
    """A dead mapping (the page it pointed at has stopped) is the old page's address like any other."""
    mac = Mac(monkeypatch, tmp_path, serve=serving(proxy="http://127.0.0.1:5103"))
    said = mac.run()
    assert mac.log == ["tailscale serve --https=443 off", "launchctl bootout"] and mac.serve == {}
    assert said == [phone_cleanup.DONE]


def test_the_summary_claims_the_address_only_when_it_was_taken_down(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve={})  # nothing forwarded: nothing to take down
    assert mac.run() == [phone_cleanup.DONE_AGENT_ONLY]


def test_the_port_comes_from_the_agents_file_before_phone_json(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving(proxy="http://127.0.0.1:8600"))
    phone_cleanup.plist_path(mac.home).write_bytes(phone_cleanup.plistlib.dumps(
        {"ProgramArguments": ["/bin/sh", "launch.sh", "--serve-always", "8600"]}))
    assert phone_cleanup.page_port(mac.home) == 8600
    mac.run()
    assert mac.log[0] == "tailscale serve --https=443 off"


def test_when_the_port_cant_be_found_the_address_is_left_and_the_command_said(monkeypatch, tmp_path):
    mac = Mac(monkeypatch, tmp_path, serve=serving())
    phone_cleanup.plist_path(mac.home).write_text("<plist/>")
    (config.DATA_DIR / "phone.json").write_text(json.dumps({"host": HOST}))
    said = mac.run()
    assert mac.log == ["launchctl bootout"] and mac.serve == serving()
    assert "tailscale serve --https=443 off" in said[0] and not mac.loaded
