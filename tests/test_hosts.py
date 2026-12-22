"""Tests for hosts.py: the names the page answers, which the launchers and the server image pass to
Streamlit. All names are made up."""

import hosts


def test_the_page_answers_only_the_hosts_it_is_reached_by(monkeypatch):
    import tomllib
    from pathlib import Path

    from streamlit.web.server.starlette import starlette_websocket

    config = tomllib.loads((Path(__file__).resolve().parent.parent / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    monkeypatch.setattr(starlette_websocket.config, "get_option", lambda name: config["server"]["allowedHosts"])
    for host in ("localhost:8501", "127.0.0.1:8502", "[::1]:8501"):
        assert starlette_websocket.is_host_allowed(host), host
    for host in ("rebind.example.com:8501", "localhost.example.com", "finance.example-tailnet.ts.net", None):
        assert not starlette_websocket.is_host_allowed(host), host


def test_the_page_also_answers_the_names_a_server_sets():
    base = ["localhost", "127.0.0.1", "::1"]
    assert hosts.allowed_hosts({}) == base  # nothing set: config.toml's list alone
    assert hosts.allowed_hosts({"FINANCE_ALLOWED_HOSTS": "finance.example.com, other.example.com"}) == [
        *base, "finance.example.com", "other.example.com"]
    assert hosts.allowed_hosts({"FINANCE_ALLOWED_HOSTS": "finance.example.com localhost"}) == [
        *base, "finance.example.com"]  # no name twice


def test_hosts_prints_one_line_for_the_launchers(monkeypatch, capsys):
    monkeypatch.setenv("FINANCE_ALLOWED_HOSTS", "finance.example.com")
    assert hosts.main() == 0
    assert capsys.readouterr().out == "localhost 127.0.0.1 ::1 finance.example.com\n"


def test_streamlit_takes_the_hosts_the_launchers_pass_whole(monkeypatch, tmp_path):
    """The launchers and the Dockerfile pass STREAMLIT_SERVER_ALLOWED_HOSTS, which Streamlit splits on
    spaces and which replaces config.toml's list, so config.toml's names must be in it."""
    from click.testing import CliRunner
    from streamlit import config as streamlit_config
    from streamlit.web import cli

    (tmp_path / "page.py").write_text("")
    seen = []
    monkeypatch.setattr(streamlit_config, "_config_options", None)  # put back when the test ends

    def stop():  # the first thing after the options load: record them, and don't start a server
        seen.append(streamlit_config.get_option("server.allowedHosts"))
        raise SystemExit(0)

    monkeypatch.setattr(cli, "check_credentials", stop)
    monkeypatch.setenv("STREAMLIT_SERVER_ALLOWED_HOSTS", "localhost 127.0.0.1 ::1 finance.example.com")
    monkeypatch.chdir(hosts.ROOT)  # where config.toml is found
    CliRunner().invoke(cli.main, ["run", str(tmp_path / "page.py")])
    assert list(seen[0]) == ["localhost", "127.0.0.1", "::1", "finance.example.com"]
