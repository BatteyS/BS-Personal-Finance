"""Which version this copy is, whether a newer one is out, and bringing it up to date.

    uv run updates.py           # say the version, and whether there's a newer one
    uv run updates.py update    # bring this copy up to date
    uv run --no-project updates.py update FOLDER    # bring the copy in FOLDER up to date

A copy is a clone of the public repository, BS-Personal-Finance, whose releases are commits named
"BS-Personal-Finance-v1.20" and so on, numbered after the change they were published for. An
update is a fast-forward of main to the repository's: it never merges, rebases or writes over a
change of yours, and stops, changing nothing, when there is one. One case moves main without a
fast-forward: when the repository rewrote its history (the same releases, files and dates under new
commit ids) and this copy has no commits of its own, main is moved onto the new history, and the old
tip is kept as a branch. A copy with commits of its own is told the one command to run instead.
A file the update adds that this copy already has, untracked, is no change of yours when it is the
very same file (a tool wrote it before the repository started tracking it): the update's copy takes
its place, and it goes back if the update then fails. One that isn't the same stops the update,
changing nothing, and is named. Personal Finance on the Desktop runs the update each time it starts
the page (launch.sh). The installers run the newest one, fetched from the repository, on the copy
they find (the last form above): a copy's own may be too old to follow a rewritten history. So this
file imports nothing but Python's own modules. The page's sidebar names its version beside the monogram, and shows an Update
button when a newer one is out. A copy with no git history, the container, reads its version from
the VERSION file an export writes. The private repository the releases are exported from has none
in its history, so it goes by the pull requests merged into it: "#42 · d037abf".
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RELEASE = re.compile(r"^BS-Personal-Finance-(v\d+(?:\.\d+)*)$")
# A merged pull request's subject, GitHub's ("Merge pull request #42 from ...", in the older history)
# or Forgejo's ("Merge pull request 'title' (#42) from branch into main"). A title can hold quotes and
# "(#N)" itself and a branch name holds no space, so Forgejo's number is the one before the last "from".
MERGED = re.compile(r"^Merge pull request (?:#(\d+)\b|'.*' \(#(\d+)\) from \S+ into \S+$)")
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # never stop to ask for a sign-in
REWRITTEN = ("The repository rewrote its history (the same releases, with the same files and dates, "
             "under new commit ids), so this copy can't fast-forward to it. ")


def git(*args: str, root: Path = ROOT, timeout: float = 20) -> subprocess.CompletedProcess:
    """Run git and return its result, its text read as UTF-8, which Windows wouldn't do by itself."""
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=ENV)


def main_checkout(here: Path) -> Path:
    """The main checkout of the repo at `here`, which its worktrees share; `here` itself outside git.
    Only the main checkout has the data folder, so the export hook and the personal-data check
    (export_public.py) both find it this way."""
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=here,
                            capture_output=True, text=True, encoding="utf-8", timeout=10, env=ENV)
    if common.returncode == 0 and common.stdout.strip():
        return Path(common.stdout.strip()).parent
    return here


def release_of(subjects: list[str]) -> tuple[str | None, int]:
    """The newest release among commit subjects (newest first), and how many commits came after it."""
    for count, subject in enumerate(subjects):
        found = RELEASE.match(subject.strip())
        if found:
            return found.group(1), count
    return None, len(subjects)


def version_file(root: Path = ROOT) -> str:
    """The release a VERSION file names, "v1.20", or "" without one: what an export writes for a
    copy that has no git history to read, such as the container."""
    try:
        found = RELEASE.match((root / "VERSION").read_text().strip())
    except OSError:
        return ""
    return found.group(1) if found else ""


def merged_of(subjects: list[str]) -> str | None:
    """The newest pull request merged among commit subjects (newest first), "#42", or None."""
    for subject in subjects:
        found = MERGED.match(subject.strip())
        if found:
            return f"#{found.group(1) or found.group(2)}"
    return None


def describe(root: Path = ROOT) -> dict:
    """Which version this copy is, and the commit it stands on:
    {"version": "v1.2", "commit": "5fea0e9", "date": "2026-11-08", "edited": False}.

    The version is the latest release in its history, "v1.2", or "v1.2 +3" with commits of its own
    since. A copy with no release in its history, the private repository the releases are exported
    from, goes by the latest pull request merged into it and adds the commit, "#42 · d037abf", since
    one pull request spans many commits there; a history with neither is the commit alone. Either
    way " · edited" follows when its tracked files differ from that commit, as a copy that update()
    would refuse to touch does. Outside a git checkout (the container) the version is what VERSION
    says, or "", and there is no commit."""
    outside = {"version": version_file(root), "commit": "", "date": "", "edited": False}
    try:
        log = git("log", "--format=%h%x00%cs%x00%s", "-200", root=root)
        status = git("status", "--porcelain", "--untracked-files=no", root=root)
    except (OSError, subprocess.SubprocessError):
        return outside
    if log.returncode != 0 or not log.stdout.strip():
        return outside
    commits = [line.split("\x00", 2) for line in log.stdout.strip().split("\n")]  # a subject is one line
    commit, day = commits[0][0], commits[0][1]
    subjects = [subject for _, _, subject in commits]
    release, since = release_of(subjects)
    if release:
        shown = release + (f" +{since}" if since else "")
    else:
        merged = merged_of(subjects)
        shown = f"{merged} · {commit}" if merged else commit
    edited = status.returncode == 0 and bool(status.stdout.strip())
    return {"version": shown + (" · edited" if edited else ""), "commit": commit, "date": day, "edited": edited}


def version(root: Path = ROOT) -> str:
    """This copy's version as the page shows it (describe)."""
    return describe(root)["version"]


def relation(root: Path = ROOT, upstream: str = "origin/main") -> str:
    """How this copy's HEAD stands to the repository's main, once fetched: "same"; "behind" (a
    fast-forward away); "ahead" (only commits of its own on top); "rewritten" (no commit in common,
    and every commit here is also upstream as the same change under another id: the history was
    rewritten, and this copy has nothing of its own); "diverged" (no commit in common, and commits
    of its own: a rewrite, with work of the friend's on top); "forked" (a commit in common, and both
    sides have moved on: an ordinary fork, no rewrite); or "unknown" (git failed, so nothing may be
    claimed). git cherry compares what the commits change, not their names."""
    head = git("rev-parse", "HEAD", root=root)
    tip = git("rev-parse", upstream, root=root)
    if head.returncode or tip.returncode:
        return "unknown"
    if head.stdout.strip() == tip.stdout.strip():
        return "same"
    for old, new, answer in (("HEAD", upstream, "behind"), (upstream, "HEAD", "ahead")):
        code = git("merge-base", "--is-ancestor", old, new, root=root).returncode
        if code == 0:
            return answer
        if code != 1:  # 1 alone means "not an ancestor"; anything else is an error
            return "unknown"
    base = git("merge-base", "HEAD", upstream, root=root).returncode
    if base == 0:
        return "forked"
    if base != 1:
        return "unknown"
    cherry = git("cherry", upstream, "HEAD", root=root)
    if cherry.returncode:
        return "unknown"
    mine = [line for line in cherry.stdout.splitlines() if line.startswith("+")]
    return "diverged" if mine else "rewritten"


def check(root: Path = ROOT) -> dict | None:
    """Whether the repository has commits this copy lacks: {"behind": n, "latest": "v1.3" or None},
    the latest being the private repository's latest pull request, "#43", where it has no release.
    None when it can't tell: not a git checkout, not on main, no origin, or offline."""
    try:
        if git("rev-parse", "--abbrev-ref", "HEAD", root=root).stdout.strip() != "main":
            return None
        if git("fetch", "--quiet", "origin", "main", root=root, timeout=30).returncode != 0:
            return None
        rewritten = relation(root) in ("rewritten", "diverged")  # not "forked": that is no rewrite
        if rewritten:  # the same releases under new ids are not newer: count only what is new
            behind = git("rev-list", "--count", "--right-only", "--cherry-pick", "--no-merges",
                         "HEAD...origin/main", root=root).stdout.strip()
        else:
            behind = git("rev-list", "--count", "HEAD..origin/main", root=root).stdout.strip()
        subjects = git("log", "--format=%s", "-200", "origin/main", root=root).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return None
    found = {"behind": int(behind or 0), "latest": release_of(subjects)[0] or merged_of(subjects)}
    return {**found, "rewritten": True} if rewritten else found


def named(paths: list[str], most: int = 5) -> str:
    """Paths for a message: the first few, then how many more."""
    shown = ", ".join(paths[:most])
    return shown + (f" and {len(paths) - most} more" if len(paths) > most else "")


def same_as_incoming(root: Path, path: str, upstream: str) -> bool:
    """Whether the file at path is, byte for byte, the one the update brings there: both regular
    files, and git's hash of this one is the update's blob. hash-object applies the path's filters
    (line endings, .gitattributes), as git does when it compares a file with a commit, so "the same"
    means what git would store."""
    entry = git("--literal-pathspecs", "ls-tree", "-z", upstream, "--", path, root=root).stdout.rstrip("\0")
    meta, _, listed = entry.partition("\t")
    mode, kind, blob = (meta.split() + ["", "", ""])[:3]
    if listed != path or kind != "blob" or mode not in ("100644", "100755"):  # not a link, not a submodule
        return False
    local = root / path
    if local.is_symlink() or not local.is_file():
        return False
    hashed = git("--literal-pathspecs", "hash-object", "--", path, root=root)
    return hashed.returncode == 0 and hashed.stdout.strip() == blob


def in_the_way(root: Path, upstream: str = "origin/main") -> tuple[list[str], list[str]] | None:
    """The files the update adds that this folder already has, untracked and not ignored (git won't
    write over those, and refuses the whole update): (the ones the same as the update's, the ones
    that aren't). None when git can't tell. Ignored files aren't asked about: git writes over them,
    and the data folder is one."""
    added = git("diff", "-z", "--name-only", "--no-renames", "--diff-filter=A", "HEAD", upstream, root=root)
    if added.returncode:
        return None
    paths = [path for path in added.stdout.split("\0") if path]
    if not paths:
        return [], []
    # Only the paths the update adds are asked about, so nothing else in the folder is ever listed.
    found = git("--literal-pathspecs", "ls-files", "-z", "--others", "--exclude-standard", "--", *paths, root=root)
    if found.returncode:
        return None
    same: list[str] = []
    different: list[str] = []
    for path in (path for path in found.stdout.split("\0") if path):
        (same if same_as_incoming(root, path, upstream) else different).append(path)
    return same, different


def put_back(root: Path, removed: dict[str, tuple[bytes, int]]) -> None:
    """Put back files set aside for an update that then didn't go through, as they were."""
    for path, (data, mode) in removed.items():
        local = root / path
        if not local.exists():
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
            os.chmod(local, stat.S_IMODE(mode))


def update(root: Path = ROOT) -> tuple[bool, str]:
    """Fast-forward main to the repository's. Returns whether it changed anything, and what to say."""
    removed: dict[str, tuple[bytes, int]] = {}  # files set aside for the update's copies, to put back if it fails
    try:
        if git("rev-parse", "--abbrev-ref", "HEAD", root=root).stdout.strip() != "main":
            return False, "This copy isn't on main, so it wasn't updated."
        if git("status", "--porcelain", "--untracked-files=no", root=root).stdout.strip():
            return False, "This copy has changes of yours to its files, so it wasn't updated. Commit or undo them first."
        before = version(root)
        fetched = git("fetch", "--quiet", "origin", "main", root=root, timeout=120)
        if fetched.returncode != 0:
            return False, f"The update didn't go through: {(fetched.stderr or fetched.stdout).strip()}"
        how = relation(root)
        if how == "diverged":
            return False, REWRITTEN + (
                "This copy has commits of its own, so it wasn't updated and nothing was changed. "
                "To bring them across, run this in this folder: git fetch origin && git rebase origin/main "
                "(if it stops, git rebase --abort puts everything back). Your data folder is not touched either way.")
        if how == "forked":
            return False, (
                "This copy has commits of its own, and the repository has moved on, so it wasn't updated and "
                "nothing was changed. To bring your commits across, run this in this folder: "
                "git fetch origin && git rebase origin/main "
                "(if it stops, git rebase --abort puts everything back). Your data folder is not touched either way.")
        if how == "unknown":
            return False, "The update didn't go through: git couldn't compare this copy with the repository's, so nothing was changed."
        kept = ""
        if how in ("behind", "rewritten"):
            # The very same file (Flightdeck wrote flightdeck.app.toml before the repository tracked it) is
            # set aside for the update's copy; one that differs stops the update before anything is changed.
            clashes = in_the_way(root)
            if clashes is None:
                return False, "The update didn't go through: git couldn't list the files it brings, so nothing was changed."
            same, different = clashes
            if different:
                one = len(different) == 1
                return False, (
                    f"The update didn't go through: it brings {'a file' if one else 'files'} this folder already has, "
                    f"and yours {'isn' if one else 'aren'}'t the same: {named(different)}. Nothing was changed. "
                    f"Move or rename {'it' if one else 'them'} out of this folder, then update again. "
                    "Your data folder is not touched either way.")
            for path in same:
                local = root / path
                removed[path] = (local.read_bytes(), local.stat().st_mode)
                local.unlink()
        if how == "rewritten":
            old = git("rev-parse", "HEAD", root=root).stdout.strip()
            branch = f"before-rewrite-{old[:7]}"
            git("branch", "-f", branch, old, root=root)
            # checkout -B stops, changing nothing, rather than write over a file of yours that
            # isn't tracked and that the new history adds
            moved = git("checkout", "--quiet", "-B", "main", "origin/main", root=root, timeout=120)
            if moved.returncode != 0:
                put_back(root, removed)
                return False, f"The update didn't go through: {(moved.stderr or moved.stdout).strip()}"
            kept = f" The repository had rewritten its history, so this copy moved onto the new one; the old one is kept as the branch {branch}."
        else:
            pulled = git("merge", "--ff-only", "--quiet", "origin/main", root=root, timeout=120)
            if pulled.returncode != 0:
                put_back(root, removed)
                return False, f"The update didn't go through: {(pulled.stderr or pulled.stdout).strip()}"
    except (OSError, subprocess.SubprocessError) as error:
        put_back(root, removed)
        return False, f"The update didn't run: {error}"
    after = version(root)
    if removed:
        kept += (f" {named(list(removed))} {'was' if len(removed) == 1 else 'were'} already here, the same as the "
                 "update's, so the update's copy took its place.")
    if after == before:
        return False, f"Already up to date ({after})." + kept
    return True, f"Updated from {before} to {after}.{kept} Restart the page to use it: close it, then open it again."


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["update"] and len(argv) <= 2:
        changed, message = update(Path(argv[1]) if len(argv) == 2 else ROOT)
        print(message)
        return 0 if changed or message.startswith("Already") else 1
    print(f"This copy: {version() or 'not a git checkout'}")
    found = check()
    if found and found["behind"]:
        print(f"A newer version is out ({found['latest'] or 'new commits'}): uv run updates.py update")
    elif found:
        print("It's up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
