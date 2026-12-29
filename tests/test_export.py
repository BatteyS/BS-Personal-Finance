"""Tests for export_public.py's choice of files and its personal-data check. Nothing here is real."""

import re
import subprocess

import pytest

import export_public


def test_the_engine_is_shared_and_private_files_are_not():
    assert export_public.is_engine("dashboard.py")
    assert export_public.is_engine("tests/test_load.py")
    assert export_public.is_engine(".github/workflows/tests.yml")
    assert export_public.is_engine("tokens.py") and export_public.is_engine("assets/tokens.css")  # icon.py needs them
    for private in ("docs/spec.md", "samples/stmt.scrubbed.csv", "tests/accounts.samples.toml",
                    "tests/test_samples.py", "tests/test_export_due.py", "export_due.py", "CLAUDE.local.md",
                    "data/finance.db", "data/budget.toml", "VERSION"):
        assert not export_public.is_engine(private), private


def test_the_tracked_engine_files_include_the_code_and_leave_out_the_rest():
    if not (export_public.ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    files = export_public.engine_files()
    assert {"config.py", "dashboard.py", "README.md", "LICENSE", "accounts.example.toml"} <= set(files)
    assert not [path for path in files if path.startswith(("samples/", "docs/", "data/"))]


def test_every_root_python_file_is_in_the_engine_or_kept_private():
    """The server image and the launchers run these files, so one left out of ENGINE ships a copy that
    breaks (hosts.py, which the Dockerfile's CMD runs, was once phone.py's)."""
    if not (export_public.ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    tracked = subprocess.run(["git", "ls-files", "*.py", "*.pyw"], cwd=export_public.ROOT, capture_output=True,
                             text=True, check=True).stdout.split()
    root_files = [path for path in tracked if "/" not in path]
    kept_private = {"export_due.py"}
    assert {"hosts.py", "dashboard.py"} <= set(root_files)
    left_out = [path for path in root_files if not export_public.is_engine(path) and path not in kept_private]
    assert not left_out, left_out


def test_an_export_reads_a_commits_tree_with_its_modes():
    if not (export_public.ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    modes = export_public.tree_files("HEAD")
    assert modes["install.sh"] == "100755" and modes["dashboard.py"] == "100644"
    assert export_public.committed_texts(["pyproject.toml"], "HEAD")["pyproject.toml"].startswith("[project]")


def test_git_is_read_as_utf_8_not_the_platforms_encoding(monkeypatch):
    """On Windows the default is cp1252, which can't decode every byte of a UTF-8 file."""
    calls = []

    class Stop(Exception):
        pass

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        if command[:2] == ["git", "config"]:
            raise Stop
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(export_public.subprocess, "run", fake_run)
    export_public.git("status")
    with pytest.raises(Stop):
        export_public.personal_terms()
    assert [command[:2] for command, _ in calls] == [["git", "status"], ["git", "config"]]
    for command, kwargs in calls:
        assert kwargs.get("encoding") == "utf-8", command


def test_a_files_non_ascii_text_comes_back_from_a_commit_unchanged(monkeypatch, tmp_path):
    text = "caf\u00e9 \u2014 \u20ac5 \u201cquoted\u201d \u4e2d\u6587 \U0001f600\n"
    run = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                                       cwd=tmp_path, check=True, capture_output=True)
    run("init", "-q")
    (tmp_path / "notes.md").write_bytes(text.encode("utf-8"))
    run("add", "notes.md")
    run("commit", "-q", "-m", "x")
    monkeypatch.setattr(export_public, "ROOT", tmp_path)
    assert export_public.committed_texts(["notes.md"], "HEAD") == {"notes.md": text}


def test_emails_and_phone_numbers_are_found_but_safe_ones_pass():
    texts = {
        "a.md": "write to pat@example.com or 74278913+someone@users.noreply.github.com",
        "b.md": "call (312) 555-0100 any time",
        "c.md": "or pat.jones" + "@" + "mail.test",  # built here so the check never finds it in this file
        "d.md": "or 312-867-" + "5309",
    }
    assert export_public.scan(texts, []) == ["c.md:1: an email address", "d.md:1: a phone number"]


@pytest.mark.parametrize("written", ["(312)867-" + "5309", "(312) 867-" + "5309", "(312)-867-" + "5309", "312.867." + "5309",
                                     "+1 (312)867." + "5309"])
@pytest.mark.parametrize("after", ["", ".", ". Or write", ", or", ")"])
def test_a_phone_number_is_found_with_no_space_after_the_bracket_and_at_the_end_of_a_sentence(written, after):
    assert export_public.scan({"a.md": f"call {written}{after}\n"}, []) == ["a.md:1: a phone number"]


@pytest.mark.parametrize("fine", ["3128675309", "312-867-53091", "312.867.5309.1", "312.867.5309.12", "(312)555-0100.", "1312-867-5309"])
def test_a_number_that_is_not_written_as_a_phone_number_passes(fine):
    assert export_public.scan({"a.md": f"see {fine}\n"}, []) == []


def test_a_files_name_is_checked_as_its_lines_are():
    terms = [("an account", export_public.term_pattern("Rainy Day"))]
    texts = {"tests/rainy_day.py": "nothing\n", "assets/312-867-" + "5309.svg": "", "deploy/" + address(10, 1, 1, 1) + ".conf": "",
             "assets/pat.jones" + "@" + "mail.test.svg": "", "assets/icon@2x.png": "", "tests/test_load.py": "rainy day\n"}
    assert export_public.scan(texts, terms) == [
        "tests/rainy_day.py: its name: an account", "assets/312-867-" + "5309.svg: its name: a phone number",
        "deploy/" + address(10, 1, 1, 1) + ".conf: its name: a home-network address",
        "assets/pat.jones" + "@" + "mail.test.svg: its name: an email address", "tests/test_load.py:1: an account"]


def test_the_fidelity_names_the_page_learned_are_personal_terms_too(tmp_path):
    path = tmp_path / "accounts.toml"
    path.write_text('[[account]]\nkey = "a"\nname = "Rainy Day"\nfidelity_label = "STORMY"\n'
                    'fidelity_names = ["DRIZZLE FUND", "MIST"]\n', encoding="utf-8")
    assert export_public.account_terms(path) == ["Rainy Day", "STORMY", "DRIZZLE FUND", "MIST"]


def test_fidelitys_own_names_for_its_accounts_are_never_personal(tmp_path, monkeypatch):
    """The page records an account Fidelity calls "Individual - TOD" by that name; it says nothing
    about whose it is, so it mustn't stop an export. A nickname of your own still does."""
    path = tmp_path / "accounts.toml"
    path.write_text('[[account]]\nkey = "a"\nname = "Individual - TOD"\ninstitution = "fidelity"\nkind = "brokerage"\n'
                    'fidelity_names = ["INDIVIDUAL  - TOD", "RAINY DAY FUND"]\n', encoding="utf-8")
    personal_folder(tmp_path, monkeypatch)
    terms = [label for label, _ in export_public.personal_terms() if label.startswith("an account")]
    found = export_public.scan({"t.py": "# Individual - TOD\n# the rainy day fund\n"}, export_public.personal_terms())
    assert terms == ["an account in accounts.toml"] and found == ["t.py:2: an account in accounts.toml"]


def test_an_old_phone_json_in_the_data_folder_still_keeps_its_names_out_of_an_export(tmp_path, monkeypatch):
    """Phone access is gone, but a data folder (or a copy of a Mac's) may still hold the file it wrote."""
    import json

    path = tmp_path / "phone.json"
    path.write_text(json.dumps({"host": "mymac.example-tailnet.ts.net", "login": "pat@example.org", "port": 8501}))
    personal_folder(tmp_path, monkeypatch)
    labels = {label for label, _ in export_public.personal_terms()}
    assert {"your Mac's tailnet address", "your Mac's name on your tailnet", "your tailnet's name",
            "your Tailscale login"} <= labels
    found = export_public.scan({"t.md": "see https://mymac.example-tailnet.ts.net\n"}, export_public.personal_terms())
    assert "t.md:1: your Mac's tailnet address" in found
    path.unlink()  # no file: no such terms
    assert not {label for label, _ in export_public.personal_terms() if "Mac" in label or "tailnet" in label}


@pytest.mark.parametrize("term", ["Rainy Day", "Rainy  Day"])
def test_a_term_is_found_inside_snake_case_names_and_across_spaces(term):
    texts = {"t.py": "def test_from_rainy_day_account():\n# rainy-day\n# rainyday is another word\n"}
    found = export_public.scan(texts, [("an account", export_public.term_pattern(term))])
    assert found == ["t.py:1: an account", "t.py:2: an account"]


def test_the_copyright_line_may_name_its_holder():
    terms = [("your name", re.compile(r"(?<!\w)Pat Jones(?!\w)", re.I))]
    texts = {"LICENSE": "Copyright (c) 2026 Pat Jones\n", "README.md": "by Pat Jones\n"}
    assert export_public.scan(texts, terms) == ["README.md:1: your name"]


def test_an_amount_is_looked_for_in_the_ways_it_might_be_written():
    assert export_public.amount_patterns(2150) == ["2,150", "2150", "2_150"]
    with_cents = export_public.amount_patterns(2150.5)
    assert {"2,150.50", "2150.50", "2_150.50", "2,150.5", "2150.5", "2150"} <= set(with_cents)


@pytest.mark.parametrize("written", ["2150", "2,150", "2_150", "$2,150", "$2150", "-$2,150", "US$2,150", "2,150.00", "2150.0",
                                     "$2,150.00", "2_150.00", "**$2,150**", "rent=$2,150.", "$2,150, then", "`2150.00`/month"])
def test_an_amount_is_found_with_a_dollar_sign_and_with_zero_cents(written):
    terms = [("an amount", export_public.amount_pattern(form)) for form in export_public.amount_patterns(2150)]
    assert set(export_public.scan({"a.md": f"{written}\n"}, terms)) == {"a.md:1: an amount"}


@pytest.mark.parametrize("other", ["12,150", "$12,150.00", "21500", "2,150,000", "$2,150.75", "2150.005", "2,150.01", "x2150", "2150px"])
def test_an_amount_inside_another_number_or_word_passes(other):
    terms = [("an amount", export_public.amount_pattern(form)) for form in export_public.amount_patterns(2150)]
    assert export_public.scan({"a.md": f"{other}\n"}, terms) == []


@pytest.mark.parametrize("written", ["$2,150.50", "2150.5", "$2,150.5", "2_150.50"])
def test_an_amount_with_cents_is_found_too(written):
    terms = [("an amount", export_public.amount_pattern(form)) for form in export_public.amount_patterns(2150.5)]
    assert set(export_public.scan({"a.md": f"{written}\n"}, terms)) == {"a.md:1: an amount"}


def personal_folder(tmp_path, monkeypatch):
    """An empty folder in the place of every one the check reads personal files from."""
    for module, name, file in ((export_public.config, "ACCOUNTS_PATH", "accounts.toml"),
                               (export_public.config, "BUDGET_PATH", "budget.toml"),
                               (export_public, "PHONE", "phone.json"), (export_public, "SERVER", "server.url"),
                               (export_public, "SAMPLE_ACCOUNTS", "none.toml")):
        monkeypatch.setattr(module, name, tmp_path / file)
    monkeypatch.setattr(export_public, "main_data", lambda: tmp_path)
    return tmp_path


def address(*parts):
    """An address, put together here so the check never finds one in this file."""
    return ".".join(map(str, parts))


@pytest.mark.parametrize("found", [address(10, 20, 30, 40), address(192, 168, 7, 9) + ":8501", address(172, 16, 0, 5),
                                   address(172, 31, 255, 254), address(100, 64, 1, 2), address(100, 127, 0, 1),
                                   "http://" + address(10, 0, 0, 1) + "/", "[fd12" + ":3456:789a::1]", "ip_" + address(10, 1, 1, 1)])
def test_a_home_network_address_is_found(found):
    assert export_public.scan({"a.md": f"see {found}, or not\n"}, []) == ["a.md:1: a home-network address"]


@pytest.mark.parametrize("fine", ["127.0.0.1:8501", "0.0.0.0", "192.0.2.5", "172.15.0.1", "172.32.0.1", "100.63.0.1", "100.128.0.1",
                                  "8.8.8.8", "10.0.19045.1", "1.10.0.0.1", "110.1.2.3", "10.0.0", "fd: 3", "12:30:45", "a::b"])
def test_an_address_that_is_not_a_home_networks_passes(fine):
    assert export_public.scan({"a.md": f"see {fine}, or not\n"}, []) == []


def test_no_shared_file_holds_a_home_network_address():
    if not (export_public.ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    texts = {path: (export_public.ROOT / path).read_text(encoding="utf-8", errors="replace")
             for path in export_public.engine_files()}
    assert export_public.scan(texts, []) == []


@pytest.mark.parametrize("text, terms", [
    ("\ufeffhttps://finance.home.example.net:8443/page\r\n", ["finance.home.example.net", "home.example.net"]),
    ("https://finance.example.net\n", ["finance.example.net"]),  # the domain alone may be a site of theirs
    ("finance.home.example.net", ["finance.home.example.net", "home.example.net"]),
    ("https://" + address(203, 0, 113, 7), [address(203, 0, 113, 7)]),
    ("https://finance.home.example.net./", ["finance.home.example.net", "home.example.net"]),
    ("https://[attic", ["https://[attic"]),
    ("https://attic:8501", ["//attic"]), ("\n", []), ("https://", []),
])
def test_the_servers_address_is_read_from_server_url(text, terms):
    assert export_public.server_terms(text.removeprefix("\ufeff")) == terms


def test_the_servers_name_and_home_domain_are_found(tmp_path, monkeypatch):
    folder = personal_folder(tmp_path, monkeypatch)
    assert "No server.url" in export_public.no_server_note()
    (folder / "server.url").write_text("\ufeffhttps://finance.attic.example.net\r\n", encoding="utf-8")
    assert export_public.no_server_note() == ""
    texts = {"a.md": "at Finance.Attic.example.net:443\nor git.attic.example.net\nor www.example.net\n"}
    found = export_public.scan(texts, export_public.personal_terms())
    assert set(found) == {"a.md:1: your server's address", "a.md:2: your server's address"}


def test_every_amount_typed_in_the_budget_is_looked_for(tmp_path, monkeypatch):
    folder = personal_folder(tmp_path, monkeypatch)
    (folder / "budget.toml").write_text(
        "[income]\nsalary = 91_000\nretirement_401k = 13_370\nroth_ira = 7_500\nhdhp_premium_monthly = 1_234.5\n"
        "commuter_benefit_cap_monthly = 75\n[hsa]\nlimit = 8_765\nemployer = 1_000\nextra = 15_000\n"
        "[tax]\nillinois_exemption = 2_925\n"
        '[[line]]\nitem = "Rent"\nmonthly = 3_210\n[[adjustment]]\nitem = "Rent"\nadd = -4_321\n', encoding="utf-8")
    looked_for = ["91,000", "13_370", "1,234.50", "8765", "3210", "4,321", "15_000",
                  "$91,000", "$1,234.50", "$3,210.00", "3210.00", "-$4,321"]
    # An IRS limit, a small whole thousand, the law's own figure, and one under $1,000.
    left_out = ["7_500", "chown 1000:1000", "2_925", "75", "$7,500.00", "$1,000"]
    texts = {"t.py": "".join(f"{text}\n" for text in looked_for + left_out)}
    assert export_public.scan(texts, export_public.personal_terms()) == [
        f"t.py:{line}: an amount in your budget" for line in range(1, len(looked_for) + 1)]
