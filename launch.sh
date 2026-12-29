#!/bin/sh
# Opens the page: starts it in the background if it is not already running, waits until it
# answers, then opens it in your browser. Personal Finance on the Desktop runs this (install.sh
# makes it), and it works from a terminal too:
#
#     sh launch.sh           # start the page if need be, then open it
#     sh launch.sh --stop    # stop the page this copy started
#
# After a move to a server, server.url in the data folder holds the page's address there, and
# this opens that instead (README, On a server).
#
# The page runs with no Terminal window. Streamlit can't tell when its last tab closes, so the
# launcher watches the page's open connections (each tab holds one) and stops the page once it
# has had none for twenty minutes. It takes the first free port from 8501 up, and a page this copy
# already started is opened rather than started twice. What it prints goes to
# ~/Library/Logs/Personal Finance.log. When it can't start, this exits 1 and says why on stderr,
# which Personal Finance on the Desktop shows in a dialog.

cd "$(dirname "$0")" || exit 1
ROOT=$(pwd -P)
LOG="$HOME/Library/Logs/Personal Finance.log"
# "<pid> <port>" of the page this copy started; gitignored. While a launcher brings the copy up to
# date, before its page has a port, "<the launcher's pid> <the first port> updating".
PIDFILE="$ROOT/.page.pid"
IDLE_MINUTES=${PF_IDLE_MINUTES:-20}
FIRST_PORT=${PF_PORT:-8501}
LAST_PORT=$((FIRST_PORT + 9))

# Opened from Finder, PATH is only /usr/bin:/bin:/usr/sbin:/sbin. Add what /etc/paths.d names,
# then the places uv installs itself.
if [ -x /usr/libexec/path_helper ]; then
  eval "$(/usr/libexec/path_helper -s)"
fi
PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export PATH
[ -n "${LANG:-}" ] || LANG=en_US.UTF-8   # Finder sets no locale; Python and git expect UTF-8
export LANG

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

notify() {
  osascript -e "display notification \"$1\" with title \"Personal Finance\"" >/dev/null 2>&1 || :
}

mkdir -p "$(dirname "$LOG")" 2>/dev/null
# Keep the log from growing forever: past 1 MB, keep its last 200 KB, in the same
# file, since a running page still writes to it.
if [ -f "$LOG" ] && [ "$(wc -c <"$LOG")" -gt 1000000 ]; then
  tail -c 200000 "$LOG" >"$LOG.tmp" && cat "$LOG.tmp" >"$LOG"
  rm -f "$LOG.tmp"
fi

# After a move to a server (README, On a server), the page lives there: server.url in the data
# folder holds its address, and opening Personal Finance opens that instead of starting a page on
# the copy left here. Delete the file to use this copy's page again.
MOVED="${FINANCE_DATA_DIR:-$ROOT/data}/server.url"
if [ $# -eq 0 ] && [ -s "$MOVED" ]; then
  read -r url <"$MOVED"
  url=$(printf '%s' "$url" | tr -d '\r')   # a file saved on Windows
  case $url in
    https://?*) ;;
    *) fail "$MOVED should hold the page's address on your server, starting https://. Fix it, or delete it to use the page on this Mac again." ;;
  esac
  if [ -n "${PF_NO_BROWSER:-}" ]; then echo "$url"; exit 0; fi   # for tests
  open "$url" 2>/dev/null || fail "No browser opened. Open $url in yours."
  exit 0
fi

UV=
for c in "$(command -v uv 2>/dev/null)" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" \
         /opt/homebrew/bin/uv /usr/local/bin/uv; do
  if [ -n "$c" ] && [ -x "$c" ]; then UV=$c; break; fi
done
# --serve-always PORT: what phone access's LaunchAgent ran, until phone access was removed (18 Dec
# 2026). A copy that updates runs this new launch.sh the next time launchd restarts that agent, so
# this takes the agent down, with the Tailscale address it kept, and exits. launchd then stops
# restarting it. It needs no uv: a Mac without one gets the shell steps alone. Delete this
# block, retire_phone and its call below after 1 Jun 2027.
PHONE_LABEL=io.github.batteys.bs-personal-finance.page
PHONE_PLIST="$HOME/Library/LaunchAgents/$PHONE_LABEL.plist"

phone_agent_present() {
  [ -f "$PHONE_PLIST" ] || launchctl print "gui/$(id -u)/$PHONE_LABEL" >/dev/null 2>&1
}

# Take phone access down where it is on, and do nothing where it isn't: phone_cleanup.py does the
# whole of it (Tailscale, the old service worker, the agent's file, then the agent), and these
# shell steps repeat the agent's part in case uv or Python couldn't run it.
retire_phone() {
  phone_agent_present || return 0
  date "+--- %Y-%m-%d %H:%M:%S taking down phone access, which was removed" >>"$LOG"
  if [ -z "$UV" ] || ! "$UV" run --quiet phone_cleanup.py >>"$LOG" 2>&1; then
    # The shell steps below can't touch Tailscale, so say how to turn its address off by hand.
    echo "Phone access's cleanup couldn't run, so a Tailscale address for it may still be up: turn it off with: tailscale serve --https=443 off" | tee -a "$LOG" >&2
  fi
  rm -f "$PHONE_PLIST"
  launchctl bootout "gui/$(id -u)/$PHONE_LABEL" >/dev/null 2>&1 || :
}

if [ "${1:-}" = --serve-always ]; then
  retire_phone
  exit 0
fi

[ -n "$UV" ] || fail "Personal Finance needs uv, which is not installed. Open Terminal and run:

sh \"$ROOT/install.sh\"

It installs what is missing."

# Whether something answers on port $1 ("up") or nothing does ("free"). Never through a proxy.
probe() {
  curl -s --noproxy '*' -o /dev/null -m "${2:-2}" "http://127.0.0.1:$1/_stcore/health"
  [ $? -eq 7 ] && echo free || echo up
}

# Whether another program holds port $1 on ::1, which a browser may try first for localhost.
taken_on_ipv6() {
  curl -g -s --noproxy '*' -o /dev/null -m 2 "http://[::1]:$1/"
  [ $? -ne 7 ]
}

# Whether process $1 is a page, or the launcher (--serve) still getting one ready. The record
# outlives a crash or a restart of the Mac, and its number may be another program's by then.
is_page() {
  case $(ps -ww -o command= -p "$1" 2>/dev/null) in
    *"streamlit run dashboard.py"*|*"launch.sh --serve "*) return 0 ;;
  esac
  return 1
}

# The port of the page this copy started, if it is still running and answering.
our_port() {
  [ -f "$PIDFILE" ] || return 1
  read -r pid port state <"$PIDFILE" 2>/dev/null || return 1
  [ -z "$state" ] && is_page "$pid" && [ "$(probe "$port")" = up ] && echo "$port"
}

# The port of a page another click started in the last five minutes, which may not answer yet.
starting_port() {
  [ -n "$(find "$PIDFILE" -mmin -5 2>/dev/null)" ] || return 1
  read -r pid port state <"$PIDFILE" 2>/dev/null || return 1
  [ -z "$state" ] && is_page "$pid" && echo "$port"
}

# Whether the record is of a launcher that is still bringing the copy up to date. Its port says
# nothing yet: another program may hold it.
updating() {
  [ -n "$(find "$PIDFILE" -mmin -5 2>/dev/null)" ] || return 1   # an older one was left behind
  read -r launcher first_port state <"$PIDFILE" 2>/dev/null || return 1
  [ "$state" = updating ] || return 1
  case $(ps -ww -o command= -p "$launcher" 2>/dev/null) in *launch.sh*) return 0 ;; esac
  return 1
}

# Whether the record is this launcher's own.
own_record() {
  [ "$(cut -d' ' -f1 "$PIDFILE" 2>/dev/null)" = "$$" ]
}

open_page() {
  if [ -n "${PF_NO_BROWSER:-}" ]; then echo "http://localhost:$1/"; return; fi   # for tests
  open "http://localhost:$1/" 2>/dev/null ||
    fail "The page is running, but no browser opened. Open http://localhost:$1/ in yours."
}

# How many connections the page on port $1 has open: one per open tab. Counted by the page's end of
# each, not by process: uv run's child is the one that holds them.
connections() {
  lsof -nP -iTCP:"$1" -sTCP:ESTABLISHED 2>/dev/null | awk -v end=":$1->" 'index($0, end)' | wc -l | tr -d ' '
}

# The home-screen icon (for a phone's Add to Home Screen), served from Streamlit's static folder
# (gitignored). Drawn again whenever icon.py is newer, so an update that changes the icon changes
# the phone's too.
draw_icon() {
  [ static/apple-touch-icon.png -nt icon.py ] || "$UV" run --quiet icon.py static/apple-touch-icon.png || :
}

# The browser tab's icon. Safari shows only the favicon Streamlit's page names as it loads, never
# the one the page swaps in later, so icon.py puts the app's icon there in this copy's Streamlit,
# under an address of its own (icon.py says why). Before the page starts, so its first load has it.
tab_icon() {
  "$UV" run --quiet icon.py --favicon || :
}

# The names the page answers (server.allowedHosts): config.toml's, plus any a server's deploy sets
# (hosts.py). Streamlit takes the whole list or none, so
# this is passed as STREAMLIT_SERVER_ALLOWED_HOSTS; empty, config.toml's list stands.
page_hosts() {
  "$UV" run --quiet hosts.py 2>/dev/null || :
}

# A page starts on the newest version: before starting one, bring this copy up to date, as
# install.sh does when run again (updates.py: a fast-forward of main, never over a change of yours,
# and nothing when offline or off main). What it says goes to the log. PF_NO_UPDATE=1 skips it.
update_copy() {
  [ -z "${PF_NO_UPDATE:-}" ] || return 0
  date "+--- %Y-%m-%d %H:%M:%S bringing the copy up to date" >>"$LOG"
  "$UV" run --quiet updates.py update >>"$LOG" 2>&1 || :
}

# Personal Finance on the Desktop answers the link bs-personal-finance://launch, the Launch button
# on seanbattey.com, only when install.sh v1.25 or later made it, and an update never makes the app
# anew. Opened by an app without the link (the applet up this launcher's line of parents; from a
# terminal there is none), give it the link with install.sh --link, in the background once the app
# has quit, so the app isn't changed while it runs.
link_app() {
  applet_pid=$$
  while [ "${applet_pid:-1}" -gt 1 ]; do
    exe=$(ps -o comm= -p "$applet_pid" 2>/dev/null)
    case $exe in */Contents/MacOS/applet) break ;; esac
    applet_pid=$(ps -o ppid= -p "$applet_pid" 2>/dev/null | tr -d ' ')
  done
  [ "${applet_pid:-1}" -gt 1 ] || return 0
  applet=${exe%/Contents/MacOS/applet}
  [ "$(plutil -extract CFBundleURLTypes.0.CFBundleURLSchemes.0 raw -o - "$applet/Contents/Info.plist" 2>/dev/null)" = bs-personal-finance ] &&
    return 0
  date "+--- %Y-%m-%d %H:%M:%S giving $applet the link, once it has quit" >>"$LOG"
  nohup /bin/sh -c 'while kill -0 "$1" 2>/dev/null; do sleep 1; done; exec /bin/sh "$2" --link "$3"' \
    link_app "$applet_pid" "$ROOT/install.sh" "$applet" >>"$LOG" 2>&1 </dev/null &
}

# --serve PORT [LAUNCHER]: what start_on runs in the background, with its own pid. Runs the page and watches it: once it has
# had no connections for IDLE_MINUTES, it stops it.
if [ "${1:-}" = --serve ]; then
  port=$2
  # --stop was run since the launcher looked. A launcher from before an update names no pid.
  [ -z "${3:-}" ] || [ "$(cut -d' ' -f1 "$PIDFILE" 2>/dev/null)" = "$3" ] || exit 0
  # This process stands in the record until the page runs: the steps before it can take a while, as
  # the first uv run after an update installs its packages.
  echo "$$ $port" >"$PIDFILE"
  # Here rather than before the update, so the first open after an update that brought link_app
  # runs it: the launcher that started this page is the old code, this is the new.
  link_app
  draw_icon
  tab_icon
  STREAMLIT_SERVER_ALLOWED_HOSTS=$(page_hosts) \
    "$UV" run streamlit run dashboard.py --server.port "$port" --server.address localhost \
    --server.headless true &
  pid=$!
  echo "$pid $port" >"$PIDFILE"
  idle=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 60
    # A restart's old watcher, from before an update, may have removed this page's record.
    [ -f "$PIDFILE" ] || echo "$pid $port" >"$PIDFILE"
    if [ "$(connections "$port")" -gt 0 ]; then idle=0; else idle=$((idle + 1)); fi
    if [ "$idle" -ge "$IDLE_MINUTES" ]; then
      date "+--- %Y-%m-%d %H:%M:%S no open tabs for $IDLE_MINUTES minutes: stopping" >>"$LOG"
      kill "$pid" 2>/dev/null
      break
    fi
  done
  wait "$pid" 2>/dev/null
  # Remove the record only while it's still this page's: a page started since keeps its own.
  if [ "$(cut -d' ' -f1 "$PIDFILE" 2>/dev/null)" = "$pid" ]; then rm -f "$PIDFILE"; fi
  exit 0
fi

if [ "${1:-}" = --stop ]; then
  if updating; then
    # Its launcher sees that the record is gone, and starts no page. Ending it would end its update.
    echo "Stopped a page that was still getting ready."
  elif [ -f "$PIDFILE" ] && read -r pid port <"$PIDFILE" && is_page "$pid" && kill "$pid" 2>/dev/null; then
    echo "Stopped the page on port $port."
  else
    echo "This copy's page isn't running."
  fi
  rm -f "$PIDFILE"
  exit 0
fi

# Start the page on port $1 in the background and wait until it answers.
start_on() {
  date "+--- %Y-%m-%d %H:%M:%S starting on port $1" >>"$LOG"
  nohup /bin/sh "$ROOT/launch.sh" --serve "$1" "$$" >>"$LOG" 2>&1 </dev/null &
  wait_for "$1"
}

didnt_start() {
  fail "The page didn't start. The last of what it printed:

$(tail -n 12 "$LOG")

All of it is in $LOG"
}

no_answer() {
  fail "The page hasn't answered after five minutes. What it printed is in $LOG"
}

# While another click's launcher brings the copy up to date, wait until its page has a port.
wait_for_update() {
  waited=0
  while updating; do
    sleep 0.5
    waited=$((waited + 1))
    [ "$waited" -lt 600 ] || no_answer
  done
  # That launcher failed, or --stop was run.
  [ "$waited" -eq 0 ] || [ -f "$PIDFILE" ] || didnt_start
}

# Wait until the page on port $1 answers, saying so if it takes a while, or fail.
wait_for() {
  port=$1
  waited=0
  while [ "$(probe "$port" 1)" != up ]; do
    sleep 0.5
    waited=$((waited + 1))
    [ "$waited" -eq 8 ] && notify "Getting the page ready. The first start, or one after an update, can take a minute."
    [ "$waited" -lt 600 ] || no_answer
    # By now --serve has put its own record in place of this launcher's.
    if [ "$waited" -ge 6 ] && { [ ! -f "$PIDFILE" ] || own_record; }; then didnt_start; fi
  done
}

retire_phone   # before our_port: a page the old agent kept is taken down, not opened
wait_for_update
if port=$(our_port); then
  link_app   # a page that's starting runs it in --serve
  open_page "$port"
  exit 0
fi
if port=$(starting_port); then
  wait_for "$port"
  open_page "$port"
  exit 0
fi
rm -f "$PIDFILE"
trap 'if own_record; then rm -f "$PIDFILE"; fi' EXIT   # when this fails before --serve has a record
echo "$$ $FIRST_PORT updating" >"$PIDFILE"
update_copy
if ! own_record; then
  [ -f "$PIDFILE" ] || fail "The page was stopped before it started."
  exec /bin/sh "$ROOT/launch.sh"   # a click at the same moment took the record over: wait for its page
fi
port=$FIRST_PORT
while [ "$port" -le "$LAST_PORT" ]; do
  if [ "$(probe "$port")" = free ] && ! taken_on_ipv6 "$port"; then
    start_on "$port"
    open_page "$port"
    exit 0
  fi
  port=$((port + 1))
done
fail "Ports $FIRST_PORT to $LAST_PORT are all taken by other programs, so the page has nowhere to run. Quit one of them, then open Personal Finance again."
