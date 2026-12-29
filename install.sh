#!/bin/sh
# Personal Finance, set up on a Mac in one step. When it finishes, Personal Finance is on your
# Desktop: double-click it to open the page.
#
# Paste this line into Terminal (Applications > Utilities) and press Return:
#
#   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.sh)"
#
# In a copy you already have, run it from that folder instead: sh install.sh
#
# It installs only what is missing, all of it into your own home folder, and asks for no password
# itself. Apple's Command Line Tools come through a window of Apple's. In order:
#
#   1. Apple's Command Line Tools, which bring git. macOS asks you to click Install.
#   2. uv, which runs the Python this tracker is pinned to.
#   3. Your copy, in ~/personal-finance, and its Python packages. A copy that's already there is
#      brought up to date, unless it has changes of yours.
#   4. Personal Finance on your Desktop, which starts the page and opens it. It also answers the
#      link bs-personal-finance://launch, which the Launch button on seanbattey.com uses.
#
# Run it again whenever you like: what is done is skipped, your copy is brought up to the newest
# version, and Personal Finance on the Desktop is made again, which is how to bring it back or point
# it at a copy you moved. Everything it runs
# prints into ~/Library/Logs/Personal Finance install.log.
#
# Options:
#   --dir FOLDER   where the copy goes (default ~/personal-finance). Run from inside a copy,
#                  that copy is used.
#   --no-open      don't open the page at the end
#   --link APP     only give APP, a Personal Finance made before v1.25, the link above;
#                  Personal Finance does it itself when opened (launch.sh)
#
# Only macOS for now. On Linux, follow Get started in README.md.

set -u

REPO_URL=${PF_REPO_URL:-https://github.com/BatteyS/BS-Personal-Finance.git}
README_URL="https://github.com/BatteyS/BS-Personal-Finance#get-started"
UV_VERSION=0.13.6   # the uv fetched where there is none; install.ps1 and the Dockerfile name the same
APP_NAME="Personal Finance"
APP_ID="io.github.batteys.bs-personal-finance"
URL_SCHEME="bs-personal-finance"   # the Desktop app answers bs-personal-finance://launch
DESKTOP=${PF_DESKTOP:-$HOME/Desktop}
LOG="$HOME/Library/Logs/Personal Finance install.log"
MIN_MACOS=13

BOLD=$(printf '\033[1m'); PLAIN=$(printf '\033[0m')
[ -t 1 ] || { BOLD=; PLAIN=; }
step() { printf '\n%s%s%s\n' "$BOLD" "$*" "$PLAIN"; }
ok()   { printf '  %sok%s    %s\n' "$BOLD" "$PLAIN" "$*"; }
note() { printf '        %s\n' "$*"; }
quiet() { "$@" >>"$LOG" 2>&1; }
die() {
  printf '\n%sStopped:%s %s\n\nRunning the same command again picks up where this stopped.\n' "$BOLD" "$PLAIN" "$*" >&2
  exit 1
}
show_log_tail() {
  printf '\n  The end of %s:\n' "$LOG"
  tail -n 15 "$LOG" 2>/dev/null | sed 's/^/    /'
}

DIR=
OPEN=1
LINK=
UPDATED=
# Options after the one line above: bash -c hands the script the first of them as $0.
case $0 in -h|--?*) set -- "$0" "$@" ;; esac
while [ $# -gt 0 ]; do
  case $1 in
    --dir) [ $# -ge 2 ] || die "--dir needs a folder after it."; DIR=$2; shift ;;
    --no-open) OPEN= ;;
    --link) [ $# -ge 2 ] || die "--link needs the app after it."; LINK=$2; shift ;;
    -h|--help)
      if [ -f "$0" ]; then sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'
      else echo "The options are --dir FOLDER, --no-open and --link APP. More: $README_URL"; fi
      exit 0 ;;
    *) die "$1 isn't an option. The options are --dir FOLDER, --no-open and --link APP." ;;
  esac
  shift
done

# A copy of this tracker: a folder with the dashboard and the launcher in it.
is_copy() { [ -f "$1/dashboard.py" ] && [ -f "$1/launch.sh" ]; }

# Run from inside a copy (sh install.sh), that copy is used.
here=
case $0 in -h|--*) ;; *) here=$(cd "$(dirname "$0")" 2>/dev/null && pwd -P) ;; esac
if [ -z "$DIR" ] && [ -n "$here" ] && is_copy "$here"; then
  DIR=$here
fi
DIR=${DIR:-$HOME/personal-finance}
case $DIR in /*) ;; *) DIR="$(pwd -P)/$DIR" ;; esac

# ------------------------------------------------------------------ checks

preflight() {
  [ "$(uname -s)" = Darwin ] || die "This installer is for macOS. On Linux, follow Get started in README.md: $README_URL"
  [ "$(id -u)" != 0 ] || die "Run it as yourself, without sudo. Everything goes into your own home folder."
  mkdir -p "$(dirname "$LOG")" 2>/dev/null
  # In a shell of its own: run by sh, a failed redirection on ":" ends the shell it happens in.
  ( : >"$LOG" ) 2>/dev/null || LOG=/dev/null
  version=$(sw_vers -productVersion 2>/dev/null)
  major=${version%%.*}
  case $major in ''|*[!0-9]*) major=0 ;; esac
  [ "$major" -ge "$MIN_MACOS" ] || die "This Mac has macOS ${version:-of an unknown version}; Personal Finance needs macOS $MIN_MACOS (Ventura) or newer. A newer macOS, if this Mac can take one, is in System Settings > General > Software Update."
  ok "macOS $version, $(uname -m)"
  date "+--- install.sh, %Y-%m-%d %H:%M:%S, macOS $version, $(uname -m)" >>"$LOG"
  for d in "$HOME/.local" "$HOME/.local/bin"; do
    if [ -e "$d" ] && [ ! -w "$d" ]; then
      die "$d belongs to another user (usually root, from an earlier sudo), so uv can't install into it. Give it back to yourself with: sudo chown -R $(id -un) \"$HOME/.local\""
    fi
  done
}

# -------------------------------------------------------- git (Command Line Tools)

# A git that runs. Without the Command Line Tools, /usr/bin/git is only a stub that opens Apple's
# install window, so ask xcode-select first.
git_ok() { xcode-select -p >/dev/null 2>&1 && git --version >/dev/null 2>&1; }

ensure_git() {
  step "1. git (Apple's Command Line Tools)"
  if git_ok; then
    ok "$(git --version)"
    return
  fi
  note "macOS will open a window asking to install the Command Line Tools: click Install."
  xcode-select --install >>"$LOG" 2>&1
  note "Waiting for them to finish (several minutes)..."
  waited=0
  until git_ok; do
    sleep 10
    waited=$((waited + 10))
    [ "$waited" -ge 3600 ] && die "The Command Line Tools haven't finished after an hour. When the window says they're installed, run this again."
  done
  ok "$(git --version)"
}

# ---------------------------------------------------------------------- uv

find_uv() {
  UV=
  for c in "$(command -v uv 2>/dev/null)" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" \
           /opt/homebrew/bin/uv /usr/local/bin/uv; do
    if [ -n "$c" ] && [ -x "$c" ]; then UV=$c; return 0; fi
  done
  return 1
}

ensure_uv() {
  step "2. uv, which runs Python"
  if find_uv; then
    ok "$("$UV" --version 2>/dev/null) at $UV"
    return
  fi
  note "Installing uv $UV_VERSION from astral.sh..."
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" 2>>"$LOG" | sh >>"$LOG" 2>&1
  find_uv || { show_log_tail; die "uv didn't install: see above."; }
  ok "$("$UV" --version 2>/dev/null) at $UV"
}

# ---------------------------------------------------------------- the copy

# Bring a copy that's already there up to date with updates.py, which never writes over anything of
# yours. The newest one, from the repository: the copy's own may be from before December 2026, when
# the repository's history was replaced, and couldn't follow it.
update_copy() {
  [ -d "$DIR/.git" ] || return 0
  before=$(git -C "$DIR" rev-parse HEAD 2>/dev/null)
  said=
  if newest=$(mktemp -d "${TMPDIR:-/tmp}/personal-finance-update.XXXXXX"); then
    if GIT_TERMINAL_PROMPT=0 quiet git -C "$DIR" fetch --quiet origin main &&
       git -C "$DIR" show origin/main:updates.py >"$newest/updates.py" 2>>"$LOG"; then
      said=$(cd "$DIR" && "$UV" run --quiet --no-project "$newest/updates.py" update "$DIR" 2>>"$LOG")
    fi
    rm -rf "$newest"
  fi
  if [ -z "$said" ]; then
    note "It couldn't be brought up to date just now (see $LOG); it works as it is."
    return 0
  fi
  printf '%s\n' "$said" >>"$LOG"
  [ "$(git -C "$DIR" rev-parse HEAD 2>/dev/null)" = "$before" ] || UPDATED=yes
  case $said in
    Updated*|Already*) ok "${said%% Restart the page*}" ;;   # restart_page sees to that
    *) note "$said" ;;
  esac
}

# A page started before the update still runs the old code: stop it, so it starts again on the new.
# First, take down phone access, which was removed, if this Mac had it on: its LaunchAgent and
# Tailscale address (phone_cleanup.py; nothing happens where it was never on).
restart_page() {
  [ -n "$UPDATED" ] || return 0
  (cd "$DIR" && quiet "$UV" run phone_cleanup.py)
  quiet /bin/sh "$DIR/launch.sh" --stop
}

ensure_copy() {
  step "3. Your copy"
  if [ -e "$DIR" ] && ! is_copy "$DIR"; then
    die "$DIR is already there and isn't a copy of Personal Finance. Move it, or name another folder: add --dir ~/some-other-folder to the command."
  fi
  if [ ! -e "$DIR" ]; then
    GIT_TERMINAL_PROMPT=0 quiet git clone --quiet "$REPO_URL" "$DIR" ||
      { show_log_tail; die "Couldn't download Personal Finance from $REPO_URL: see above."; }
    ok "made $DIR"
  else
    ok "$DIR"
    update_copy
  fi
  case $DIR in
    "$HOME/Documents"/*|"$HOME/Desktop"/*|"$HOME/Library/Mobile Documents"/*)
      note "This folder may be kept in iCloud Drive, which can move files to the cloud and"
      note "break the Python packages. A folder that isn't synced, like ~/personal-finance, is safer." ;;
  esac
  note "Installing Python and the packages (a minute or two the first time)..."
  (cd "$DIR" && "$UV" sync) >>"$LOG" 2>&1 || { show_log_tail; die "The packages didn't install: see above."; }
  ok "packages installed"
  mkdir -p "$DIR/data"
}

# --------------------------------------------------------- the Desktop app

# Whether $1 is a Personal Finance this installer made.
ours() {
  [ -d "$1" ] && [ "$(plutil -extract CFBundleIdentifier raw -o - "$1/Contents/Info.plist" 2>/dev/null)" = "$APP_ID" ]
}

# Whether the app $1 answers the link bs-personal-finance://launch: its Info.plist declares the
# scheme. An app made before v1.25 doesn't, and updating the copy never makes the app anew.
has_link() {
  [ "$(plutil -extract CFBundleURLTypes.0.CFBundleURLSchemes.0 raw -o - "$1/Contents/Info.plist" 2>/dev/null)" = "$URL_SCHEME" ]
}

# Declare the scheme in the app $1's Info.plist (main.applescript handles the link). Editing the
# bundle breaks its signature, so it is sealed again, or Apple silicon may refuse to open it.
# codesign won't seal a bundle with Finder's info on it, which an app that has sat on the Desktop
# has, so that goes first. If it can't be sealed, Info.plist goes back as it was, which the old
# seal still matches: the app opens as before, just without the link.
add_link() {
  plist="$1/Contents/Info.plist"
  before=$(mktemp "${TMPDIR:-/tmp}/personal-finance-plist.XXXXXX") || return 1
  cp "$plist" "$before" || { rm -f "$before"; return 1; }
  if quiet plutil -insert CFBundleURLTypes -json "[{\"CFBundleURLName\":\"$APP_ID\",\"CFBundleURLSchemes\":[\"$URL_SCHEME\"]}]" "$plist"; then
    xattr -rd com.apple.FinderInfo "$1" 2>/dev/null
    xattr -rd com.apple.ResourceFork "$1" 2>/dev/null
    if quiet codesign --force --sign - "$1"; then
      rm -f "$before"
      return 0
    fi
    cp "$before" "$plist"
  fi
  rm -f "$before"
  return 1
}

# Tell LaunchServices about the app $1 now, so the link works before anything has opened it. On a
# macOS without lsregister, the first open registers it.
register_app() {
  lsregister=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
  if [ -x "$lsregister" ]; then quiet "$lsregister" -f "$1"; fi
}

make_app() {
  dest=$1
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/personal-finance-app.XXXXXX") || return 1
  app="$tmp/$APP_NAME.app"
  cat >"$tmp/main.applescript" <<'EOF'
-- Personal Finance, made by install.sh: opens the page, starting it first if it isn't running.
-- Contents/Resources/open.sh names the copy. A double-click opens the page, and so does the
-- link bs-personal-finance://launch (the Launch button on seanbattey.com): whatever follows
-- the scheme is ignored.
on run
	openPage()
end run

on open location theURL
	openPage()
end open location

on openPage()
	set opener to (POSIX path of (path to me)) & "Contents/Resources/open.sh"
	try
		do shell script "/bin/sh " & quoted form of opener
	on error errorText number errorNumber
		if errorNumber is not -128 then
			display dialog errorText buttons {"OK"} default button "OK" with title "Personal Finance" with icon caution
		end if
	end try
end openPage
EOF
  quiet osacompile -o "$app" "$tmp/main.applescript" || return 1
  # The app's own icon (icon.py) in place of the script icon. The asset catalog holds the old one,
  # and would win over applet.icns.
  if (cd "$DIR" && "$UV" run --quiet icon.py --iconset "$tmp/icon.iconset") >>"$LOG" 2>&1 &&
     quiet iconutil -c icns "$tmp/icon.iconset" -o "$app/Contents/Resources/applet.icns"; then
    rm -f "$app/Contents/Resources/Assets.car"
    quiet plutil -remove CFBundleIconName "$app/Contents/Info.plist"
  fi
  quoted=$(printf '%s' "$DIR" | sed "s/'/'\\\\''/g")
  cat >"$app/Contents/Resources/open.sh" <<EOF
#!/bin/sh
# Personal Finance, made by install.sh for the copy below. Run install.sh in that copy again to
# make it anew, or to point it at a copy you moved.
FOLDER='$quoted'
if [ ! -f "\$FOLDER/launch.sh" ]; then
  echo "Personal Finance can't find its folder, \$FOLDER. If you moved or renamed it, open Terminal in its new place and run: sh install.sh. That puts a new Personal Finance on the Desktop." >&2
  exit 1
fi
exec /bin/sh "\$FOLDER/launch.sh"
EOF
  quiet plutil -replace CFBundleIdentifier -string "$APP_ID" "$app/Contents/Info.plist" || return 1
  # The link bs-personal-finance://launch opens this app; adding it seals the edited app again.
  add_link "$app" || return 1
  rm -rf "$dest" && mv "$app" "$dest" || return 1
  register_app "$dest"
  rm -rf "$tmp"
}

ensure_app() {
  step "4. Personal Finance on your Desktop"
  note "If macOS asks whether Terminal may use your Desktop folder, click Allow."
  APP="$DESKTOP/$APP_NAME.app"
  if [ -e "$APP" ] && ! ours "$APP"; then
    die "$DESKTOP already has something else called $APP_NAME, which stays as it is. Rename it, then run this again."
  fi
  mkdir -p "$DESKTOP" 2>/dev/null
  make_app "$APP" || { show_log_tail; die "Couldn't make $APP: see above."; }
  ok "$APP"
  ensure_inbox_link
}

# Finance inbox on the Desktop: a link to data/inbox, where a saved export imports by itself when
# the page opens. Something else by that name is left as it is, a link of the user's own too: only
# one to a copy's data/inbox, or one that leads nowhere, is made anew.
ensure_inbox_link() {
  link="$DESKTOP/Finance inbox"
  mkdir -p "$DIR/data/inbox"
  case $(readlink "$link") in */data/inbox) inbox_link=yes ;; *) inbox_link= ;; esac
  if [ -e "$link" ] && [ -z "$inbox_link" ]; then
    note "$link is something else, so the inbox has no Desktop link. It is $DIR/data/inbox."
    return 0
  fi
  ln -sfn "$DIR/data/inbox" "$link" && ok "$link"
}

# --------------------------------------------------------------------- run

# --link APP: what launch.sh runs, once the app has quit, when an app made before the link existed
# opens the page. That app gets the link and nothing else changes: not the copy, not the page.
if [ -n "$LINK" ]; then
  ours "$LINK" || die "$LINK isn't a Personal Finance this installer made, or macOS didn't let it be read, so it was left as it is."
  if ! has_link "$LINK"; then
    add_link "$LINK" || { show_log_tail; die "Couldn't give $LINK the link: see above."; }
  fi
  register_app "$LINK"
  ok "$LINK answers $URL_SCHEME://launch"
  exit 0
fi

step "Personal Finance"
preflight
ensure_git
ensure_uv
ensure_copy
restart_page
ensure_app

step "Done"
note "Double-click Personal Finance on your Desktop whenever you want the page. It opens in your"
note "browser, with no Terminal window, and stops by itself twenty minutes after its last tab closes."
if [ ! -f "$DIR/data/accounts.toml" ] || [ ! -f "$DIR/data/budget.toml" ]; then
  note "Until you set it up, it shows example accounts and an example budget: see Set it up in"
  note "$DIR/README.md."
fi
if [ -n "$OPEN" ]; then
  /bin/sh "$DIR/launch.sh" || die "The page didn't open: see the message above."
fi
