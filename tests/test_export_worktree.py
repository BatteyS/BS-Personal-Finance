"""The personal-data check reads the main checkout's data folder, from a worktree too and whatever
FINANCE_DATA_DIR says. Each test runs a copy of export_public.py inside made-up repositories under
a temporary folder, a main checkout and a real `git worktree` of it, so nothing here can reach
another data folder. Every name and amount is made up."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent
NAME, AMOUNT = "Zebra Quartz", "987,321"  # planted in the main checkout's data folder
OTHER_NAME, OTHER_AMOUNT = "Walrus Lantern", "876,213"  # in the folder FINANCE_DATA_DIR names


def environment(tmp_path: Path, **extra: str) -> dict[str, str]:
    """This process's environment without anything that points git or the check somewhere else."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in ("FINANCE_DATA_DIR", "CLAUDE_PROJECT_DIR")}
    return env | {"GIT_CONFIG_GLOBAL": str(tmp_path / "no-gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                  "PYTHONDONTWRITEBYTECODE": "1"} | extra


def git(tmp_path: Path, root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args], cwd=root,
                          env=environment(tmp_path), capture_output=True, text=True, check=True).stdout


def personal_files(folder: Path, name: str, amount: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "accounts.toml").write_text(f'[[account]]\nkey = "z"\ninstitution = "chase"\nkind = "cash"\n'
                                          f'name = "{name}"\n\n[contributions_per_year]\n'
                                          '"401k" = 26\nroth = 12\nhsa = 26\n', encoding="utf-8")
    (folder / "budget.toml").write_text(f"[income]\nsalary = {amount.replace(',', '_')}\n", encoding="utf-8")


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    """(main checkout, worktree of it), holding the check and what it imports, and no data folder."""
    main, worktree = tmp_path / "main", tmp_path / "worktree"
    main.mkdir()
    for file in ("export_public.py", "config.py", "updates.py", "accounts.example.toml"):
        shutil.copy(SOURCE / file, main / file)
    (main / ".gitignore").write_text("data/\n", encoding="utf-8")
    (main / "README.md").write_text("Nothing of anyone's.\n", encoding="utf-8")
    git(tmp_path, main, "init", "-q", "-b", "main")
    git(tmp_path, main, "add", ".")
    git(tmp_path, main, "commit", "-q", "-m", "first")
    git(tmp_path, main, "worktree", "add", "-q", "-b", "some-branch", str(worktree))
    for checkout in (main, worktree):  # the check must not be able to leave the temporary folder
        common = git(tmp_path, checkout, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        assert Path(common).resolve() == (main / ".git").resolve()
    return main, worktree


def run(tmp_path: Path, checkout: Path, *args: str, data: Path | None = None) -> subprocess.CompletedProcess:
    extra = {"FINANCE_DATA_DIR": str(data)} if data else {}
    return subprocess.run([sys.executable, "export_public.py", *args], cwd=checkout,
                          env=environment(tmp_path, **extra), capture_output=True, text=True, timeout=60)


def assert_found(result: subprocess.CompletedProcess, lines: list[int]) -> None:
    """Both kinds found on those README.md lines (a name, then an amount), and neither one printed."""
    said = result.stdout + result.stderr
    assert result.returncode == 1, said
    for name_line in lines:
        assert f"README.md:{name_line}: an account in accounts.toml" in said
        assert f"README.md:{name_line + 1}: an amount in your budget" in said
    assert "Not checked" not in said
    for term in (NAME, OTHER_NAME, AMOUNT, OTHER_AMOUNT):
        assert term.lower() not in said.lower() and term.replace(",", "") not in said


def plant(checkout: Path, *terms: str) -> None:
    (checkout / "README.md").write_text("".join(f"{term}\n" for term in terms), encoding="utf-8")


# Each with FINANCE_DATA_DIR on an empty folder. Without it, the main checkout always read its own data folder, and the
# export and phone.json tests run from a worktree.
@pytest.mark.parametrize("checkout", ["worktree", "main"])
def test_the_main_checkouts_names_and_amounts_are_always_looked_for(repos, tmp_path, checkout):
    main, worktree = repos
    personal_files(main / "data", NAME, AMOUNT)
    here = main if checkout == "main" else worktree
    plant(here, NAME, AMOUNT)
    data = tmp_path / "empty"
    data.mkdir()
    assert_found(run(tmp_path, here, "--check", data=data), [1])


def test_the_folder_finance_data_dir_names_is_read_as_well(repos, tmp_path):
    main, worktree = repos
    personal_files(main / "data", NAME, AMOUNT)
    personal_files(tmp_path / "other", OTHER_NAME, OTHER_AMOUNT)
    plant(worktree, NAME, AMOUNT, OTHER_NAME, OTHER_AMOUNT)
    assert_found(run(tmp_path, worktree, "--check", data=tmp_path / "other"), [1, 3])


def test_an_export_from_a_worktree_is_stopped_by_the_main_checkouts_terms(repos, tmp_path):
    main, worktree = repos
    personal_files(main / "data", NAME, AMOUNT)
    plant(worktree, NAME, AMOUNT)
    git(tmp_path, worktree, "commit", "-q", "-a", "-m", "planted")
    target = tmp_path / "public"
    assert_found(run(tmp_path, worktree, str(target)), [1])
    assert not target.exists()


def test_an_old_phone_json_in_the_main_checkout_is_read_from_a_worktree(repos, tmp_path):
    main, worktree = repos
    personal_files(main / "data", NAME, AMOUNT)
    (main / "data" / "phone.json").write_text('{"host": "quokkabox.example-tailnet.ts.net"}', encoding="utf-8")
    plant(worktree, "see quokkabox.example-tailnet.ts.net")
    result = run(tmp_path, worktree, "--check")
    assert result.returncode == 1 and "README.md:1: your Mac's tailnet address" in result.stderr
    assert "quokkabox" not in result.stdout + result.stderr


def test_with_no_personal_files_anywhere_the_check_passes_and_says_what_it_did_not_look_for(repos, tmp_path):
    for checkout in repos:
        result = run(tmp_path, checkout, "--check", data=tmp_path / "nowhere")
        assert result.returncode == 0, result.stderr
        assert "nothing personal" not in result.stdout
        assert "Not checked: your account names (accounts.toml) and your salary and budget amounts (budget.toml)." \
            in result.stdout


@pytest.mark.parametrize("gone, said, unsaid", [("accounts.toml", "account names", "budget amounts"),
                                                ("budget.toml", "budget amounts", "account names")])
def test_the_check_names_only_the_kind_that_is_missing(repos, tmp_path, gone, said, unsaid):
    main, worktree = repos
    personal_files(main / "data", NAME, AMOUNT)
    (main / "data" / gone).unlink()
    result = run(tmp_path, worktree, "--check")
    note = result.stdout.partition("Not checked: ")[2]
    assert result.returncode == 0 and said in note and unsaid not in note


@pytest.mark.parametrize("gone", ["accounts.toml", "budget.toml"])
def test_an_export_that_cannot_look_for_names_or_amounts_writes_nothing(repos, tmp_path, gone):
    main, worktree = repos
    personal_files(main / "data", NAME, AMOUNT)
    (main / "data" / gone).unlink()
    target = tmp_path / "public"
    result = run(tmp_path, worktree, str(target))
    assert result.returncode == 1 and gone in result.stderr and not result.stdout
    assert not target.exists()


def test_an_export_into_a_folder_that_is_not_a_clone_leaves_it_alone(repos, tmp_path):
    main, _ = repos
    personal_files(main / "data", NAME, AMOUNT)
    git(tmp_path, tmp_path, "init", "-q")  # a folder further down a repository isn't the top of one either
    documents = tmp_path / "Documents"
    (documents / "data").mkdir(parents=True)
    (documents / "data" / "finance.db").write_text("made up", encoding="utf-8")
    (documents / "photo.jpg").write_text("made up", encoding="utf-8")
    for target in (documents, documents / "photo.jpg"):
        result = run(tmp_path, main, str(target))
        assert result.returncode == 1 and f"Not exported: {target} is" in result.stderr and not result.stdout, result.stderr
        assert "Traceback" not in result.stderr
    assert sorted(path.name for path in documents.rglob("*")) == ["data", "finance.db", "photo.jpg"]


def test_an_export_into_a_clone_keeps_what_its_git_does_not_track(repos, tmp_path):
    main, _ = repos
    personal_files(main / "data", NAME, AMOUNT)
    clone = tmp_path / "public"
    git(tmp_path, tmp_path, "clone", "-q", str(main), str(clone))
    kept = [clone / "data" / "finance.db", clone / "notes.txt"]  # one git ignores, one it doesn't know
    kept[0].parent.mkdir()
    for path in kept:
        path.write_text("made up", encoding="utf-8")
    result = run(tmp_path, main, str(clone))
    assert result.returncode == 0, result.stderr
    assert all(path.is_file() for path in kept)


def test_an_export_never_deletes_through_a_link_out_of_the_clone(repos, tmp_path):
    main, _ = repos
    personal_files(main / "data", NAME, AMOUNT)
    clone, elsewhere = tmp_path / "public", tmp_path / "elsewhere"
    git(tmp_path, tmp_path, "clone", "-q", str(main), str(clone))
    (clone / "old").mkdir()
    (clone / "old" / "notes.md").write_text("tracked", encoding="utf-8")
    git(tmp_path, clone, "add", ".")
    git(tmp_path, clone, "commit", "-q", "-m", "a folder")
    (clone / "old").rename(elsewhere)
    (clone / "old").symlink_to(elsewhere)
    result = run(tmp_path, main, str(clone))
    assert result.returncode == 0, result.stderr
    assert (elsewhere / "notes.md").is_file()


def test_an_export_writes_the_commit_and_its_label_and_removes_what_the_export_no_longer_has(repos, tmp_path):
    main, worktree = repos
    personal_files(main / "data", NAME, AMOUNT)
    clone = tmp_path / "public"
    git(tmp_path, tmp_path, "clone", "-q", str(main), str(clone))
    (clone / "deploy").mkdir()
    for path in ("deploy/old.sh", "old.py", "VERSION"):
        (clone / path).write_text("from the last export", encoding="utf-8")
    git(tmp_path, clone, "add", ".")
    git(tmp_path, clone, "commit", "-q", "-m", "last export")
    last = git(tmp_path, clone, "rev-parse", "HEAD")
    (worktree / "install.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (worktree / "install.sh").chmod(0o755)
    (worktree / "private.md").write_text("Not in the engine.\n", encoding="utf-8")
    (worktree / "README.md").write_text("The new text.\n", encoding="utf-8")
    git(tmp_path, worktree, "add", ".")
    git(tmp_path, worktree, "commit", "-q", "-m", "second")

    result = run(tmp_path, main, "--ref", "some-branch", "--label", "BS-Personal-Finance-v1.20", str(clone))
    assert result.returncode == 0, result.stderr
    assert "Exported 7 files from some-branch" in result.stdout and "labeled BS-Personal-Finance-v1.20" in result.stdout
    engine = {".gitignore", "README.md", "accounts.example.toml", "config.py", "export_public.py", "install.sh", "updates.py"}
    assert {path.name for path in clone.iterdir()} == engine | {".git", "VERSION"}
    assert (clone / "README.md").read_text(encoding="utf-8") == "The new text.\n"
    assert (clone / "VERSION").read_text(encoding="utf-8") == "BS-Personal-Finance-v1.20\n"
    assert (clone / "install.sh").stat().st_mode & 0o777 == 0o755
    assert (clone / "README.md").stat().st_mode & 0o777 == 0o644
    assert git(tmp_path, clone, "rev-parse", "HEAD") == last

    result = run(tmp_path, main, "--ref", "some-branch", str(clone))  # no label: the last one stays
    assert result.returncode == 0, result.stderr
    assert (clone / "VERSION").read_text(encoding="utf-8") == "BS-Personal-Finance-v1.20\n"


@pytest.mark.parametrize("exists", [True, False])
def test_an_export_fills_a_missing_or_an_empty_folder(repos, tmp_path, exists):
    main, _ = repos
    personal_files(main / "data", NAME, AMOUNT)
    target = tmp_path / "public"
    if exists:
        target.mkdir()
    result = run(tmp_path, main, str(target))
    assert result.returncode == 0, result.stderr
    assert "No server.url in the data folder" in result.stdout  # said, but never in the way
    assert (target / "README.md").is_file() and not (target / "VERSION").exists() and not (target / "data").exists()
