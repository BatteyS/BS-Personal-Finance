"""Tests for updates.py on throwaway git repositories: versions, noticing a newer release, and
updating, which refuses to touch a copy with changes of its own; and the version at the top of the
page."""

import subprocess
from pathlib import Path

import pytest

import updates

ROOT = Path(__file__).resolve().parent.parent


def run(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def commit(root: Path, name: str, subject: str) -> None:
    (root / name).write_text(subject, encoding="utf-8")
    run(root, "add", name)
    run(root, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", subject)


@pytest.fixture
def published(tmp_path):
    """A public repository with release v1.2, and a copy cloned from it."""
    public = tmp_path / "public"
    public.mkdir()
    run(public, "init", "-q", "-b", "main")
    commit(public, "a.txt", "BS-Personal-Finance-v1.1")
    commit(public, "b.txt", "BS-Personal-Finance-v1.2")
    run(tmp_path, "clone", "-q", str(public), "copy")
    return public, tmp_path / "copy"


@pytest.fixture
def private(tmp_path):
    """A working repository like the private one: pull requests merged into main, and no release."""
    repo = tmp_path / "private"
    repo.mkdir()
    run(repo, "init", "-q", "-b", "main")
    commit(repo, "a.txt", "Start")
    for number, branch in ((41, "first"), (42, "second")):
        run(repo, "switch", "-q", "-c", branch)
        commit(repo, f"{branch}.txt", f"The {branch} change")
        run(repo, "switch", "-q", "main")
        run(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "merge", "-q", "--no-ff",
            "-m", f"Merge pull request #{number} from someone/{branch}", branch)
    return repo


def short_head(root: Path) -> str:
    return run(root, "rev-parse", "--short", "HEAD").strip()


def test_release_names_are_read_from_commit_subjects():
    assert updates.release_of(["Fix a thing", "BS-Personal-Finance-v1.2", "BS-Personal-Finance-v1.1"]) == ("v1.2", 1)
    assert updates.release_of(["Merge pull request #8"]) == (None, 1)


def test_merged_pull_requests_are_read_from_commit_subjects():
    subjects = ["Fix a thing", "Merge pull request #42 from someone/second", "Merge pull request #41 from someone/first"]
    assert updates.merged_of(subjects) == "#42"
    assert updates.merged_of(["BS-Personal-Finance-v1.2", "Merge branch 'main' into mine"]) is None
    assert updates.merged_of(["Merge pull request 'Add a file' (#7) from someone/side into main"]) == "#7"
    tricky = "Merge pull request 'Revert 'x' (#12) from y' (#80) from fix/z into main"
    assert updates.merged_of([tricky]) == "#80"


def test_the_version_is_the_latest_release_plus_commits_since(published):
    public, copy = published
    assert updates.version(copy) == "v1.2"
    commit(copy, "mine.txt", "A change of my own")
    assert updates.version(copy) == "v1.2 +1"


def test_a_newer_release_is_noticed_and_updated_to(published):
    public, copy = published
    assert updates.check(copy) == {"behind": 0, "latest": "v1.2"}
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    assert updates.check(copy) == {"behind": 1, "latest": "v1.3"}
    changed, message = updates.update(copy)
    assert changed and "v1.2 to v1.3" in message
    assert (copy / "c.txt").exists() and updates.version(copy) == "v1.3"
    assert updates.update(copy) == (False, "Already up to date (v1.3).")


def test_a_copy_with_changes_of_its_own_is_left_alone(published):
    public, copy = published
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    (copy / "a.txt").write_text("edited", encoding="utf-8")
    changed, message = updates.update(copy)
    assert not changed and "changes of yours" in message
    assert not (copy / "c.txt").exists()


def test_a_copy_off_main_is_neither_checked_nor_updated(published):
    public, copy = published
    run(copy, "switch", "-q", "-c", "experiment")
    assert updates.check(copy) is None
    assert updates.update(copy)[0] is False


def test_outside_a_git_checkout_there_is_no_version(tmp_path):
    assert updates.version(tmp_path) == ""
    assert updates.check(tmp_path) is None


def test_a_version_file_names_the_release_where_there_is_no_git(tmp_path):
    (tmp_path / "VERSION").write_text("BS-Personal-Finance-v1.20\n", encoding="utf-8")
    assert updates.version(tmp_path) == "v1.20"
    assert updates.describe(tmp_path) == {"version": "v1.20", "commit": "", "date": "", "edited": False}
    (tmp_path / "VERSION").write_text("something else", encoding="utf-8")
    assert updates.version(tmp_path) == ""


def test_the_version_names_its_commit_and_the_day_it_was_made(published):
    public, copy = published
    commit_id, day = run(copy, "log", "-1", "--format=%h %cs").split()
    assert updates.describe(copy) == {"version": "v1.2", "commit": commit_id, "date": day, "edited": False}


def test_a_copy_whose_files_differ_from_its_commit_says_so(published):
    """Edited, as update() would see it: a change to a tracked file, never a file git doesn't track."""
    public, copy = published
    (copy / "notes.txt").write_text("a file of my own", encoding="utf-8")
    assert updates.version(copy) == "v1.2"
    (copy / "a.txt").write_text("edited", encoding="utf-8")
    assert updates.version(copy) == "v1.2 · edited"
    assert updates.describe(copy)["edited"]
    commit(copy, "a.txt", "My edit")
    assert updates.version(copy) == "v1.2 +1"


def test_the_private_repository_goes_by_its_latest_pull_request_and_commit(private):
    """No release is ever committed there, and one pull request spans many commits, so the number
    comes with the commit."""
    assert updates.version(private) == f"#42 · {short_head(private)}"
    run(private, "switch", "-q", "-c", "third")
    commit(private, "c.txt", "A change not merged yet")
    assert updates.version(private) == f"#42 · {short_head(private)}"
    (private / "c.txt").write_text("edited", encoding="utf-8")
    assert updates.version(private) == f"#42 · {short_head(private)} · edited"


def test_a_history_with_no_release_or_pull_request_is_its_commit(tmp_path):
    run(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "a.txt", "Start")
    assert updates.version(tmp_path) == short_head(tmp_path)


def test_the_private_repository_hears_of_its_next_pull_request(private, tmp_path):
    run(tmp_path, "clone", "-q", str(private), "mine")
    mine = tmp_path / "mine"
    assert updates.check(mine) == {"behind": 0, "latest": "#42"}
    commit(private, "d.txt", "Merge pull request #43 from someone/third")
    assert updates.check(mine) == {"behind": 1, "latest": "#43"}
    changed, message = updates.update(mine)
    assert changed and f"to #43 · {short_head(mine)}" in message


# ---------------------------------------------------------------- the page

MADE_UP_VERSION = {"version": "#42 · d037abf · edited", "commit": "d037abf", "date": "2026-11-08", "edited": True}


def open_page(tmp_path, monkeypatch, found=None):
    """The page on an empty data folder, with this copy's version and what GitHub says made up."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    import config

    for name, value in {"DB_PATH": tmp_path / "finance.db", "RULES_PATH": tmp_path / "rules.csv",
                        "EXPORTS_DIR": tmp_path / "exports", "BUDGET_PATH": tmp_path / "budget.toml"}.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(updates, "describe", lambda root=ROOT: MADE_UP_VERSION)
    monkeypatch.setattr(updates, "check", lambda root=ROOT: found)
    st.cache_data.clear()  # the page keeps the version and GitHub's answer a while
    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
    return page


def version_lines(block) -> list[str]:
    return [element.value for element in block.markdown if 'class="pf-version"' in element.value]


def test_the_sidebar_names_the_version_beside_the_monogram_in_both_modes(tmp_path, monkeypatch):
    """The sidebar's first element, which the page's style lifts out of the sidebar's flow into its
    header, to the right of the monogram; hovering names the app, the commit and its day. The page
    itself doesn't repeat it."""
    page = open_page(tmp_path, monkeypatch)
    shown = ('<div class="pf-version" title="Personal Finance, commit d037abf of Nov 8, 2026, with files edited since">'
             "#42 · d037abf · edited</div>")
    assert page.sidebar.markdown[0].value == shown and version_lines(page.sidebar) == [shown]
    assert version_lines(page.main) == []
    [style] = [element.value for element in page.main.markdown if "<style>" in element.value]
    assert ":has(.pf-version) {position: absolute; top: 0;" in style
    page.segmented_control[0].set_value("Finance").run()
    assert not page.exception and version_lines(page.sidebar) == [shown]


def test_a_newer_version_is_offered_beside_this_ones(tmp_path, monkeypatch):
    page = open_page(tmp_path, monkeypatch, found={"behind": 1, "latest": "#43"})
    assert [note.value for note in page.sidebar.info if "is out" in note.value] == ["#43 is out; this copy is #42 · d037abf · edited."]
    assert [button.label for button in page.sidebar.button if button.label == "Update"] == ["Update"]


def rewrite(public: Path) -> None:
    """What stripping a line from every commit message does to the public repository: each commit
    again, the same files and dates, a new id (the first one's too), main moved to the new tip."""
    new: dict[str, str] = {}
    for sha in run(public, "rev-list", "--reverse", "main").split():
        tree = run(public, "rev-parse", f"{sha}^{{tree}}").strip()
        message = run(public, "log", "-1", "--format=%B", sha).rstrip() + "\n\nrewritten"
        parents = [arg for p in run(public, "rev-list", "--parents", "-1", sha).split()[1:] for arg in ("-p", new[p])]
        new[sha] = run(public, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                       "commit-tree", tree, *parents, "-m", message).strip()
    run(public, "update-ref", "refs/heads/main", new[run(public, "rev-parse", "main").strip()])
    run(public, "reset", "-q", "--hard")


def test_an_ordinary_update_is_not_taken_for_a_rewrite(published):
    public, copy = published
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    run(copy, "fetch", "-q", "origin", "main")
    assert updates.relation(copy) == "behind"
    commit(copy, "mine.txt", "A change of my own")
    run(copy, "-c", "user.name=Test", "-c", "user.email=test@example.com", "merge", "-q", "--no-edit", "origin/main")
    assert updates.relation(copy) == "ahead"


def test_a_rewritten_history_is_not_offered_as_a_newer_version(published):
    public, copy = published
    rewrite(public)
    assert updates.check(copy) == {"behind": 0, "latest": "v1.2", "rewritten": True}   # same releases, not newer
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    assert updates.check(copy) == {"behind": 1, "latest": "v1.3", "rewritten": True}


def test_a_copy_with_nothing_of_its_own_moves_onto_a_rewritten_history_and_keeps_its_files(published):
    public, copy = published
    commit(public, ".gitignore", "data/" + "\n")
    run(public, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "--amend", "-m", "BS-Personal-Finance-v1.25")
    run(copy, "pull", "-q", "--ff-only", "origin", "main")
    (copy / "data").mkdir()
    (copy / "data" / "finance.db").write_text("my data", encoding="utf-8")
    old = run(copy, "rev-parse", "HEAD").strip()
    rewrite(public)
    changed, message = updates.update(copy)
    assert not changed and "rewritten its history" in message and f"before-rewrite-{old[:7]}" in message
    assert run(copy, "rev-parse", "HEAD") == run(public, "rev-parse", "HEAD")
    assert (copy / "data" / "finance.db").read_text(encoding="utf-8") == "my data"      # ignored, so untouched
    assert run(copy, "rev-parse", f"before-rewrite-{old[:7]}").strip() == old            # the old history is kept
    assert updates.update(copy) == (False, f"Already up to date ({updates.version(copy)}).")


def test_a_copy_moves_onto_a_rewritten_history_and_updates_in_one_go(published):
    public, copy = published
    old = run(copy, "rev-parse", "HEAD").strip()
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    rewrite(public)
    changed, message = updates.update(copy)
    assert changed and "v1.2 to v1.3" in message and "rewritten its history" in message
    assert updates.version(copy) == "v1.3" and (copy / "c.txt").exists()
    assert run(copy, "rev-parse", f"before-rewrite-{old[:7]}").strip() == old


def test_a_copy_with_commits_of_its_own_is_told_the_one_command_and_left_alone(published):
    public, copy = published
    commit(copy, "mine.txt", "A change of my own")
    before = run(copy, "rev-parse", "HEAD")
    rewrite(public)
    changed, message = updates.update(copy)
    assert not changed and "git fetch origin && git rebase origin/main" in message
    assert run(copy, "rev-parse", "HEAD") == before
    run(copy, "-c", "user.name=Test", "-c", "user.email=test@example.com", "rebase", "-q", "origin/main")   # the command it names
    assert (copy / "mine.txt").exists() and updates.relation(copy) == "ahead"


def test_moving_onto_a_rewritten_history_stops_before_writing_over_a_file_of_the_users(published):
    public, copy = published
    rewrite(public)
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    (copy / "c.txt").write_text("the user's own file", encoding="utf-8")     # untracked here, new there
    changed, message = updates.update(copy)
    assert not changed and "didn't go through" in message and "c.txt" in message
    assert (copy / "c.txt").read_text(encoding="utf-8") == "the user's own file"


def test_an_edited_copy_is_still_left_alone_on_a_rewritten_history(published):
    public, copy = published
    rewrite(public)
    (copy / "a.txt").write_text("edited", encoding="utf-8")
    changed, message = updates.update(copy)
    assert not changed and "changes of yours" in message


def test_an_ordinary_fork_is_not_taken_for_a_rewrite(published):
    public, copy = published
    commit(copy, "mine.txt", "A change of my own")
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    run(copy, "fetch", "-q", "origin", "main")
    assert updates.relation(copy) == "forked"
    assert "rewritten" not in updates.check(copy)
    before = run(copy, "rev-parse", "HEAD")
    changed, message = updates.update(copy)
    assert not changed and "commits of its own" in message and "rewrote" not in message and "rewritten" not in message
    assert "git fetch origin && git rebase origin/main" in message
    assert run(copy, "rev-parse", "HEAD") == before


def test_a_git_failure_is_never_read_as_a_rewrite(published, monkeypatch):
    public, copy = published
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    run(copy, "fetch", "-q", "origin", "main")
    real = updates.git

    def failing(*args, **kwargs):
        if args[:2] == ("merge-base", "--is-ancestor"):
            return subprocess.CompletedProcess(args, 128, "", "fatal")
        return real(*args, **kwargs)

    monkeypatch.setattr(updates, "git", failing)
    assert updates.relation(copy) == "unknown"
    assert "rewritten" not in updates.check(copy)
    changed, message = updates.update(copy)
    assert not changed and "rewrote" not in message


def publish(public: Path, files: dict[str, str], subject: str) -> None:
    """A release in the public repository that adds these files, in folders if need be."""
    for name, text in files.items():
        (public / name).parent.mkdir(parents=True, exist_ok=True)
        (public / name).write_text(text, encoding="utf-8")
        run(public, "add", "--", name)
    run(public, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", subject)


def tracked(root: Path, name: str) -> bool:
    return run(root, "ls-files", "--", name).strip() == name


def test_a_file_the_update_adds_that_is_already_here_the_same_no_longer_stops_it(published):
    public, copy = published
    publish(public, {"flightdeck.app.toml": "name = 'Personal Finance'\n"}, "BS-Personal-Finance-v1.3")
    (copy / "flightdeck.app.toml").write_text("name = 'Personal Finance'\n", encoding="utf-8")   # a tool wrote it first
    changed, message = updates.update(copy)
    assert changed and "v1.2 to v1.3" in message
    assert "flightdeck.app.toml was already here, the same as the update's" in message
    assert tracked(copy, "flightdeck.app.toml") and run(copy, "status", "--porcelain") == ""
    assert (copy / "flightdeck.app.toml").read_text(encoding="utf-8") == "name = 'Personal Finance'\n"


def test_the_same_file_in_a_folder_and_with_a_space_in_its_name_is_taken_too(published):
    public, copy = published
    publish(public, {"conf/my app.toml": "same\n", "conf/other.toml": "same too\n"}, "BS-Personal-Finance-v1.3")
    (copy / "conf").mkdir()
    (copy / "conf" / "my app.toml").write_text("same\n", encoding="utf-8")
    (copy / "conf" / "other.toml").write_text("same too\n", encoding="utf-8")
    changed, message = updates.update(copy)
    assert changed and "conf/my app.toml, conf/other.toml were already here" in message
    assert tracked(copy, "conf/my app.toml") and run(copy, "status", "--porcelain") == ""


def test_a_file_the_update_adds_that_differs_stops_it_and_changes_nothing(published):
    public, copy = published
    publish(public, {"flightdeck.app.toml": "the repository's\n", "c.txt": "new\n"}, "BS-Personal-Finance-v1.3")
    (copy / "flightdeck.app.toml").write_text("mine, edited\n", encoding="utf-8")
    (copy / "c.txt").write_text("new\n", encoding="utf-8")              # the same: still not set aside
    before = run(copy, "rev-parse", "HEAD")
    changed, message = updates.update(copy)
    assert not changed and "didn't go through" in message and "Nothing was changed" in message
    assert "yours isn't the same: flightdeck.app.toml." in message and "c.txt" not in message
    assert run(copy, "rev-parse", "HEAD") == before
    assert (copy / "flightdeck.app.toml").read_text(encoding="utf-8") == "mine, edited\n"
    assert (copy / "c.txt").read_text(encoding="utf-8") == "new\n"


def test_many_files_in_the_way_are_named_a_few_at_a_time(published):
    public, copy = published
    publish(public, {f"f{n}.txt": "theirs\n" for n in range(7)}, "BS-Personal-Finance-v1.3")
    for n in range(7):
        (copy / f"f{n}.txt").write_text("mine\n", encoding="utf-8")
    changed, message = updates.update(copy)
    assert not changed and "yours aren't the same: f0.txt, f1.txt, f2.txt, f3.txt, f4.txt and 2 more." in message


def test_a_link_or_a_folder_where_the_update_brings_a_file_stops_it(published, tmp_path):
    public, copy = published
    publish(public, {"link.txt": "theirs\n", "folder.txt": "theirs\n"}, "BS-Personal-Finance-v1.3")
    (tmp_path / "target.txt").write_text("theirs\n", encoding="utf-8")
    (copy / "link.txt").symlink_to(tmp_path / "target.txt")             # points at the same bytes: still not the same file
    (copy / "folder.txt").mkdir()
    (copy / "folder.txt" / "inside.txt").write_text("mine\n", encoding="utf-8")
    before = run(copy, "rev-parse", "HEAD")
    changed, message = updates.update(copy)
    assert not changed and "link.txt" in message and "folder.txt/inside.txt" in message
    assert run(copy, "rev-parse", "HEAD") == before
    assert (copy / "link.txt").is_symlink() and (copy / "folder.txt" / "inside.txt").read_text(encoding="utf-8") == "mine\n"


def test_a_file_differing_only_in_the_case_of_its_name_is_never_written_over(published):
    public, copy = published
    publish(public, {"Notes.toml": "theirs\n"}, "BS-Personal-Finance-v1.3")
    (copy / "notes.toml").write_text("mine\n", encoding="utf-8")       # the same file on a Mac's disk, not in git
    before = run(copy, "rev-parse", "HEAD")
    changed, message = updates.update(copy)
    if not changed:                                                     # a disk that ignores case: refused, untouched
        assert run(copy, "rev-parse", "HEAD") == before
    assert any(path.read_text(encoding="utf-8") == "mine\n" for path in copy.iterdir() if path.name.lower() == "notes.toml")


def test_an_untracked_file_the_update_doesnt_bring_is_left_alone(published):
    public, copy = published
    commit(public, "c.txt", "BS-Personal-Finance-v1.3")
    (copy / "notes.txt").write_text("mine\n", encoding="utf-8")
    changed, message = updates.update(copy)
    assert changed and "already here" not in message
    assert (copy / "notes.txt").read_text(encoding="utf-8") == "mine\n" and not tracked(copy, "notes.txt")


def test_the_same_file_is_taken_when_moving_onto_a_rewritten_history_too(published):
    public, copy = published
    rewrite(public)
    publish(public, {"flightdeck.app.toml": "same\n"}, "BS-Personal-Finance-v1.3")
    (copy / "flightdeck.app.toml").write_text("same\n", encoding="utf-8")
    changed, message = updates.update(copy)
    assert changed and "rewritten its history" in message and "flightdeck.app.toml was already here" in message
    assert tracked(copy, "flightdeck.app.toml") and run(copy, "status", "--porcelain") == ""


def test_a_file_in_the_way_stops_a_rewrite_before_its_old_history_is_kept(published):
    public, copy = published
    rewrite(public)
    publish(public, {"c.txt": "theirs\n"}, "BS-Personal-Finance-v1.3")
    (copy / "c.txt").write_text("mine\n", encoding="utf-8")
    changed, message = updates.update(copy)
    assert not changed and "c.txt" in message
    assert "before-rewrite" not in run(copy, "branch", "--list")       # nothing was changed, no branch either


def test_a_file_set_aside_goes_back_when_the_update_then_fails(published, monkeypatch):
    public, copy = published
    publish(public, {"flightdeck.app.toml": "same\n"}, "BS-Personal-Finance-v1.3")
    local = copy / "flightdeck.app.toml"
    local.write_text("same\n", encoding="utf-8")
    local.chmod(0o640)
    before = run(copy, "rev-parse", "HEAD")
    real = updates.git

    def failing(*args, **kwargs):
        if args[:1] == ("merge",):
            return subprocess.CompletedProcess(args, 128, "", "fatal: the disk is full")
        return real(*args, **kwargs)

    monkeypatch.setattr(updates, "git", failing)
    changed, message = updates.update(copy)
    assert not changed and "the disk is full" in message
    assert run(copy, "rev-parse", "HEAD") == before
    assert local.read_text(encoding="utf-8") == "same\n" and oct(local.stat().st_mode & 0o777) == "0o640"


def test_git_timing_out_says_so_and_puts_back_what_was_set_aside(published, monkeypatch):
    public, copy = published
    publish(public, {"flightdeck.app.toml": "same\n"}, "BS-Personal-Finance-v1.3")
    (copy / "flightdeck.app.toml").write_text("same\n", encoding="utf-8")
    real = updates.git

    def stalling(step):
        def git(*args, **kwargs):
            if args[:1] == (step,):
                raise subprocess.TimeoutExpired(["git", *args], 120)
            return real(*args, **kwargs)
        return git

    monkeypatch.setattr(updates, "git", stalling("fetch"))          # before anything is set aside
    changed, message = updates.update(copy)
    assert not changed and message.startswith("The update didn't run")
    monkeypatch.setattr(updates, "git", stalling("merge"))          # after the same file was set aside
    changed, message = updates.update(copy)
    assert not changed and message.startswith("The update didn't run")
    assert (copy / "flightdeck.app.toml").read_text(encoding="utf-8") == "same\n"
