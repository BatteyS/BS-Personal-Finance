"""The monthly page, laid out wide for a laptop screen: the verdict, where the month went with its
biggest line items, brokerage so far beside a twelve-month trend, and a table of what is
uncategorized; then the Net worth, Budget vs actual, Budget and Assumptions tabs. It only lays
out what queries.py returns; every change goes through actions.py. See docs/spec.md, Dashboard.

    uv run streamlit run dashboard.py
"""

import contextlib
import html
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Collection
from decimal import Decimal
from datetime import date
from pathlib import Path
from types import ModuleType

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# ---------------------------------------------------------------- a page older than its files
# Streamlit reads this file afresh on every click but keeps the app's other modules in memory, and
# reloads one only when its file watcher sees it change while a tab is open. So a page with no tab
# open when its copy moved under it (a pull in Terminal, Flightdeck bringing the checkout up to
# date before a task, or Update pressed on another page) would run this new file against old
# modules, and crash where they differ. What follows notices, and offers a restart instead. It sits
# above the app's own imports, with only the standard library and Streamlit, so it works whatever
# is stale.

ROOT = Path(__file__).resolve().parent
# The app's own modules: every one beside this file, found rather than listed, so a new one counts.
OWN_MODULES = {path.stem for path in ROOT.glob("*.py")} - {"dashboard"}
# What this page's process has seen of them, kept across reruns (which start this file's globals
# afresh): each module's name -> (the module, its file's time and size when first seen).
SEEN: dict[str, tuple[ModuleType, tuple[int, int] | None]] = sys.modules.setdefault(
    "finance_page_seen", ModuleType("finance_page_seen")).__dict__.setdefault("modules", {})


def file_stamp(path: str | None) -> tuple[int, int] | None:
    """A file's modification time and size, or None when there is no such file."""
    try:
        info = os.stat(path)
    except (OSError, TypeError):
        return None
    return info.st_mtime_ns, info.st_size


def stale_modules() -> list[str]:
    """The app's own modules in memory whose files changed since this page first saw them. One it
    sees for the first time, freshly imported or reloaded by Streamlit's watcher, is noted as it is,
    so only a change after that counts. A page started before this check existed notes its old
    modules as they are; the ImportError and AttributeError guards still catch those."""
    stale = []
    for name in sorted(OWN_MODULES):
        module = sys.modules.get(name)
        if module is None:
            continue
        now = file_stamp(getattr(module, "__file__", None))
        seen = SEEN.get(name)
        if seen is None or seen[0] is not module:
            SEEN[name] = (module, now)
        elif now != seen[1]:
            stale.append(name)
    return stale


def stale_code(error: Exception) -> bool:
    """Whether an error is this page reaching for something one of its own modules from before an
    update lacks: a name it imports from one, or an attribute it asks one for."""
    if isinstance(error, AttributeError):
        module = getattr(error, "obj", None)
        return isinstance(module, ModuleType) and module.__name__ in OWN_MODULES
    return isinstance(error, ImportError) and error.name in OWN_MODULES


def how_started() -> str:
    """How this page was started, told by its process, since the Desktop app and Flightdeck can each
    run a page from this copy at once: "launcher" (the page .page.pid names, which the Desktop app or
    launch.sh started, or on Windows launch.pyw), or "other" (Flightdeck's, or one started by hand),
    which nothing here can start again. Either way the process named is uv run, and this page's
    Python is its child, so this process or its parent must be the one named."""
    mine = {os.getpid(), os.getppid()}
    try:
        recorded = int((ROOT / ".page.pid").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        recorded = None
    return "launcher" if recorded in mine else "other"


def restart_page() -> str:
    """Stop this page so it starts again on the new code, and say how it comes back. Under the
    launcher, a fresh launcher starts it after the old one's watcher is stopped; started any other
    way it can't come back by itself, so it isn't stopped, and no other page is touched."""
    how = how_started()
    if how == "other":
        return how
    if how == "launcher" and os.name == "nt":
        # launch.pyw on Windows: its watcher ends when this page does, so a fresh launcher is all it
        # takes, under the Python with no window, once this page has let go of its port.
        (ROOT / ".page.pid").unlink(missing_ok=True)
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        subprocess.Popen([str(pythonw if pythonw.exists() else sys.executable), str(ROOT / "launch.pyw"), "--after", "2"],
                         env={**os.environ, "PF_NO_BROWSER": "1"}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    elif how == "launcher":
        try:
            page = (ROOT / ".page.pid").read_text().split()[0]
            watcher = subprocess.run(["ps", "-o", "ppid=", "-p", page], capture_output=True, text=True).stdout.strip()
            command = subprocess.run(["ps", "-o", "command=", "-p", watcher], capture_output=True, text=True).stdout
            if "launch.sh --serve" in command:
                os.kill(int(watcher), signal.SIGTERM)  # the old watcher would otherwise outlive its page
            os.kill(int(page), signal.SIGTERM)
        except (OSError, ValueError, IndexError):
            pass
        (ROOT / ".page.pid").unlink(missing_ok=True)
        subprocess.Popen(["/bin/sh", "-c", 'sleep 2; PF_NO_BROWSER=1 exec /bin/sh "$1"', "sh", str(ROOT / "launch.sh")],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()  # after this answer is sent
    return how


def restarted(done: str) -> None:
    """Restart the page, saying what was done first, if anything, and what happens next."""
    how = restart_page()
    if how == "other":
        say = st.success if done else st.warning
        say(f"{done} This page can't restart itself: restart it where it was started (in Flightdeck, its "
            "Restart button; in a Terminal window, Ctrl+C, then start it again).".lstrip())
    else:
        st.success(f"{done} The page is restarting; it comes back by itself in a few seconds.".lstrip())


TITLE = "Finance"  # the browser tab's name


def early_markdown(text: str) -> str:
    """queries.plain_markdown, for what is shown before queries can be imported."""
    return re.sub(r"([\\`*_\[\]()#!|~<>$&:])", r"\\\1", str(text))


def show_stale(reason: str) -> None:
    """Instead of a crash: this page is running code from before an update, and a Restart button."""
    st.set_page_config(page_title=TITLE)  # frame, which names the tab, may not have run
    with st.container(key="standin"):  # what the arrival stylesheet (icon.arrival_css) fades in
        st.warning("This page was updated while it was running, and needs a restart to use the new version.")
        if st.button("Restart", type="primary", key="restart_stale"):
            restarted("")
        st.caption(f"(What it ran into: {early_markdown(reason)})")


if stale := stale_modules():
    show_stale(", ".join(f"{name}.py" for name in stale) + " changed since the page started")
    st.stop()
try:
    import actions
    import budget
    import categorize
    import config
    import desk_send
    import feeds
    import fund_prices
    import formats
    import icon
    import load
    import queries
    import receipts
    import statements
    import tokens
    import updates
except (AttributeError, ImportError) as error:
    if not stale_code(error):
        raise
    show_stale(str(error))
    st.stop()
except Exception as error:
    # config reads accounts.toml and categories.toml as it is imported, so its own error can't be
    # imported to be caught. The next refresh imports it again, with the file as it is then.
    if type(error).__module__ != "config":
        raise
    st.set_page_config(page_title=TITLE)
    with st.container(key="standin"):
        st.error(early_markdown(error))
        st.info("The page can't start until that file in your data folder is put right. Correct it, save it, then "
                "refresh this page.")
    st.stop()
stale_modules()  # note the modules just imported, as they are now

# The charts wear the page's own three colors: gold, cream and its brown. Each color here is a
# placeholder that Streamlit swaps, in the browser, for the theme showing (.streamlit/config.toml:
# chartCategoricalColors for #000001-#000010, chartSequentialColors for #000011-#000020), so one
# figure reads in light and dark mode alike. Text never wears them: labels, values and the hover
# stay in the page's ink.
GOLD_MARK = "#000001"  # the highlight: money into brokerage, the net worth line
CREAM_MARK = "#000002"  # every other line, and income
LIFT = "#000003"  # the gold dimmed: money taken back out of brokerage
TAN = "#000004"  # spending, and the zero line
SURFACE = "#000005"  # the background itself: the gaps between slices
GRID = "#000006"  # gridlines, and the band behind estimated months (the border's line)
# The spending ring's ramp: the largest slice the darkest yellow, then lighter by RAMP_STEP of its
# ten steps for each slice down in size, so the fourth-largest is already pale, and from the sixth
# on every slice is the same lightest off-white.
RAMP = [f"#{step:06d}" for step in range(11, 21)]
RAMP_STEP = 2
KIND_LABELS = {"cash": "Cash", "brokerage": "Brokerage", "retirement": "Retirement", "hsa": "HSA",
               "credit": "Credit cards", "loan": "Loans"}
CHART_CONFIG = {"displayModeBar": False}
MODES = ["Personal", "Finance"]
# The Assumptions editor's headings, one per section of budget.toml's inputs, and the inputs that
# max an IRS cap, whose help names that year's limit.
INPUT_HEADINGS = {"income": "Income and savings", "hsa": "HSA", "employer_match": "Employer 401(k) match",
                  "tax": "Tax parameters"}
CAP_INPUTS = {("income", "retirement_401k"): "401k", ("income", "roth_ira"): "roth", ("hsa", "limit"): "hsa"}


def theme_colors(option: str) -> tuple[str, str]:
    """One of the theme's colors from .streamlit/config.toml: the light theme's, then the dark's."""
    return st.get_option(f"theme.light.{option}"), st.get_option(f"theme.dark.{option}")


# seanbattey.com's look, which .streamlit/config.toml sets as the theme. A theme can't style
# everything, so the style rules below use the design system's variables (tokens.css: each color
# light-dark(the light theme's, the dark theme's), so the browser picks the one for the theme showing).
# The site's SB monogram, drawn as its header draws it. An image can't take the page's colors, so
# it picks its gold by the computer's light or dark setting, which the theme follows too.
LOGO = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='10 -12 86 208' width='43' height='104'>"
        "<style>g {stroke: %s} @media (prefers-color-scheme: dark) {g {stroke: %s}}</style>"
        "<g fill='none' stroke-width='20'><path d='M22 28v156h28a34 34 0 0 0 0-68H22' stroke-linejoin='miter'/>"
        "<path d='M76.3 18.4A28 28 0 1 0 50 56a30 30 0 0 1 0 60' stroke-linecap='round' stroke-linejoin='round'/>"
        "</g></svg>") % theme_colors("primaryColor")
# A click on the monogram takes you home to the site, in place of the page (see the head script below).
SITE = "https://seanbattey.com"
# Where a finger does the pointing: fields in 16 px, since an iPhone zooms in on a smaller one, and everything that
# takes a tap as high as the design system's touch size.
TOUCH_CSS = (" @media (pointer: coarse) {"
             " [data-testid='stApp'] :is(input, textarea), [data-testid='stDateInputField'] span {font-size: 1rem;}"
             " .gdg-input {font-size: 1rem !important;}"  # a table's cell being edited, which lies outside the app's own box
             " [data-testid='stApp'] :is([role='tab'], summary, [data-testid='stButtonGroup'] button,"
             " [data-testid^='stBaseButton-']:not([data-testid='stBaseButton-elementToolbar']),"
             " [data-testid='stRadioOption'], [data-testid='stCheckbox'] label, [data-testid='stSelectbox'] [role='group'],"
             " [data-testid='stTextInputRootElement'], [data-testid='stNumberInputContainer'], [data-testid='stDateInputField'])"
             " {min-height: var(--size-touch);}"
             " [data-testid='stApp'] :is([data-testid='stRadioOption'], [data-testid='stCheckbox'] label) {align-items: center;}"
             " [data-testid='stApp'] [data-testid='stExpandSidebarButton'] {min-width: var(--size-touch); min-height: var(--size-touch);}"
             " [data-testid='stLogoLink'] {display: inline-flex; align-items: center;"
             " min-width: var(--size-touch); min-height: var(--size-touch);}}")
# Between your accounts: a line above each row, and the muted words beside a part's name.
MOVES_CSS = (" [class*='st-key-moverow-'] {border-top: 1px solid var(--border); padding: var(--space-3) 0;}"
             " [data-testid='stExpander'] :first-child > [class*='st-key-moverow-'] {border-top: none;}"
             " [class*='st-key-moves-'] {margin-bottom: var(--space-4);}"
             " [class*='st-key-moves-'] > :first-child {margin-bottom: var(--space-2);}"
             " [class*='st-key-moverow-'] [data-testid='stButtonGroup'] > div {gap: var(--space-2);}"
             " [class*='st-key-moves-'] p > strong + span {color: var(--muted); font-size: var(--text-sm); margin-left: var(--space-2);}")
# Streamlit's own movements that a stylesheet can stop: the sidebar, a switch's knob, and values going pale while the
# page works. (Its expanders open by script, and its toasts stand still by themselves.)
CALM_CSS = (" @media (prefers-reduced-motion: reduce) {:is([data-testid='stSidebar'], [data-testid='stCheckbox']),"
            " :is([data-testid='stSidebar'], [data-testid='stCheckbox']) *,"
            " :is([data-testid='stElementContainer'], [role='tablist'], [data-testid='stExpander'])"
            " {transition: none !important;}}")
# Streamlit only moves the closed sidebar off the screen, where Tab still went through its buttons. Hidden, it is
# passed over; its own slide (0.3 seconds) ends first.
CLOSED_CSS = (" [data-testid='stSidebar'][data-collapsed='true'] {visibility: hidden;"
              " transition: transform 0.3s, min-width 0.3s, max-width 0.3s, visibility 0s 0.3s;}")
# What moves, by the design system's motion rules. A change of tab, of Personal or Finance, or of the Budget's Edit
# section slides the new content in from the side the row runs to: the head script finds the rows below and sets
# --pf-from and --pf-dim. Streamlit takes the old content away at once, so only the new can move. Each section has a
# keyframe name of its own, or going from one to the next would not start the slide again.
# The page fades in once, when it is styled and its tabs hold content, not Streamlit's grey bars. Until then the stylesheet in Streamlit's own page
# (icon.arrival_css) holds it out of sight, 2.5 seconds at most; without that stylesheet --pf-arrive is not set and
# the page is simply there.
SLIDING_ROWS = ["[role='tablist']", ".st-key-mode [role='radiogroup']", ".st-key-edit_budget_section [role='radiogroup']"]
SLIDES = {"[data-testid='stTabPanel']": "pf-tab", **{f".st-key-section-{number}": f"pf-section-{number}" for number in range(4)}}
MOTION_CSS = (" @media (prefers-reduced-motion: no-preference) {[data-testid='stMainBlockContainer'] {overflow-x: clip;}"
              + "".join(f" {part} {{animation: {name} var(--motion-long) var(--motion-ease);}}" for part, name in SLIDES.items())
              + " :root:not([data-arrived]) [data-testid='stApp']:has([data-testid='stTabs']):not(:has([data-testid='stSkeleton']))"
              " {animation: var(--pf-arrive, none) var(--motion-long) var(--motion-ease);}}"
              + "".join(f" @keyframes {name} {{from {{opacity: var(--pf-dim, 0); transform: translateX(var(--pf-from, 0px));}}}}"
                        for name in SLIDES.values()))


# The plain tables' figures stand on the right (static_table, which names their columns in its container's key).
FIGURES_CSS = "".join(f" [class*='st-key-table-'][class*='-c{column}-'] :is(td, th):nth-child({column}) {{text-align: right !important;}}"
                      for column in range(2, 15))


@st.cache_resource(show_spinner=False)
def tab_icon() -> bytes:
    """The app's icon (icon.py) for the browser tab, drawn once while the page runs. Safari shows
    the favicon Streamlit's page names as it loads, so that gets the icon too
    (icon.install_favicon; launch.sh has usually done it already). A Streamlit that can't be
    written to keeps its own."""
    with contextlib.suppress(OSError):
        icon.install_favicon()
    return icon.draw(icon.FAVICON_SIZE, square=True)


# In front of a script in st.iframe: nothing in the frame's one pixel to scroll, so no scrollbar shows there.
BARE_FRAME = "<style>html {overflow: hidden;} body {margin: 0;}</style>"


@st.cache_resource(show_spinner=False)
def icon_version() -> str:
    """The icon's hash (icon.version), for the home-screen icon's address below."""
    return icon.version()


def frame() -> None:
    """What every page shows first: its tab, the monogram, the head script and the style rules.
    Called inside the guard at the bottom, so a module from before an update gets the Restart
    button here too."""
    st.set_page_config(page_title=TITLE, page_icon=tab_icon(), layout="wide")
    st.logo(LOGO, size="large", link=SITE)  # the top-left corner, where the site's header has it
    # The home-screen icon and full-screen mode, for "Add to Home Screen" on a phone. Streamlit owns
    # the page's <head>, so a frame adds the tags to it, one empty pixel high (st.iframe takes no less) and
    # no stop for the Tab key. Streamlit's own page names the
    # icon already where icon.install_favicon could write to it (Safari's Favorites find it only there),
    # and then the script leaves that link be. The icon's address carries its
    # hash, as the tab's does: Safari can show this icon in a tab, and keeps each address's picture for
    # good, so an unversioned one kept the tab on the old green ring. It also makes the monogram
    # open the site in this tab, in place of the page: Streamlit's logo link opens a new one. The link
    # keeps Streamlit's rel="noreferrer", so the site's server never learns the page's address.
    # Each run swaps in its own handlers, so one of each stays however often this frame is drawn again.
    # The same script does what the style rules cannot (SLIDING_ROWS and what follows it): the page fades out before
    # it goes to the site, a slide gets its direction, and the arrival is marked as over, so it plays once.
    st.iframe(BARE_FRAME + """<script>
const page = window.parent.document;
const root = page.documentElement;
const calm = () => window.parent.matchMedia("(prefers-reduced-motion: reduce)").matches;
const on = (event, name, act) => {
  page.removeEventListener(event, page[name], true);
  page[name] = act;
  page.addEventListener(event, act, true);
};
on("click", "logoInThisTab", (event) => {
  const link = event.target.closest && event.target.closest('a[href^=%(site)s]');
  if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  link.target = "_self";
  if (calm() || event.defaultPrevented) return;
  event.preventDefault();
  if (page.leaving) return;
  // Fade the app out, then click a copy of the link that is not on the page: it keeps the rel and meets no handler.
  // Going away, or still being here after 3 seconds, shows the app again, so Back never finds it faded.
  const copy = link.cloneNode(false);
  const length = parseFloat(window.parent.getComputedStyle(root).getPropertyValue("--motion-short")) || 0;
  page.leaving = page.querySelector("[data-testid='stApp']").animate({opacity: 0}, {duration: length, easing: "ease-in", fill: "forwards"});
  const stay = () => { if (page.leaving) page.leaving.cancel(); page.leaving = null; };
  window.parent.addEventListener("pagehide", stay, {once: true});
  window.parent.setTimeout(() => { copy.click(); window.parent.setTimeout(stay, 3000); }, length);
});
// A slide plays only when a row's choice moves, from the side it moves to. At any other time new content is just there:
// when a box comes or goes above the tabs, Streamlit builds them anew.
const still = () => { root.style.removeProperty("--pf-from"); root.style.setProperty("--pf-dim", "1"); };
// The arrival is the stylesheets' own work. Once it is over, or where nothing moves, it is marked, so that it never plays
// again; a slide that a tap started meanwhile goes on.
const arrived = () => {
  root.setAttribute("data-arrived", "");
  if (root.style.getPropertyValue("--pf-dim") !== "0") still();
};
const slide = (changes) => {
  const left = changes.map((change) => change.target).filter((choice) => !choice.hasAttribute("data-selected"));
  for (const {target: chosen} of changes) {
    const row = chosen.parentElement;
    if (!chosen.hasAttribute("data-selected") || !row || !row.matches(%(rows)s)) continue;
    const old = left.find((choice) => choice.parentElement === row);
    if (!old) continue;
    const onward = old.compareDocumentPosition(chosen) & Node.DOCUMENT_POSITION_FOLLOWING;
    root.style.setProperty("--pf-from", onward ? "var(--space-8)" : "calc(-1 * var(--space-8))");
    root.style.setProperty("--pf-dim", "0");
  }
};
on("animationend", "movementOver", (event) => {
  if (event.animationName === "pf-arrive") arrived();
  else if (/^pf-(tab|section)/.test(event.animationName)) still();
});
// The monogram's link is an image, which Streamlit calls only "Logo": name where it goes, also when the sidebar
// opens or closes and Streamlit draws it anew.
const nameLogo = () => {
  for (const link of page.querySelectorAll("[data-testid='stLogoLink']:not([aria-label])")) {
    link.setAttribute("aria-label", new URL(link.href).host);
  }
};
if (page.watcher) page.watcher.disconnect();
page.watcher = new window.parent.MutationObserver((changes) => {
  slide(changes.filter((change) => change.type === "attributes"));
  nameLogo();
});
page.watcher.observe(page.body, {subtree: true, childList: true, attributeFilter: ["data-selected"]});
nameLogo();
const app = page.querySelector("[data-testid='stApp']");
if (calm() || (page.querySelector("[data-testid='stTabs']") && !app.getAnimations().some((one) => /^pf-/.test(one.animationName || "")))) arrived();
for (const [tag, attrs] of [
    ["link", {rel: "apple-touch-icon", href: "./app/static/apple-touch-icon.png?v=%(icon)s"}],
    ["meta", {name: "apple-mobile-web-app-capable", content: "yes"}],
    ["meta", {name: "mobile-web-app-capable", content: "yes"}],
    ["meta", {name: "apple-mobile-web-app-title", content: "%(title)s"}],
    ["meta", {media: "(prefers-color-scheme: dark)", name: "theme-color", content: "%(dark)s"}],
    ["meta", {media: "(prefers-color-scheme: light)", name: "theme-color", content: "%(light)s"}],
]) {
  const key = Object.keys(attrs)[0];
  if (page.head.querySelector(`${tag}[${key}="${attrs[key]}"]`)) continue;
  const element = page.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, value);
  page.head.appendChild(element);
}
</script>""" % {"site": json.dumps(SITE), "icon": icon_version(), "title": TITLE, "rows": json.dumps(", ".join(SLIDING_ROWS)),
                "dark": tokens.read()["dark"]["bg"], "light": tokens.read()["light"]["bg"]}, height=1, tab_index=-1)
    # Streamlit leaves a tall empty band above the page; a laptop screen needs that room for the data.
    # Its button rows scroll sideways when full, hiding the last categories; wrap them instead.
    # The statements and the plain tables right-align their figures; a static table writes its
    # own left alignment on every cell, so the rule has to come from outside it.
    # Then what the theme can't say: headings as the site's gold monospace section labels (--accent,
    # the text gold), primary buttons filled with --accent-fill (light's mustard) under --on-accent ink,
    # the tab rule and the text selection in that fill, and the charts' text in the page's ink instead of Streamlit's own blue-grays.
    # The version (version_line) is lifted out of the sidebar's flow into its header row, between the
    # monogram and the collapse button, level with the monogram, in the headings' monospace.
    # Scroll bars wear the design system's colors at the browser's normal width. Streamlit makes every one thin, and
    # clear until the pointer is over it, with rules on * and *:hover, so inheriting from :root is not enough. The width
    # stays on a bare *, so the rows whose bar Streamlit hides (scrollbar-width: none, on a class) keep it hidden.
    # A data table's own bars stay thin: Streamlit fits the table's height without them, and a wider one covers the last row.
    # An open dropdown list lies outside the app's own box, where Streamlit sets no color scheme, so light-dark() gave it
    # light's colors on a dark page: :root follows the computer's setting, as the theme does.
    # Every color, font and size here is a design-system variable (tokens.py puts them on :root).
    st.markdown("<style>" + tokens.css() +
                " :root {color-scheme: light dark;} *, *:hover {scrollbar-color: var(--border-strong) var(--bg);} * {scrollbar-width: auto;}"
                " .dvn-scroller {scrollbar-width: thin;}"
                " [data-testid='stMainBlockContainer'] {padding-top: var(--space-10); padding-bottom: var(--space-8);}"
                " [data-testid='stSidebarUserContent'] [data-testid='stElementContainer']:has(.pf-version)"
                " {position: absolute; top: 0; left: 2.75rem; right: 3.5rem; width: auto !important; height: 3.75rem;}"
                " .pf-version {color: var(--muted); font: var(--text-xs)/3.75rem var(--font-mono);"
                " white-space: nowrap; overflow: hidden; text-overflow: ellipsis;}"
                " [data-testid='stButtonGroup'] > div {flex-wrap: wrap;}"
                " .st-key-new_files {scroll-margin-top: calc(var(--space-14) + var(--space-2));}"
                " [class*='st-key-statement-'] td:not(:first-child), [class*='st-key-statement-'] th:not(:first-child)"
                " {text-align: right !important;}" + FIGURES_CSS +
                " [data-testid='stHeading'] :is(h2, h3) {color: var(--accent); font-family: var(--font-mono);"
                " font-size: var(--text-sm); font-weight: var(--weight-semibold); letter-spacing: var(--tracking-eyebrow);"
                " text-transform: uppercase;}"
                " :is([data-testid='stBaseButton-primary'], [data-testid='stBaseButton-primaryFormSubmit'])"
                " {background-color: var(--accent-fill); border-color: var(--accent-fill); color: var(--on-accent);}"
                " :is([data-testid='stBaseButton-primary'], [data-testid='stBaseButton-primaryFormSubmit']):is(:hover, :focus-visible, :active, [aria-expanded='true']):not(:disabled)"
                " {background-color: var(--accent-fill-hover); border-color: var(--accent-fill-hover); color: var(--on-accent);}"
                " [role='tablist'] [role='tab'][data-selected] .react-aria-SelectionIndicator {background-color: var(--accent-fill);}"
                " [data-testid='stApp'] [data-testid='stButtonGroup'] button[data-selected] {background-color: var(--accent-soft);}"
                " [data-testid='stApp'] [data-testid] code {color: inherit; background: none;}"
                " [data-testid='stLogoLink']:focus-visible {outline: 2px solid var(--accent); outline-offset: 3px;}"
                " ::selection {background: var(--accent-fill); color: var(--on-accent);}"
                " [data-testid='stPlotlyChart'] :is(.slicetext, .annotation-text-g, .legend) text {fill: var(--text) !important;}"
                " [data-testid='stPlotlyChart'] :is(.xaxislayer-above, .yaxislayer-above) text {fill: var(--muted) !important;}"
                + MOVES_CSS + TOUCH_CSS + CLOSED_CSS + CALM_CSS + MOTION_CSS +
                "</style>", unsafe_allow_html=True)


def import_panel() -> None:
    """Sidebar: upload exports, import them once on click, show the last import, re-run the rules."""
    with st.sidebar:
        if config.ACCOUNTS_SOURCE == config.ACCOUNTS_EXAMPLE:
            st.info("No accounts set up yet. Import an export from your bank below: the first time, the page "
                    "asks which account it's for and learns the file's layout. (Or describe your accounts by "
                    f"hand: copy accounts.example.toml to {queries.plain_markdown(config.ACCOUNTS_PATH)}.)")
        st.header("Import")
        inbox_panel()
        round_number = st.session_state.get("upload_round", 0)
        uploads = st.file_uploader("Bank exports (CSV, OFX or QFX) and Amazon order histories (ZIP)", type=["csv", "ofx", "qfx", "zip"],
                                   accept_multiple_files=True, key=f"uploads_{round_number}")
        if st.button("Import", type="primary", disabled=not uploads):
            paths = [actions.save_upload(upload.name, upload.getvalue()) for upload in uploads]
            results = actions.import_files(paths)
            earlier = st.session_state.get("import_results", [])
            actions.open_forms_for_skipped_again(results, earlier)
            st.session_state["import_results"] = actions.with_waiting_forms(results, earlier)
            if any(result.get("unknown") for result in results):
                st.session_state["show_form"] = True
            st.session_state.pop("desk_note", None)  # an earlier send's line, no longer news
            st.session_state["upload_round"] = round_number + 1  # a fresh key empties the uploader
            st.rerun()
        for result in st.session_state.get("import_results", []):
            file = queries.plain_markdown(result["file"])
            if result.get("inbox_error"):
                st.warning(queries.plain_markdown(result["inbox_error"]))
            if result.get("unknown") == "fidelity" and not result.get("skipped"):
                one = len(result["labels"]) == 1
                st.warning(f"{file}: {'a Fidelity account' if one else 'Fidelity accounts'} not among "
                           f"yours yet. Say what {'it is' if one else 'each is'} in the form at the top of the page.")
            elif result.get("unknown") in load.BUILT_IN_ACCOUNTS:
                st.warning(f"{file}: {load.BANK_NAMES[result['unknown']]}'s account isn't among yours yet. "
                           "Add it in the form at the top of the page.")
            elif result.get("unknown") == "account":
                st.warning(f"{file}: more than one account could have this file. Say which one in the form at "
                           "the top of the page.")
            elif result.get("unknown") and not result.get("skipped"):
                st.warning(f"{file}: a layout this tracker doesn't know yet. Teach it in the form at the top "
                           "of the page.")
            elif "error" in result:
                held = " It waits in the inbox's held folder." if result.get("held") else ""
                st.error(f"{file}: {queries.plain_markdown(result['error'])}{held}")
            elif "feed" in result:
                pass  # one line for them all, below
            elif result.get("receipt"):
                st.caption(f"{file}: receipts, {result['rows_read']} item{'s' * (result['rows_read'] != 1)} read.")
            elif result.get("institution") == load.POSITIONS:
                if not result["accounts"] and result.get("unread"):
                    pass  # nothing of it is in, and the box below says why
                elif result.get("skipped"):  # part of it is in: the box below says what is left to do
                    day = date.fromisoformat(result["as_of"])
                    st.caption(f"{file}: Fidelity positions, {result['accounts']} account{'s' * (result['accounts'] != 1)} "
                               f"as of {day:%b} {day.day}.")
                else:
                    import_line(result)
                form_open = result.get("unknown") == "fidelity"
                if result.get("desk") and not outdated(result["desk_state"]):
                    if form_open and result["desk"] == desk_send.ADD_THEM_WORDS:  # Add them is clicked already
                        desk_line(result["desk_state"], "Not sent: save the form at the top of the page first.")
                    else:
                        desk_line(result["desk_state"], result["desk"])
                if result.get("skipped"):
                    names = queries.plain_markdown(", ".join(result["skipped"]))
                    skipped = f"{file}: not among your accounts yet, so skipped: {names}."
                    if form_open:
                        st.warning(f"{skipped} Say what {'it is' if len(result['skipped']) == 1 else 'each is'} in the "
                                   "form at the top of the page.")
                    elif "path" in result:
                        st.warning(f"{skipped} Click Add them: a form opens at the top of the page.")
                        if st.button("Add them", key=f"add_{result['file']}",
                                     help="Opens a form at the top of the page. Say what each account is, and the file "
                                          "is imported again with them."):
                            result.update(unknown="fidelity", labels=result["skipped"])
                            st.session_state["show_form"] = True
                            st.rerun()
                    else:
                        st.warning(skipped)
            elif result.get("institution") == "ofx" and result.get("accounts"):
                day = date.fromisoformat(result["as_of"])
                count = result["accounts"]
                st.caption(f"{file}: holdings for {count} account{'s' * (count != 1)} as of {day:%b} {day.day}.")
            elif "rows_read" in result and (
                    result["rows_read"] or not (result.get("unread") or result.get("left_out"))):
                import_line(result)
            if result.get("unread"):
                st.warning(f"{file}: {queries.plain_markdown(load.unread_words(result['unread']))}")
            if result.get("left_out"):
                st.warning(f"{queries.upload_name(result['file'])}: "
                           f"{queries.plain_markdown(load.left_out_words(result['left_out']))}")
        from_feeds = [result for result in st.session_state.get("import_results", []) if "feed" in result]
        if from_feeds:
            st.caption(queries.feed_words(from_feeds))
        desk_panel()
        split_warnings()
        move_warnings()
        receipt_status()
        last = queries.last_import()
        if not last.empty:
            st.caption(f"Last import: {queries.import_summary(last)}")
        if st.button("Re-run rules"):
            try:
                counts = actions.rerun_rules()
                keep_waiting_results()  # the rules work now: old errors are stale
                st.toast(f"Recategorized {sum(counts.values())} rows")
            except (categorize.RulesError, config.CategoriesError) as error:
                st.error(queries.plain_markdown(error))
        categories_panel()
        update_panel()


def keep_waiting_results() -> None:
    """Clear the last import's results, but for the files that wait for an answer: an open form, or
    accounts Add them offers."""
    st.session_state["import_results"] = [result for result in st.session_state.get("import_results", [])
                                          if result.get("unknown") or result.get("skipped")]


def import_line(result: dict) -> None:
    """The box for a file that imported whole: green, or a plain notice when there was nothing in it."""
    words = queries.import_words(result, date.today(), queries.newest_positions_day())
    if result.get("fed"):  # one comes every day
        st.caption(words)
    else:
        (st.success if result["rows_read"] else st.info)(words)


def desk_line(state: str, text: str) -> None:
    """What became of a positions file on its way to analyst-desk. A reason may quote analyst-desk, so only the
    page's own bold words are read as markup."""
    words = "**".join(queries.plain_markdown(part) for part in text.split("**"))
    (st.caption if state == "sent" else st.warning)(words)


def outdated(state: str) -> bool:
    """A "not sent yet" line once nothing waits any more: it went since, from here or another tab."""
    return state == "waiting" and not desk_send.waiting()


def send_waiting() -> None:
    """Send what analyst-desk hasn't accepted yet, and bring the lines on the page up to date."""
    outcomes = desk_send.send_pending()
    st.session_state["desk_checked"] = True
    for result in st.session_state.get("import_results", []):
        outcome = outcomes.get(result.get("desk_day"))
        if outcome and result.get("desk_state") != "sent":
            result |= {"desk": outcome.text, "desk_state": outcome.state}
    st.session_state["desk_note"] = [outcome for outcome in outcomes.values()]


def desk_panel() -> None:
    """Under the import results: a message still waiting for analyst-desk is sent once when a session starts and
    again on Send now. Nothing shows unless sending is set up (desk_send)."""
    if not desk_send.enabled():
        return
    if not st.session_state.get("desk_checked"):
        send_waiting()
    shown = [result.get("desk") for result in st.session_state.get("import_results", [])]
    for outcome in st.session_state.get("desk_note", []):
        if outcome.text not in shown and not outdated(outcome.state):
            desk_line(outcome.state, outcome.text)
            shown.append(outcome.text)
    if desk_send.waiting() and st.button("Send now", help="Send the positions that analyst-desk hasn't accepted yet."):
        send_waiting()
        st.rerun()


def split_warnings() -> None:
    """Each itemized row in splits.csv that isn't counted, and why: its row is gone, it no longer
    adds up, or a line names a category that is gone. Until fixed, the row counts as the rules sort it."""
    for problem in queries.split_problems():
        row = f"{problem['date']} {queries.plain_markdown(problem['description'])}" if problem["description"] else queries.plain_markdown(problem["id"] or "splits.csv")
        st.warning(f"Itemized {row} isn't counted: {queries.plain_markdown(problem['reason'])}. Itemize it again, or fix splits.csv "
                   "and click Re-run rules.")


def move_warnings(whole_file: bool = False) -> None:
    """Each line of moves.csv that isn't used, and why; a file that can't be read is one line, and until it is put
    right no choice under Between your accounts counts. With whole_file only that line, for the section itself."""
    for problem in queries.move_problems():
        if whole_file and problem["id"]:
            continue
        start = (f"The choice for {queries.plain_markdown(problem['id'])} under Between your accounts isn't" if problem["id"]
                 else "What you chose under Between your accounts isn't")
        st.warning(f"{start} counted: {queries.plain_markdown(problem['reason'])}. Fix moves.csv and click Re-run rules.")


def receipt_status() -> None:
    """Under the import results, whenever receipts exist: per source how many charges matched, were
    paid another way or didn't match, the unmatched orders by date and total only (those shipped,
    or ordered when no ship date is known, before the first imported transaction, as one count), and what is wrong
    with typed receipts, receipts.csv's source files and item_rules.csv. Never a product name."""
    found = queries.receipt_problems()
    for entry in queries.receipt_counts():
        name = "Amazon" if entry["source"] == "amazon" else queries.plain_markdown(entry["source"])
        parts = [f"{entry['matched']} charge{'s' * (entry['matched'] != 1)} matched"]
        if entry["paid_other_way"]:
            parts.append(f"{entry['paid_other_way']} paid another way")
        if entry["unmatched"]:
            parts.append(f"{entry['unmatched']} didn't match")
        st.caption(f"{name}: {', '.join(parts)}")
    if found["typed"]:
        st.caption(f"Typed receipts: {found['typed']} in use")
    first = queries.first_transaction_day()
    old = [order for order in found["unmatched"] if first and (order.get("ship_date") or order["order_date"] or first) < first]
    if old:
        day = date.fromisoformat(first)
        st.caption(f"No charge found for {len(old)} order{'s' * (len(old) != 1)} from before your first imported "
                   f"transaction ({day:%b} {day.day}, {day.year}).")
    for order in found["unmatched"]:
        if order in old:
            continue
        try:
            day = date.fromisoformat(order["order_date"])
            ordered = f"{day:%b} {day.day}, {day.year}"
        except (TypeError, ValueError):
            ordered = queries.plain_markdown(order["order_date"] or "no date")
        st.caption(f"No charge found for the order of {ordered}, {queries.money_cents(order['total'])}.")
    for problem in found["problems"]:
        if problem["kind"] in ("typed", "category"):
            row = f"{problem['date']} {queries.plain_markdown(problem['description'])}" if problem["description"] else queries.plain_markdown(problem["ref"] or "receipts.csv")
            st.warning(f"The typed receipt for {row} isn't counted: {queries.plain_markdown(problem['reason'])}. Itemize it again, or fix "
                       "receipts.csv and click Re-run rules.")
        else:
            st.warning(queries.plain_markdown(problem["reason"]))


def check_inbox(settled: list[str] | None = None, clicked: bool = False) -> None:
    """Import what is waiting in the inbox. Another tab importing leaves the check for the next
    rerun; a check that ran is done for this session."""
    try:
        outcome = actions.import_inbox(settled=settled or ())
    except OSError as error:  # the inbox can't be made or locked: say so once, never stop the page
        st.session_state["inbox_checked"] = True
        st.session_state["inbox_error"] = (f"The inbox at {queries.plain_markdown(config.INBOX_DIR)} can't be used "
                                           f"({queries.plain_markdown(error.strerror or error)}). Check the folder's permissions.")
        return
    st.session_state.pop("inbox_error", None)
    if outcome["busy"]:
        st.session_state["inbox_busy"] = True
        return
    st.session_state["inbox_checked"] = True
    st.session_state.pop("inbox_busy", None)
    if outcome["results"]:  # beside an earlier import's results, so a form still waiting stays
        again = {result["file"] for result in outcome["results"]}  # a file that couldn't leave the inbox comes back
        earlier = [result for result in st.session_state.get("import_results", []) if result["file"] not in again]
        st.session_state["import_results"] = [*earlier, *outcome["results"]]
        st.session_state.pop("desk_note", None)
        if clicked and any(result.get("unknown") for result in outcome["results"]):
            st.session_state["show_form"] = True


def inbox_panel() -> None:
    """The inbox, checked once when a session starts and again on Check inbox, with what is
    waiting and what was held back."""
    if not st.session_state.get("inbox_checked"):
        check_inbox()
    if st.session_state.get("inbox_error"):
        st.error(st.session_state["inbox_error"])
    if st.session_state.get("inbox_busy"):
        st.caption("Another tab is importing from the inbox; this one checks again on its next click.")
    waiting, held = len(actions.inbox_files()), len(actions.held_files())
    words = [f"{waiting} file{'s' * (waiting != 1)} waiting"] if waiting else []
    words += [f"{held} held back"] if held else []
    st.caption(f"Inbox: {', '.join(words) or 'empty'}. Save exports to `` {config.INBOX_DIR} `` and they import here.")
    for state, text in feeds.status_lines():
        (st.warning if state == "problem" else st.caption)(queries.plain_markdown(text))
    check, retry = st.columns(2)
    if check.button("Check inbox", help="Import what is waiting in the inbox now."):
        check_inbox(clicked=True)
        st.rerun()
    if held and retry.button("Try held files again", help="Held files go back in the inbox and import; one that "
                                                          "needs teaching then asks at the top of the page."):
        names = actions.retry_held()
        st.session_state["import_results"] = [result for result in st.session_state.get("import_results", [])
                                              if not result.get("held")]  # each held file gets a new result
        check_inbox(names, clicked=True)
        st.rerun()


def keep_choice(key: str, options: list[str]) -> None:
    """Forget a picker's choice that is no longer among its options, before the picker is drawn, so
    a category renamed or removed never lingers in it."""
    if key in st.session_state and st.session_state[key] not in options:
        del st.session_state[key]


def rule_categories() -> list[str]:
    """What a rule can sort rows into: every category but uncategorized, your own included."""
    return [name for name in config.all_categories() if name != "uncategorized"]


def categories_panel() -> None:
    """Sidebar: add a spending or income category of your own, which every picker on the page offers
    at once (the sidebar is drawn before the tabs), and rename or remove one of yours that nothing
    uses yet."""
    with st.expander("Categories"):
        done = st.session_state.pop("category_done", None)
        if done:
            st.success(queries.plain_markdown(done))
        built_in = [name for name in config.BUILT_IN_SPENDING if name != "uncategorized"]
        st.caption(f"Built in: {', '.join(built_in)} (spending) and income.")
        with st.form("add_category", clear_on_submit=True, border=False):
            name = st.text_input("New category", placeholder="pets")
            kind = st.radio("Counts as", config.CATEGORY_KINDS, horizontal=True, format_func=str.capitalize,
                            help="Spending shows in the ring, Budget vs actual and the month's spending against "
                                 "income; income counts toward the month's income.")
            if st.form_submit_button("Add category"):
                try:
                    added = queries.plain_markdown(actions.add_category(name, kind))
                    st.success(f"Added {added}. Rules can use it now, and so can a budget line's category."
                               if kind == "spending" else f"Added {added}. Rules can use it now; it counts as income.")
                except config.CategoriesError as error:
                    st.error(queries.plain_markdown(error))
        parents = [name for name in (*config.SPENDING_CATEGORIES, *config.INCOME_CATEGORIES) if name != "uncategorized"]
        with st.form("add_subcategory", clear_on_submit=True, border=False):
            under = st.selectbox("Subcategory of", parents)
            child = st.text_input("New subcategory", placeholder="electric",
                                  help="It counts toward its category everywhere; the ring and Budget vs actual "
                                       "also show it on its own.")
            if st.form_submit_button("Add subcategory"):
                try:
                    st.success(f"Added {queries.plain_markdown(actions.add_subcategory(under, child))}. Rules, budget lines and "
                               "itemized rows can use it now.")
                except config.CategoriesError as error:
                    st.error(queries.plain_markdown(error))
        kinds = {name: kind for kind in config.CATEGORY_KINDS for name in config.YOUR_CATEGORIES[kind]}
        kinds.update({name: "subcategory" for name in config.all_categories() if config.SUB in name})
        if not kinds:
            return
        keep_choice("category_pick", list(kinds))
        pick = st.selectbox("Yours", list(kinds), key="category_pick", format_func=lambda name: f"{name} ({kinds[name]})")
        uses = actions.category_uses(pick)
        if uses:
            st.caption(f"Used by {queries.plain_markdown(uses)}, so it stays as it is. To rename or remove it, move those to another "
                       "category first.")
            return
        with st.form("change_category", clear_on_submit=True, border=False):
            new_name = st.text_input("Rename to", placeholder=pick)
            rename, remove = st.columns(2)
            renamed, removed = rename.form_submit_button("Rename"), remove.form_submit_button("Remove")
        if renamed or removed:
            try:
                if renamed:
                    st.session_state["category_done"] = f"Renamed {pick} to {actions.rename_category(pick, new_name)}."
                else:
                    actions.remove_category(pick)
                    st.session_state["category_done"] = f"Removed {pick}."
                st.rerun()  # the picker above was drawn with the old names
            except config.CategoriesError as error:
                st.error(queries.plain_markdown(error))


@st.cache_data(ttl=3600, show_spinner=False)
def newer_version() -> dict | None:
    """Whether a newer version is out, asked of GitHub at most once an hour."""
    return updates.check()


@st.cache_data(ttl=60, show_spinner=False)
def this_version() -> dict:
    """Which version this copy is (updates.describe), read from git at most once a minute rather
    than on every click."""
    return updates.describe()


def version_line() -> None:
    """This copy's version (updates.describe) to the right of the sidebar's monogram, so whoever
    opens the sidebar can tell at a glance which copy it is: "v1.40", or in the private repository
    "#42 · d037abf". Streamlit has no place for text there, so it is the sidebar's first element,
    lifted beside the monogram by the page's style (.pf-version). Hovering names the app, the
    commit and the day it was made."""
    shown = this_version()
    if not shown["version"]:
        return
    about = "Personal Finance"
    if shown["commit"]:
        day = date.fromisoformat(shown["date"])
        about += f", commit {shown['commit']} of {day:%b} {day.day}, {day.year}" + (
            ", with files edited since" if shown["edited"] else "")
    st.sidebar.markdown(f'<div class="pf-version" title="{html.escape(about)}">{html.escape(shown["version"])}</div>',
                        unsafe_allow_html=True)


def update_panel() -> None:
    """The sidebar's foot: an Update button when a newer version is out. An update restarts the
    page, so it runs the new code."""
    found = newer_version()
    if found and found["behind"]:
        current = this_version()["version"]
        st.info(f"{queries.plain_markdown(found['latest'] or 'A newer version')} is out; "
                f"this copy is {queries.plain_markdown(current or 'older')}.")
        if st.button("Update"):
            changed, message = updates.update()
            newer_version.clear()
            this_version.clear()
            if changed:
                restarted(queries.plain_markdown(message.split(". Restart")[0] + "."))
            else:
                st.warning(queries.plain_markdown(message))


def limit_question(kind: str, name: str, key: str) -> str | None:
    """For a new retirement account, which yearly limit its deposits count toward, first guessed
    from its name; None for one without a limit and for any other kind."""
    if kind != "retirement":
        return None
    caps, guess = list(actions.RETIREMENT_CAPS), actions.fidelity_guess(name)["cap"]
    return st.radio("Which kind?", caps, horizontal=True, index=caps.index(guess if guess in caps else None),
                    format_func=actions.RETIREMENT_CAPS.get, key=key)


def account_labels(accounts: dict[str, dict]) -> dict[str, str]:
    """Each account's name for a picker, which tells its choices apart by what it shows. An account
    whose name one before it has gets its institution too, or its key where that is taken as well.
    Only those before it count: a label an open page holds must not change when an account is added."""
    labels = {}
    for key, spec in accounts.items():
        others = [accounts[each] for each in labels if accounts[each]["name"] == spec["name"]]
        known_by = key if spec["institution"] in [other["institution"] for other in others] else spec["institution"]
        label = f"{spec['name']} ({known_by})" if others else spec["name"]
        labels[key] = f"{spec['name']} ({key})" if label in labels.values() else label
    return labels


def account_picker(prefix: str, institution: str, fits: list[str] | None = None) -> dict | None:
    """Pick one of your accounts for a file, or describe a new one. With `fits`, only those are
    listed and none is chosen to start with; Amex or Bank of America checking can be among them
    without being yours yet, and is then added as its own form does. Returns {"key": ...} for an
    existing account, the new account's fields (built_in_fields' for one of those two), or None while
    nothing is chosen or a new one is missing its name."""
    yours = actions.your_accounts()  # never the example accounts: they aren't the user's
    built_in = {key: bank for bank, key in load.BUILT_IN_ACCOUNTS.items() if key not in yours}
    keys = list(yours) if fits is None else [key for key in fits if key in yours or key in built_in]
    names = {"new": "A new account…", **account_labels(yours),
             **{key: f"{load.BANK_NAMES[bank]}, not among your accounts yet" for key, bank in built_in.items()}}
    choice = st.selectbox("Which account is this file for?", [*keys, "new"], key=f"{prefix}_account",
                          index=len(keys) if fits is None else None, placeholder="Choose an account",
                          format_func=names.get)
    if choice is None:
        return None
    if choice in built_in:
        return built_in_fields(built_in[choice], f"{prefix}_{choice}")
    if choice != "new":
        return {"key": choice}
    name, kind = st.columns(2)
    account_name = name.text_input("New account's name", key=f"{prefix}_name", placeholder="Chase Freedom")
    kind_key = kind.radio("It's", list(actions.KINDS), format_func=actions.KINDS.get, key=f"{prefix}_kind")
    cap = limit_question(kind_key, account_name, f"{prefix}_cap")
    bank = st.text_input("Institution, as one short word", value=institution, key=f"{prefix}_institution")
    paid_from, hint = payer_picker(prefix, yours) if kind_key == "credit" else (None, "")
    if not account_name.strip() or not bank.strip():
        return None
    return {"name": account_name, "kind": kind_key, "institution": bank, "paid_from": paid_from, "hint": hint, "cap": cap}


def payer_picker(prefix: str, yours: dict[str, dict], placeholder: str = "CHASE CREDIT CRD") -> tuple[str | None, str]:
    """For a new card: which of your checking or savings accounts pays it (None for none of them),
    and how the payment reads there, which may be left empty."""
    payers = [key for key, spec in yours.items() if spec["kind"] == "cash"]
    labels = account_labels(yours)
    paid_from = st.selectbox("Which account pays this card?", [None, *payers], key=f"{prefix}_payer",
                             format_func=lambda key: "None of these" if key is None else labels[key],
                             help="If it's one you haven't added yet, choose None of these: the card's payments "
                                  "show as uncategorized until that account is taught too.")
    hint = ""
    if paid_from:
        hint = st.text_input("How the payment reads on that account (optional, helps match it)",
                             key=f"{prefix}_hint", placeholder=placeholder)
    return paid_from, hint


def chosen_account(account: dict, account_ends: str = "") -> str:
    """The key of the picked account, adding the new one to accounts.toml first. A formats.toml that
    can't be read, or that has the OFX file's `account_ends` for another account, stops it before that,
    or every click would add the account again."""
    if "key" in account:
        return account["key"]
    for match in formats.read_formats()["ofx"]:
        if match["account_ends"] == account_ends:
            raise formats.FormatsError(f"{config.ACCOUNTS[match['account']]['name']} has account_ends {account_ends} already: "
                                       "choose it, or give both more of their last digits in formats.toml")
    return actions.add_account(account["name"], account["kind"], account["institution"],
                               account["paid_from"], account["hint"], account["cap"])


def finish_teaching(result: dict, outcome: list[dict], replaced: list[dict] = ()) -> None:
    """Swap a taught file's old result, and those of any files imported again with it, for the
    imports' results, and redraw."""
    gone = [result, *replaced]
    if not any("error" in done for done in outcome):  # imported now, so the inbox's held copies can go
        for old in gone:
            if old.get("held"):
                actions.release_held(old["inbox"])
    st.session_state["import_results"] = [
        *(other for other in st.session_state.get("import_results", []) if not any(other is old for old in gone)),
        *outcome]
    st.session_state.pop("desk_note", None)
    st.rerun()


def leave_out(result: dict) -> None:
    """Close a waiting file's form, and redraw. The saved copy, and one the inbox holds, stay as they are."""
    st.session_state["import_results"] = [other for other in st.session_state["import_results"] if other is not result]
    st.rerun()


def teach_ofx(result: dict) -> None:
    """Match an OFX file's account, by its last four digits, to one of yours."""
    st.markdown(f"An OFX file for an account ending **{queries.plain_markdown(result['account_ends'] or '(no number)')}**. "
                "Which of your accounts is it? Only those four digits are kept.")
    if len(result["account_ends"]) < 4:  # the match needs four, so saving could only fail
        st.error("This file doesn't give four digits of its account number, so it can't be taught. Import the bank's "
                 "CSV instead.")
        return
    words = actions.plain_name(result["file"])
    account = account_picker(f"ofx_{result['file']}", (words[0] if words else "").lower())
    if st.button("Save and import", type="primary", disabled=account is None, key=f"ofx_{result['file']}_save"):
        try:
            finish_teaching(result, actions.teach_ofx(Path(result["path"]), result["account_ends"],
                                                      chosen_account(account, result["account_ends"])))
        except (config.AccountsError, formats.FormatsError, load.LoadError) as error:
            st.error(queries.plain_markdown(error))


def show_first_rows(header: list[str], rows: list[list[str]]) -> None:
    """A file's first rows, as the file has them."""
    width = len(header)
    names: list[str] = []
    for cell in header:  # a table can't show two columns of the same name, so spaces tell them apart
        name = cell or " "
        while name in names:
            name += " "
        names.append(name)
    st.dataframe(pd.DataFrame([(row + [""] * width)[:width] for row in rows], columns=names),
                 hide_index=True, width="stretch")


def ask_account(result: dict) -> None:
    """Ask which account a file in a layout already taught is for, when several of yours fit it."""
    path, prefix = Path(result["path"]), f"which_{result['file']}"
    try:
        taught = actions.taught_fields(path)
    except formats.FormatsError as error:
        st.error(queries.plain_markdown(error))
        return
    if taught is None:  # its layout was taken out of formats.toml since
        st.error("This file's layout isn't saved any more. Import the file again to teach it.")
        return
    header, fields = taught["header"], taught["fields"]
    show_first_rows(header, taught["rows"])
    words = actions.plain_name(result["file"])
    account = account_picker(prefix, (words[0] if words else "").lower(), result["accounts"])
    ready = account is not None
    # A new account, or one of yours without a layout for these columns, gets a layout of its own: its files may
    # write amounts and dates another way than those of the account this layout is from.
    chosen = st.session_state.get(f"{prefix}_account")
    own = chosen == "new" or (chosen in actions.your_accounts() and chosen not in taught["accounts"]
                              and chosen not in load.BUILT_IN_ACCOUNTS.values())
    if own:
        if fields["mode"] == "amount":
            fields["spending_is"] = spending_question(st, prefix, taught["spending_is"])
        fields["day_first"] = day_first_question(path, header, fields["date"], prefix)
        ready = show_preview(path, fields, header) and ready
    if st.button("Save and import", type="primary", disabled=not ready, key=f"{prefix}_save"):
        if "built_in" in account:
            save_built_in(result, account)
            return
        try:
            key = chosen_account(account)
            finish_teaching(result, actions.teach_csv(path, {**fields, "name": config.ACCOUNTS[key]["name"]}, header, key)
                            if own else actions.import_files([path], key))
        except (config.AccountsError, formats.FormatsError, load.LoadError) as error:
            st.error(queries.plain_markdown(error))


def spending_question(place, prefix: str, guess: str) -> str:
    """Which way spending shows in the amount column, asked in `place` (a column, or the page)."""
    signs = ["negative", "positive"]
    return place.radio("Spending shows as", signs, key=f"{prefix}_spending", index=signs.index(guess),
                       format_func={"negative": "negative, like -12.50", "positive": "positive, like 12.50"}.get)


def day_first_question(path: Path, header: list[str], date_name: str, prefix: str) -> bool | None:
    """Whether the day comes first in a file's dates, asked only when the file itself can't tell;
    None when it can."""
    question = actions.day_question(path, header, date_name)
    if question is None:
        return None

    def describe(day_first: bool) -> str:
        words, day = ("day first", question["day_first"]) if day_first else ("month first", question["month_first"])
        return f"{words}: {date.fromisoformat(day):%B} {date.fromisoformat(day).day}" if day else words

    st.markdown("This file doesn't show whether the month or the day comes first in its dates. "
                f"What is {queries.plain_markdown(question['example'])}?")
    return st.radio("Its dates have the", [False, True], key=f"{prefix}_day_first", format_func=describe,
                    help="Check one purchase you remember. Later files with this layout are read the same way.")


def show_preview(path: Path, fields: dict, header: list[str]) -> bool:
    """The first rows as a layout would store them, or what is wrong with it; whether it can be saved."""
    try:
        preview = actions.preview_layout(path, fields, header)
    except load.LoadError as error:
        st.error(f"This can't be read: {queries.plain_markdown(error)}")
        return False
    st.caption("The first transactions as they'll be stored (money out negative):")
    st.dataframe(pd.DataFrame(preview, columns=["date", "description", "amount"]), hide_index=True,
                 width="stretch", column_config={"amount": st.column_config.NumberColumn("amount", format="dollar")})
    return True


def teach_csv(result: dict) -> None:
    """Show a CSV no layout matches, let the columns be named, preview the result, and save it."""
    path, prefix = Path(result["path"]), f"csv_{result['file']}"
    info = actions.read_unknown(path)
    if not info.get("header"):
        st.error("No header row with dates under it was found, so this file can't be taught. Is it a CSV export?")
        return
    header, rows, guess = info["header"], info["rows"], info["suggest"]
    show_first_rows(header, rows)
    columns = [name for name in (formats.header_key(cell) for cell in header) if name]
    words = actions.plain_name(result["file"])
    kinds = ["account", "receipt"]
    what = st.radio("This file is", kinds, horizontal=True, key=f"{prefix}_what",
                    format_func={"account": "an account's activity", "receipt": "a receipt (an order history)"}.get)
    if what == "receipt":
        teach_receipt_form(result, header, columns, prefix, " ".join(words[:3]))
        return
    left, right = st.columns(2)
    fields = {"name": left.text_input("What to call this layout", value=" ".join(words[:3]) or "New bank",
                                      key=f"{prefix}_layout")}
    fields["date"] = right.selectbox("Date column", columns, key=f"{prefix}_date",
                                     index=columns.index(guess["date"]) if guess["date"] in columns else 0)
    modes = ["amount", "debit and credit"]
    fields["mode"] = st.radio("Amounts are", modes, horizontal=True, key=f"{prefix}_mode", index=modes.index(guess["mode"]),
                              format_func={"amount": "in one column", "debit and credit": "in separate debit and credit columns"}.get)
    left, right = st.columns(2)
    if fields["mode"] == "amount":
        fields["amount"] = left.selectbox("Amount column", columns, key=f"{prefix}_amount",
                                          index=columns.index(guess["amount"]) if guess["amount"] in columns else 0)
        fields["spending_is"] = spending_question(right, prefix, guess["spending_is"])
    else:
        fields["debit"] = left.selectbox("Debit (money out) column", columns, key=f"{prefix}_debit",
                                         index=columns.index(guess["debit"]) if guess["debit"] in columns else 0)
        fields["credit"] = right.selectbox("Credit (money in) column", columns, key=f"{prefix}_credit",
                                           index=columns.index(guess["credit"]) if guess["credit"] in columns else 0)
    fields["description"] = st.multiselect("Description column(s)", columns, key=f"{prefix}_description",
                                           default=[name for name in guess["description"] if name in columns])
    fields["day_first"] = day_first_question(path, header, fields["date"], prefix)
    account = account_picker(prefix, (words[0] if words else "").lower())
    ready = bool(fields["description"]) and account is not None and bool(fields["name"].strip())
    if fields["description"]:
        ready = show_preview(path, fields, header) and ready
    if st.button("Save and import", type="primary", disabled=not ready, key=f"{prefix}_save"):
        try:
            finish_teaching(result, actions.teach_csv(path, fields, header, chosen_account(account)))
        except (config.AccountsError, formats.FormatsError, load.LoadError) as error:
            st.error(queries.plain_markdown(error))


def teach_receipt_form(result: dict, header: list[str], columns: list[str], prefix: str, guess: str) -> None:
    """Name the columns of an order history (a store's receipts), and what a charge for it reads
    like, then save the layout and import the file: its items are matched to charges, never added."""
    prefix = f"{prefix}_receipt"
    st.caption("An order history's items are matched to the charges on your accounts and split across categories. "
               "They never add money.")
    left, right = st.columns(2)
    fields = {"name": left.text_input("What to call this layout", value=guess or "Store orders", key=f"{prefix}_layout"),
              "hint": right.text_input("What its charges read", key=f"{prefix}_hint", placeholder="EXAMPLE STORE",
                                       help="Text a charge's description contains, such as the store's name.")}
    left, right = st.columns(2)
    fields["order_id"] = left.selectbox("Order id column", columns, key=f"{prefix}_order_id")
    fields["date"] = right.selectbox("Date column", columns, key=f"{prefix}_date")
    left, right = st.columns(2)
    fields["item"] = left.selectbox("Item column", columns, key=f"{prefix}_item")
    fields["amount"] = right.selectbox("Amount column", columns, key=f"{prefix}_amount",
                                       index=min(1, len(columns) - 1))
    signs = ["positive", "negative"]
    fields["spending_is"] = st.radio("A purchase shows as", signs, horizontal=True, key=f"{prefix}_spending",
                                     format_func={"positive": "positive, like 12.50", "negative": "negative, like -12.50"}.get)
    optional = [None, *columns]
    for first, second, label in (("quantity", "tax", "Quantity column"), ("shipping", "total", "Shipping column")):
        left, right = st.columns(2)
        fields[first] = left.selectbox(f"{label} (optional)", optional, key=f"{prefix}_{first}",
                                       format_func=lambda name: "None" if name is None else name)
        fields[second] = right.selectbox(f"{'Tax' if second == 'tax' else 'Order total'} column (optional)", optional,
                                         key=f"{prefix}_{second}", format_func=lambda name: "None" if name is None else name)
    ready = bool(fields["name"].strip()) and bool(fields["hint"].strip())
    if st.button("Save and import", type="primary", disabled=not ready, key=f"{prefix}_save"):
        try:
            finish_teaching(result, actions.teach_receipt(Path(result["path"]), fields, header))
        except (config.AccountsError, formats.FormatsError, load.LoadError) as error:
            st.error(queries.plain_markdown(error))


def teach_fidelity(result: dict) -> None:
    """Say what each Fidelity account a file names, and none of yours matches, is: the account its
    earlier rows were filed under (an unclaimed one), one of your Fidelity accounts whose name there
    changed, or a new one, with what it is."""
    labels, prefix = result["labels"], f"fidelity_{result.get('form_key', result['file'])}"
    one = len(labels) == 1
    st.markdown(f"This Fidelity file names {'an account' if one else f'{len(labels)} accounts'} not among yours "
                f"yet. Say what {'it is' if one else 'each is'}, and it's added to your accounts by the name in the "
                "file's Account column. The account number isn't kept.")
    yours = actions.your_accounts()  # never the example accounts: they aren't the user's
    labeled = account_labels(yours)
    unclaimed = actions.unclaimed_accounts()
    renamed = [key for key, spec in yours.items()
               if spec["institution"] == "fidelity" and key not in result.get("matched", [])]

    def describe(option: str) -> str:
        if option == "new":
            return "A new account…"
        if option in unclaimed:
            return f"{unclaimed[option]['name']}, holding the rows imported before"
        return f"{labeled[option]}, which Fidelity now calls this"

    choices, ready = {}, True
    for label in labels:
        row = f"{prefix}_{load.normalize(label)}"  # by the Account, so an answer stays with it when the list changes
        st.markdown(f"**{queries.plain_markdown(label)}**")
        earlier = actions.unclaimed_match(label)
        choice = st.selectbox("Which account is it?", [*([earlier] if earlier else []), "new", *renamed],
                              key=f"{row}_account", format_func=describe)
        if choice != "new":
            choices[label] = {"key": choice}
            continue
        guess = actions.fidelity_guess(label)
        kinds, caps = list(actions.FIDELITY_KINDS), list(actions.RETIREMENT_CAPS)
        left, right = st.columns(2)
        name = left.text_input("Its name on this page", value=label, key=f"{row}_name")
        kind = right.radio("It's", kinds, index=kinds.index(guess["kind"]), format_func=actions.FIDELITY_KINDS.get,
                           key=f"{row}_kind")
        cap = None
        if kind == "retirement":
            cap = st.radio("Which kind?", caps, horizontal=True,
                           index=caps.index(guess["cap"]) if guess["cap"] in caps else caps.index(None),
                           format_func=actions.RETIREMENT_CAPS.get, key=f"{row}_cap")
        ready = ready and bool(name.strip())
        choices[label] = {"name": name, "kind": kind, "cap": cap}
    if st.button("Save and import", type="primary", disabled=not ready, key=f"{prefix}_save"):
        # Other files waiting on Fidelity accounts are imported again too, so no form is left
        # asking about an account this one has just added.
        waiting = [other for other in st.session_state.get("import_results", []) if other is not result
                   and "path" in other and (other.get("unknown") == "fidelity" or other.get("skipped"))]
        matched = {key for each in (result, *waiting) for key in each.get("matched", [])}
        try:
            outcome = actions.teach_fidelity(Path(result["path"]), choices, matched,
                                             [Path(other["path"]) for other in waiting])
        except (config.AccountsError, load.LoadError) as error:
            st.error(queries.plain_markdown(error))
        else:
            finish_teaching(result, outcome, waiting)


def teach_built_in(result: dict) -> None:
    """Add the account a Bank of America or Amex file goes to, which isn't among yours yet."""
    institution, prefix = result["unknown"], f"{result['unknown']}_{result['file']}"
    account = built_in_fields(institution, prefix)
    if st.button("Save and import", type="primary", disabled=account is None, key=f"{prefix}_save"):
        save_built_in(result, account)


def built_in_fields(institution: str, prefix: str) -> dict | None:
    """The questions for adding the account a Bank of America or Amex file goes to: the example's,
    under the key the file's rows always have (load.BUILT_IN_ACCOUNTS), so rows filed there before
    are found again. Returns {"built_in": institution, "name", "paid_from", "hint"}, or None while
    the name is empty."""
    key, bank = load.BUILT_IN_ACCOUNTS[institution], load.BANK_NAMES[institution]
    example = actions.example_setup()[0][key]
    yours = actions.your_accounts()  # never the example accounts: they aren't the user's
    st.markdown(f"Every {bank} export goes to one {'card' if example['kind'] == 'credit' else 'checking account'}, "
                "which isn't among your accounts yet. Add it, and the file is imported.")
    if key in actions.unclaimed_accounts():
        st.caption(f"Rows from {bank} imported before are already filed under it, and count again once it's added.")
    name = st.text_input("Its name on this page", value=example["name"], key=f"{prefix}_name")
    others = [side for pair in actions.example_pairs(key, yours) for side in pair["accounts"] if side != key]
    if others:
        names = queries.plain_markdown(", ".join(yours[other]["name"] for other in others))
        st.caption(f"Money moving between it and {names} is matched "
                   "up as transfers, never spending.")
    paid_from, hint = None, ""
    if example["kind"] == "credit" and not others:
        paid_from, hint = payer_picker(prefix, yours, placeholder="AMERICAN EXPRESS")
    return {"built_in": institution, "name": name, "paid_from": paid_from, "hint": hint} if name.strip() else None


def save_built_in(result: dict, account: dict) -> None:
    """Add that account (built_in_fields) and import the file, and with it the other files that wait
    for the same account, so no form is left asking for it."""
    waiting = [other for other in st.session_state.get("import_results", [])
               if other is not result and other.get("unknown") == account["built_in"] and "path" in other]
    try:
        outcome = actions.teach_built_in(Path(result["path"]), account["built_in"], account["name"], account["paid_from"],
                                         account["hint"], [Path(other["path"]) for other in waiting])
    except (config.AccountsError, load.LoadError) as error:
        st.error(queries.plain_markdown(error))
    else:
        finish_teaching(result, outcome, waiting)


def bring_to_the_form() -> None:
    """Put the form on screen after a click or an upload in the sidebar opened it: on a phone the
    sidebar covers the page, so it is closed, and the page scrolls to the form."""
    count = st.session_state["shown_forms"] = st.session_state.get("shown_forms", 0) + 1
    st.iframe(BARE_FRAME + """<script>
// opening %d: a new number makes the browser run this again
const page = window.parent.document;
if (window.parent.matchMedia("(max-width: 767.98px)").matches) {
  const close = page.querySelector("[data-testid='stSidebarCollapseButton'] button");
  if (close) close.click();
}
const form = page.querySelector(".st-key-new_files");
if (form) form.scrollIntoView();
</script>""" % count, height=1, tab_index=-1)


def teach_panel() -> None:
    """Above the tabs, while an import has files no layout matches, files that fit several
    accounts, Fidelity accounts none of yours does, or a Bank of America or Amex file whose account
    isn't yours: a form for each, to teach it."""
    pending = [result for result in st.session_state.get("import_results", []) if result.get("unknown")]
    if not pending:
        return
    with st.container(key="new_files"):
        if all(result["unknown"] == "fidelity" for result in pending):
            count = len({load.normalize(label) for result in pending for label in result["labels"]})
            st.subheader("Add a Fidelity account" if count == 1 else f"Add {count} Fidelity accounts")
            st.caption("Say what each one is, then Save and import. They don't count until then. They are saved to "
                       "data/accounts.toml.")
        elif all(result["unknown"] == "account" for result in pending):
            st.subheader("Which account is this file for?" if len(pending) == 1 else
                         f"Which accounts are these {len(pending)} files for?")
            st.caption("More than one account could have files like this. Nothing is imported until you say.")
        else:
            st.subheader("Teach this file" if len(pending) == 1 else f"Teach these {len(pending)} files")
            st.caption("Once taught, files with the same layout import by themselves. Layouts are saved to "
                       "data/formats.toml, and new accounts to data/accounts.toml.")
        forms = {"ofx": teach_ofx, "fidelity": teach_fidelity, "account": ask_account,
                 **dict.fromkeys(load.BUILT_IN_ACCOUNTS, teach_built_in)}
        for result in pending:
            with st.expander(queries.plain_markdown(result["file"]), expanded=True):
                forms.get(result["unknown"], teach_csv)(result)
                if st.button("Leave this file out", key=f"leave_out_{result['file']}",
                             help="Closes this form and imports nothing more from the file. Its saved copy stays as "
                                  "it is: import the file again to get the form back."):
                    leave_out(result)
    if st.session_state.pop("show_form", False):
        bring_to_the_form()


def inflow_bars(frame) -> go.Figure:
    """Brokerage inflow by month this year: a gold bar for money put in, a dimmed gold bar for
    money taken back out, exact values on hover."""
    figure = go.Figure(go.Bar(
        x=[queries.month_label(month) for month in frame["month"]], y=frame["inflow"],
        marker={"color": [GOLD_MARK if value >= 0 else LIFT for value in frame["inflow"]]},
        hovertemplate="%{x}: %{y:$,.0f}<extra></extra>",
    ))
    figure.update_xaxes(visible=False)
    figure.update_yaxes(visible=False)
    figure.update_layout(height=110, margin={"l": 0, "r": 0, "t": 8, "b": 8}, showlegend=False, bargap=0.25,
                         barcornerradius=4)
    return figure


def slice_order(categories: list[str]) -> list[str]:
    """Largest-first categories reordered big, small, big, small... around the pie, so the small
    slices sit between big ones and their outside labels don't pile up in one place."""
    order, front, back = [], 0, len(categories) - 1
    while front <= back:
        order.append(categories[front])
        if front != back:
            order.append(categories[back])
        front, back = front + 1, back - 1
    return order


def ramp_colors(categories: list[str], amounts) -> list[str]:
    """Each category's color by its size, in `categories` order: the largest takes the ramp's first
    step (darkest yellow), each smaller one RAMP_STEP steps lighter, and the smallest few share the
    last step (lightest off-white)."""
    by_size = sorted(categories, key=lambda name: -amounts[name])
    rank = {name: place for place, name in enumerate(by_size)}
    return [RAMP[min(rank[name] * RAMP_STEP, len(RAMP) - 1)] for name in categories]


def spending_pie(spending, categories: list[str], height: int = 440) -> go.Figure:
    """The month's spending as a ring, a slice per category in `categories` order, colored by size
    from darkest yellow to lightest off-white with a gap of background between slices, each labeled
    outside with its name and amount. In the middle, the month's spending after refunds, as the
    verdict counts it: a category that came to a refund has no slice, but lowers it (refunds_note)."""
    amounts = spending.set_index("category")["amount"]
    figure = go.Figure(go.Pie(
        labels=[name.capitalize() for name in categories], values=[amounts[name] for name in categories],
        marker={"colors": ramp_colors(categories, amounts), "line": {"color": SURFACE, "width": 2}},
        hole=0.6, sort=False, direction="clockwise", rotation=0, automargin=True,
        textposition="outside", texttemplate="<b>%{label}</b><br>%{value:$,.0f}",
        hovertemplate="%{label}: %{value:$,.0f} (%{percent})<extra></extra>",
    ))
    total = queries.cents(amounts.sum())
    figure.add_annotation(text=f"<b>{queries.money(total)}</b><br>spent", showarrow=False, font={"size": 18})
    figure.update_layout(height=height, margin={"l": 20, "r": 20, "t": 20, "b": 20}, showlegend=False)
    return figure


def refunds_note(spending: pd.DataFrame) -> str | None:
    """Why the ring's slices add up to more than its middle, in a month when more came back in a
    category than went out: "Not in the ring, but taken off its total: Shopping, $205 back."."""
    back = [f"{row.category.capitalize()}, {queries.money(-row.amount)} back" for row in spending.itertuples()
            if row.amount <= -0.5]  # less shows as $0
    return queries.plain_markdown(f"Not in the ring, but taken off its total: {'; '.join(back)}.") if back else None


def trend_chart(frame) -> go.Figure:
    """Twelve months of income (cream), spending (tan) and brokerage inflow (gold, or dimmed gold
    when money came back out), as grouped bars on one dollar axis."""
    labels = [f"{queries.month_label(month)[:3]} {month[2:4]}" for month in frame["month"]]
    figure = go.Figure()
    inflow = [GOLD_MARK if value >= 0 else LIFT for value in frame["brokerage"]]
    for name, column, color in (("Income", "income", CREAM_MARK), ("Spending", "spending", TAN),
                                ("Brokerage inflow", "brokerage", inflow)):
        figure.add_bar(name=name, x=labels, y=frame[column], marker={"color": color},
                       hovertemplate=f"{name}: %{{y:$,.0f}}<extra></extra>")
    figure.update_yaxes(tickprefix="$", tickformat=",.0f", gridcolor=GRID, zerolinecolor=TAN)
    figure.update_layout(barmode="group", bargap=0.3, bargroupgap=0.08, barcornerradius=4, height=300,
                         margin={"l": 0, "r": 0, "t": 30, "b": 0}, hovermode="x unified",
                         legend={"orientation": "h", "y": 1.12, "x": 0})
    return figure


def why_words(group: dict) -> str:
    """What the Uncategorized table's Why column says of a merchant (queries.uncategorized): where its
    prefilled category came from, or the bank's own."""
    source = f"Amex: {group['source_category']}" if group["source_category"] else ""
    return f"suggested: {group['suggested_from']}" if group["suggested_from"] else source


def rules_table(loose: pd.DataFrame, month: str) -> None:
    """Every uncategorized merchant in one table: tick Save on the rows to keep, adjust a pattern or
    category, and one button saves them all and re-runs the rules once. A category is prefilled
    when there is a fair guess, and says where the guess came from."""
    options = rule_categories()
    table = loose.drop(columns=["rows"]).assign(  # rows stay in the query, out of the editor
        save=False,
        category=[name if name in options else None for name in loose["suggested"]],
        match="contains",
        account=None, min=float("nan"), max=float("nan"),
        hint=[why_words(group) for group in loose.to_dict("records")],
    )
    # The editor keeps edits by row number, so its key changes with the rows it lists: after a save
    # (rows drop out) and after an import (rows arrive), no edit lands on another merchant's row.
    round_number = st.session_state.get("rules_round", 0)
    rows_seen = zlib.crc32("|".join(loose["merchant"]).encode())
    # The conditions stay out of the way until asked for. Edits are kept by the editor's key, so
    # turning More off and on again keeps what was typed in them.
    more = st.toggle("More: account and amount", key="rules_more",
                     help="Make a rule apply only to one account, or only to amounts in a range (without the sign), "
                          "so COSTCO under $80 can be gas and the rest groceries. The first rule that matches decides, so "
                          "save the narrower rule first; to narrow a rule already saved, edit rules.csv.")
    conditions = ["account", "min", "max"] if more else []
    accounts = account_labels(config.ACCOUNTS)
    edited = st.data_editor(
        table, hide_index=True, width="stretch", key=f"rules_{month}_{round_number}_{rows_seen}",
        column_order=["save", "merchant", "count", "total", "pattern", "category", "match", *conditions, "hint"],
        disabled=["merchant", "count", "total", "hint"],
        column_config={
            "save": st.column_config.CheckboxColumn("Save", width="small", help="Tick each row to save as a rule."),
            "merchant": st.column_config.TextColumn("Merchant", width="medium"),
            "count": st.column_config.NumberColumn("Rows", width="small"),
            "total": st.column_config.NumberColumn("Total", format="dollar", width="small"),
            "pattern": st.column_config.TextColumn("Pattern", width="medium", help="Matched against the uppercased description. "
                                                   "The suggestion is the part every row shares."),
            "category": st.column_config.SelectboxColumn("Category", options=options,
                                                         help="Missing one? Add it under Categories in the sidebar."),
            "match": st.column_config.SelectboxColumn("Match", options=["contains", "regex"], width="small"),
            "account": st.column_config.SelectboxColumn("Account", options=list(accounts), width=130,
                                                        format_func=lambda key: accounts.get(key, key),
                                                        help="Only this account's rows. Empty: any account."),
            "min": st.column_config.NumberColumn("From $", format="dollar", min_value=0.0, width="small",
                                                 help="Only rows of at least this amount, without the sign. Empty: no floor."),
            "max": st.column_config.NumberColumn("To $", format="dollar", min_value=0.0, width="small",
                                                 help="Only rows of at most this amount, without the sign. Empty: no ceiling."),
            "hint": st.column_config.TextColumn("Why", width="medium", help="Where a prefilled category came from. A suggestion "
                                                "is only saved when you tick Save."),
        })
    chosen = edited[edited["save"].fillna(False).astype(bool)]
    if st.button(f"Save {len(chosen)} rule{'s' * (len(chosen) != 1)} and re-run", type="primary", disabled=chosen.empty):
        try:
            refused = actions.add_rules(chosen_rules(chosen, loose))
        except (categorize.RulesError, config.CategoriesError) as error:
            st.error(queries.plain_markdown(error))
            return
        st.session_state["rules_refused"] = {"month": month, "refused": refused}
        st.session_state["rules_round"] = round_number + 1
        keep_waiting_results()
        st.rerun()
    last = st.session_state.get("rules_refused", {})
    for merchant, reason in (last.get("refused", {}) if last.get("month") == month else {}).items():
        st.warning(f"{queries.plain_markdown(merchant)}: not saved, {queries.plain_markdown(reason)}")
    unmapped = sorted({source for source in loose["source_category"] if source} - set(mapped_sources()))
    if unmapped:
        with st.expander(f"Map Amex's categories ({len(unmapped)} new)"):
            with st.form("map_source"):
                theirs = st.selectbox("Amex's category", unmapped)
                mine = st.selectbox("Suggests", options)
                if st.form_submit_button("Save mapping"):
                    try:
                        actions.map_source_category("amex", theirs, mine)
                        st.rerun()
                    except config.CategoriesError as error:
                        st.error(queries.plain_markdown(error))


def item_rules_table(month: str) -> None:
    """Under Uncategorized: the month's receipt items no item rule named, by item key, in a table
    like the merchant table (tick Save, adjust the pattern and category, More for the account and
    amount of an item). Its Save is secondary: the merchant table's is the view's one gold button.
    Saved rules go to item_rules.csv and the rules re-run."""
    loose = queries.items_without_rule(month)
    if loose.empty:
        st.session_state.pop("item_rules_refused", None)
        return
    st.subheader("Items without a rule")
    st.caption("Receipt items no item rule sorted: they sit in their charge's category until a rule names them.")
    options = [name for name in config.spending_names() if name != "uncategorized"]
    table = loose.drop(columns=["rows", "descriptions"]).assign(
        save=False, category=[name if name in options else None for name in loose["category"]],
        match="contains", account=None, min=float("nan"), max=float("nan"),
        hint=[f"now in {name}" for name in loose["category"]])
    round_number = st.session_state.get("item_rules_round", 0)
    rows_seen = zlib.crc32("|".join(loose["merchant"]).encode())
    more = st.toggle("More: account and amount", key="item_rules_more",
                     help="Make an item rule apply only to one account's charges, or only to items in an amount range "
                          "(the item's share of the charge). The first rule that matches decides.")
    conditions = ["account", "min", "max"] if more else []
    accounts = account_labels(config.ACCOUNTS)
    edited = st.data_editor(
        table, hide_index=True, width="stretch", key=f"item_rules_{month}_{round_number}_{rows_seen}",
        column_order=["save", "merchant", "count", "total", "pattern", "category", "match", *conditions, "hint"],
        disabled=["merchant", "count", "total", "hint"],
        column_config={
            "save": st.column_config.CheckboxColumn("Save", width="small", help="Tick each row to save as an item rule."),
            "merchant": st.column_config.TextColumn("Item", width="medium"),
            "count": st.column_config.NumberColumn("Items", width="small"),
            "total": st.column_config.NumberColumn("Total", format="dollar", width="small"),
            "pattern": st.column_config.TextColumn("Pattern", width="medium", help="Matched against the item's name, "
                                                   "uppercased. The suggestion is the part every name shares."),
            "category": st.column_config.SelectboxColumn("Category", options=options,
                                                         help="Spending categories and their subcategories."),
            "match": st.column_config.SelectboxColumn("Match", options=["contains", "regex"], width="small"),
            "account": st.column_config.SelectboxColumn("Account", options=list(accounts), width=130,
                                                        format_func=lambda key: accounts.get(key, key),
                                                        help="Only items on this account's charges. Empty: any account."),
            "min": st.column_config.NumberColumn("From $", format="dollar", min_value=0.0, width="small",
                                                 help="Only items of at least this amount. Empty: no floor."),
            "max": st.column_config.NumberColumn("To $", format="dollar", min_value=0.0, width="small",
                                                 help="Only items of at most this amount. Empty: no ceiling."),
            "hint": st.column_config.TextColumn("Why", width="medium", help="Where the item sits now."),
        })
    chosen = edited[edited["save"].fillna(False).astype(bool)]
    if st.button(f"Save {len(chosen)} item rule{'s' * (len(chosen) != 1)} and re-run", disabled=chosen.empty,
                 key="save_item_rules"):
        try:
            refused = actions.add_item_rules(chosen_rules(chosen, loose))
        except (categorize.RulesError, config.CategoriesError) as error:
            st.error(queries.plain_markdown(error))
            return
        st.session_state["item_rules_refused"] = {"month": month, "refused": refused}
        st.session_state["item_rules_round"] = round_number + 1
        st.rerun()
    last = st.session_state.get("item_rules_refused", {})
    for key, reason in (last.get("refused", {}) if last.get("month") == month else {}).items():
        st.warning(f"{queries.plain_markdown(key)}: not saved, {queries.plain_markdown(reason)}")


def text_or_none(value) -> str | None:
    """A cell the editor gave back as text, or None for an empty one (None, NaN or blank)."""
    return value.strip() if isinstance(value, str) and value.strip() else None


def chosen_rules(chosen: pd.DataFrame, loose: pd.DataFrame) -> list[dict]:
    """The ticked rows as add_rules takes them, with their conditions (account, min, max) where
    filled in. Each merchant's descriptions and rows come from the query, never back through the
    editor, which may hand a list back as an array."""
    descriptions = dict(zip(loose["merchant"], loose["descriptions"]))
    merchant_rows = dict(zip(loose["merchant"], loose["rows"]))
    return [{"merchant": row["merchant"], "pattern": text_or_none(row["pattern"]) or "",
             "category": text_or_none(row["category"]), "match": text_or_none(row["match"]) or "contains",
             "descriptions": list(descriptions[row["merchant"]]), "rows": list(merchant_rows[row["merchant"]]),
             "account": text_or_none(row.get("account")), "min": number_or_none(row.get("min")),
             "max": number_or_none(row.get("max"))}
            for row in chosen.to_dict("records")]


def number_or_none(value) -> float | None:
    """A cell the editor gave back as a number, or None for an empty one (None or NaN)."""
    return None if value is None or pd.isna(value) else float(value)


def mapped_sources() -> dict[str, str]:
    """Amex's categories already mapped to yours; empty when categories.toml can't be read."""
    try:
        return config.read_source_categories(config.CATEGORIES_PATH).get("amex", {})
    except config.CategoriesError:
        return {}


def empty(text: str) -> None:
    """A tab with nothing to show yet: one muted, centered sentence without a box, as the design system has it."""
    st.caption(text, text_alignment="center")


def month_page() -> None:
    """The first tab: the verdict, where the month went, brokerage, the trend, the moves between your accounts and
    what is uncategorized."""
    available = queries.months()
    if not available:
        empty("No data yet. Import your bank exports from the sidebar.")
        return

    choices = list(reversed(available))
    pick, banner = st.columns([2, 7], vertical_alignment="bottom")
    month = pick.selectbox("Month", choices, index=choices.index(queries.default_month()), format_func=queries.month_label)
    inflow_by_month = queries.brokerage_inflow_by_month()
    totals = queries.income_and_spending()
    try:
        verdict = queries.verdict(month, inflow_by_month=inflow_by_month, totals=totals)
    except queries.MissingCapsError as error:
        banner.error(queries.plain_markdown(error))  # only the verdict needs the caps: the rest is shown
    else:
        if verdict["green"]:
            banner.success(verdict["text"], icon=":material/check_circle:")
        else:
            banner.error(verdict["text"], icon=":material/error:")

    st.subheader("Where the month went")
    spending = queries.spending_by_category(month)
    categories = slice_order(spending.loc[spending["amount"] > 0, "category"].tolist())
    if not categories:
        st.caption("No spending recorded this month.")
    else:
        ring, items = st.columns([5, 7], gap="large")
        # A phone's width gives a smaller ring, which leaves bands of nothing above and below at the full height.
        ring.plotly_chart(spending_pie(spending, categories, height=340 if phone_browser() else 440), width="stretch",
                          config=CHART_CONFIG, key="pie")
        if note := refunds_note(spending):
            ring.caption(note)
        with items:
            # Streamlit doesn't report clicks on pie slices, so a row of buttons picks the category instead.
            amounts = spending.set_index("category")["amount"]
            by_size = sorted(categories, key=lambda name: -amounts[name])
            largest = by_size[0]
            category = st.pills("Show the biggest items in", by_size, default=largest, key=f"category_{month}",
                                format_func=lambda name: f"{queries.plain_markdown(name.capitalize())} {queries.money(amounts[name])}") or largest
            subcategory_bars(month, category)
            every = st.toggle("Every row", key=f"every_{month}_{category}",
                              help="Every row in the category this month, not just the ten biggest.")
            items = queries.line_items(month, category, limit=-1 if every else 10)
            items["detail"] = [line_detail(name, memo, source) for name, memo, source
                               in zip(items["category"], items["memo"], items["source"])]
            shown = ["date", "amount", "account", "description", *(["detail"] if items["detail"].any() else [])]
            # Amount sits next to Date so a long description can never push it out of view.
            event = st.dataframe(items, hide_index=True, width="stretch", height=35 * (min(len(items), 12) + 1) + 3,
                                 column_order=shown, on_select="rerun", selection_mode="single-row",
                                 key=items_key(month, category, items),
                                 column_config={
                "date": st.column_config.DateColumn("Date", format="MMM D", width="small"),
                "amount": st.column_config.NumberColumn("Amount", format="dollar", width="small"),
                "account": st.column_config.TextColumn("Account", width=130),
                "description": st.column_config.TextColumn("Description"),
                "detail": st.column_config.TextColumn("Detail"),
            })
            chosen = event.selection.rows if event else []
            if chosen and chosen[0] < len(items):
                itemize_panel(items.loc[chosen[0], "id"])
            else:
                st.caption("Select a row to itemize it: one purchase across several categories.")

    brokerage, months_chart = st.columns([1, 3], gap="large")
    with brokerage:
        st.subheader("Brokerage")
        total, by_month = queries.brokerage_year_to_date(month, inflow_by_month=inflow_by_month)
        st.metric("Inflow, year to date", queries.signed_money(total))
        st.plotly_chart(inflow_bars(by_month), width="stretch", config=CHART_CONFIG, key="inflow")
    with months_chart:
        st.subheader("Twelve months")
        st.plotly_chart(trend_chart(queries.trend(month, inflow_by_month=inflow_by_month, totals=totals)),
                        width="stretch", config=CHART_CONFIG, key="trend")

    moves_section(month)

    st.subheader("Uncategorized")
    loose = queries.uncategorized(month)
    if loose.empty:
        st.caption("Nothing uncategorized this month.")
        st.session_state.pop("rules_refused", None)
    else:
        rules_table(loose, month)
        itemize_picker(month)
    item_rules_table(month)


def items_key(month: str, category: str, items: pd.DataFrame) -> str:
    """The line items table's key. It changes with an itemize save and with the rows it lists (a
    rule saved, an import), so a selection never lands on whatever line is now in its place."""
    rows = zlib.crc32("|".join(f"{row_id}:{line}" for row_id, line in zip(items["id"], items["line"])).encode())
    return f"items_{month}_{category}_{st.session_state.get('itemize_round', 0)}_{rows}"


def line_detail(name: str, memo: str, source: str = "") -> str:
    """What the line items' Detail column says of a line: its subcategory, its memo and, for a line
    a receipt gave the row, "receipt"."""
    child = name.partition(config.SUB)[2]
    return " · ".join(part for part in (child.capitalize(), memo, "receipt" if source == "receipt" else "") if part)


def receipt_panel(row_id: str) -> None:
    """Under the line items, for a selected row a receipt itemizes: where the receipt came from and
    its lines (item, category, amount, memo). Itemizing the row by hand overrides it."""
    found = queries.receipt(row_id)
    if found is None:
        return
    if found["kind"] == "typed":
        source = "A receipt you typed in"
    else:
        name = "Amazon" if found["source"] == "amazon" else found["source"]
        source = queries.plain_markdown(f"{name} order of {found['order_date']}" if found["order_date"] else f"{name} order")
    st.markdown(f"**Receipt**: {source}, {queries.money_cents(found['total'])}")
    lines = found["lines"]
    st.dataframe(lines, hide_index=True, width="stretch", height=35 * (min(len(lines), 12) + 1) + 3,
                 column_order=["name", "category", "amount", "memo"], column_config={
        "name": st.column_config.TextColumn("Item"),
        "category": st.column_config.TextColumn("Category", width="small"),
        "amount": st.column_config.NumberColumn("Amount", format="dollar", width="small"),
        "memo": st.column_config.TextColumn("Memo", width="small"),
    })
    st.caption("Saving a split below overrides this receipt.")


def subcategory_bars(month: str, category: str) -> None:
    """A category's subcategories this month, largest first, with what no subcategory took as the
    rest of it. Nothing shows for a category without subcategories."""
    if not config.SUBCATEGORIES.get(category):
        return
    spent = queries.subcategory_spending(month, month)
    names = [name for name in config.named([category], config.SUBCATEGORIES) if spent.get(name, 0)]
    if not names or names == [category]:
        return
    frame = pd.DataFrame({"name": [f"(rest of {category})" if name == category else name.partition(config.SUB)[2].capitalize()
                                   for name in names],
                          "amount": [spent[name] for name in names]})
    frame = frame.sort_values("amount", ascending=False, kind="stable")
    st.dataframe(frame, hide_index=True, width="stretch", height=35 * (len(frame) + 1) + 3, column_config={
        "name": st.column_config.TextColumn("Subcategory"),
        "amount": st.column_config.ProgressColumn("Spent", format="dollar", min_value=0.0,
                                                  max_value=float(max(frame["amount"].max(), 0.01))),
    })


# Between your accounts: its three parts (queries.open_moves), each with what it says of its rows, and the choices.
MOVE_PARTS = {"unsorted": ("Unsorted deposits", "Not counted yet"),
              "waiting": ("Waiting for the other side", "Counted as a move"),
              "maybe": ("May be a move", "Counted as spending until you choose")}
MOVE_CHOICES = {categorize.MINE: "Between my accounts", categorize.OUTSIDE: "From outside", "category": "Choose a category"}
MOVES_SHOWN = 10  # rows of each part, and of the settled ones, before Every row
DOUBLE_CLICK = 0.6  # seconds after a change in which another click on a choice is not meant


def move_amount(amount: float) -> str:
    """An amount's size as a move shows it: "$4,000", with cents only where it has some."""
    return f"${abs(amount):,.2f}".removesuffix(".00")


def move_words(first: list[str], day: str, text: str) -> None:
    """A row's two lines: its amount and day, and what else `first` holds, then its text, muted."""
    when = date.fromisoformat(day)
    amount, *rest = (queries.plain_markdown(part) for part in first)
    st.markdown(" · ".join([f"**{amount}**", f"{when:%b} {when.day}", *rest]))
    st.caption(text)


def account_name(key: str) -> str:
    """An account's name, or its key when it isn't set up."""
    return config.ACCOUNTS.get(key, {}).get("name", key)


def signed_move(row: dict) -> str:
    """A row's amount with its sign."""
    return ("+" if row["amount"] > 0 else "−") + move_amount(row["amount"])


def shown_moves(name: str, month: str, rows: list) -> list:
    """The first MOVES_SHOWN of a long list, or all of it with Every row on."""
    if len(rows) <= MOVES_SHOWN or st.toggle(f"Every row ({len(rows)})", key=f"moves_every_{name}_{month}"):
        return rows
    return rows[:MOVES_SHOWN]


def just_moved() -> bool:
    """Whether a change was saved a moment ago: the list has moved up, and this is a double click's second half,
    which fell on another row."""
    return time.monotonic() - st.session_state.get("moves_changed", float("-inf")) < DOUBLE_CLICK


def note_move(row_id: str, key: str, was: str | None) -> None:
    """Remember a click on one of a row's choices for the run it starts (moves_section). A click on the choice that
    shows already comes as None: on a waiting row's Between my accounts it makes that choice yours. The round in
    the row's keys goes up unless its form opens, so that no choice stays marked that isn't saved."""
    choice = st.session_state.get(key) or (was if was == categorize.MINE else None)
    ignored = "move_clicked" in st.session_state or just_moved()
    if choice == "category" and not ignored:
        return
    st.session_state[f"moves_round_{row_id}"] = st.session_state.get(f"moves_round_{row_id}", 0) + 1
    if choice and not ignored:
        st.session_state["move_clicked"] = (row_id, choice)


def change_moves(change, *args) -> str:
    """Make one change under Between your accounts and start the page again, or return why it can't be made."""
    try:
        change(*args)
    except (categorize.MovesError, categorize.SplitsError, receipts.ReceiptError, categorize.RulesError, config.CategoriesError) as error:
        return queries.plain_markdown(error)
    st.session_state["moves_changed"] = time.monotonic()
    keep_waiting_results()
    st.rerun()


def moves_section(month: str) -> None:
    """Between your accounts: the month's rows that are or may be one side of a move, each with three choices that a
    click saves for that row alone, then what is settled, closed, and what is open in other months. Nothing where
    there is none of it."""
    found = queries.moves(month)
    clicked = st.session_state.pop("move_clicked", None)
    refused = {}
    if clicked and clicked[0] in {row["id"] for part in found["open"].values() for row in part}:  # not settled in another tab
        refused[clicked[0]] = change_moves(actions.mark_move, *clicked)
    settled = [found[name] for name in ("pairs", "apart", "marked")]
    if not (any(found["open"].values()) or any(settled) or found["elsewhere"]):
        return
    st.subheader("Between your accounts")
    move_warnings(whole_file=True)
    for name, (title, note) in MOVE_PARTS.items():
        if rows := found["open"][name]:
            with st.container(key=f"moves-{name}", gap=None):
                st.markdown(f"**{title}** <span>{note}</span>", unsafe_allow_html=True)
                for row in shown_moves(name, month, rows):
                    open_move(row, name == "waiting", refused.get(row["id"]))
    if not any(found["open"].values()):
        st.caption(f"Everything in {date.fromisoformat(month + '-01'):%B} is settled.")
    if any(settled):
        settled_moves(month, found)
    if found["elsewhere"]:
        counts = [f"{count} in " + (f"{date.fromisoformat(other + '-01'):%B}" if other[:4] == month[:4] else queries.month_label(other))
                  for other, count in found["elsewhere"].items()]
        more = sum(list(found["elsewhere"].values())[6:])
        st.caption("Also open: " + ", ".join([*counts[:6], *([f"{more} in other months"] if more else [])]))


def open_move(row: dict, waiting: bool, refused: str | None) -> None:
    """One open row: what it is, its choices, why the last one was refused, and with Choose a category the category,
    Always for this text and Save. A transfer needs a rule: for this row alone it is Between my accounts."""
    row_id, round_number = row["id"], st.session_state.get(f"moves_round_{row['id']}", 0)
    key = f"move_{row_id}_{round_number}"
    with st.container(key=f"moverow-{row_id}"):
        words, choices = st.columns([2, 3.4])
        with words.container(gap=None):
            move_words([signed_move(row), account_name(row["account"])], row["date"], queries.plain_markdown(row["description"]))
        with choices:
            default = categorize.MINE if waiting else None
            which_row = f"{queries.plain_markdown(row['description'])}, {signed_move(row)}"
            chosen = st.pills(which_row, list(MOVE_CHOICES), default=default, format_func=MOVE_CHOICES.get, key=key,
                              label_visibility="collapsed", on_change=note_move,
                              args=(row_id, key, st.session_state.get(key, default)))
            if refused:
                st.error(refused)
            if chosen != "category":
                return
            pattern = categorize.suggested_pattern([row["description"]])
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                st.markdown(":small[Category]", width="content")
                names = [name for name in (*config.spending_names(), *config.income_names()) if name != "uncategorized"]
                if st.session_state.get(f"move_always_{row_id}_{round_number}"):
                    names.append("transfer")
                keep_choice(f"move_category_{row_id}_{round_number}", names)
                category = st.selectbox("Category", names, index=None, placeholder="Choose", width=150, format_func=str.capitalize,
                                        label_visibility="collapsed", key=f"move_category_{row_id}_{round_number}")
                always = st.checkbox("Always for this text", key=f"move_always_{row_id}_{round_number}", width="content",
                                     help="Saves a rule, for the rows here and those that come later.")
                save = st.button("Save", type="primary", key=f"move_save_{row_id}_{round_number}", disabled=category is None)
            if always:
                st.caption(f"Every row with {queries.plain_markdown(pattern)} in its text.")
            if save:
                st.error(change_moves(actions.categorize_move, row_id, category, always))


def settled_moves(month: str, found: dict) -> None:
    """The closed line with what is settled: the pairs matched by amount, each with Not a match, and what you chose,
    each with Undo."""
    pairs, yours = len(found["pairs"]), len(found["apart"]) + len(found["marked"])
    label = [f"{pairs} pair{'s' * (pairs != 1)} matched by amount"] * bool(pairs) + [f"{yours} sorted by you"] * bool(yours)
    entries = []  # (day, amount, second line, button, key, what the button does)
    for name, button, change in (("pairs", "Not a match", actions.separate_pair), ("apart", "Undo", actions.rejoin_pair)):
        for pair in found[name]:
            out, into = pair["out"], pair["in"]
            sides = " → ".join(queries.plain_markdown(account_name(row["account"])) for row in (out, into))
            entries.append(((into if into["month"] == month else out)["date"], move_amount(out["amount"]),
                            sides + (" · Not a match" if name == "apart" else ""), button, f"{name}_{out['id']}_{into['id']}",
                            (change, out["id"], into["id"])))
    for row in found["marked"]:
        named = MOVE_CHOICES.get(row["choice"])  # else a category
        entries.append((row["date"], signed_move(row),
                        " · ".join(queries.plain_markdown(part) for part in (row["description"], named or row["choice"].capitalize())), "Undo",
                        f"{row['choice'] if named else 'category'}_{row['id']}",
                        (actions.mark_move, row["id"], None) if named else (actions.undo_category, row["id"])))
    entries.sort(key=lambda entry: entry[0], reverse=True)
    with st.expander(", ".join(label), key=f"moves_settled_{month}"):
        for day, amount, text, button, key, change in shown_moves("settled", month, entries):
            with st.container(key=f"moverow-{key}", horizontal=True, vertical_alignment="center", wrap=False):
                with st.container(gap=None):
                    move_words([amount], day, text)
                clicked = st.button(button, key=f"move_{key}") and not just_moved()
            if clicked:
                st.error(change_moves(*change))


def itemize_picker(month: str) -> None:
    """Under the Uncategorized table, which groups rows by merchant: pick one of the month's
    uncategorized rows to itemize, when a charge covers several kinds of spending and no rule could
    sort it. Once saved it leaves the table, and shows in its lines' categories."""
    rows = queries.uncategorized_rows(month)
    if rows.empty:
        return
    labels = {row.id: f"{row.date:%b} {row.date.day}  {row.description}  {queries.money_cents(-row.amount)}  ({row.account})"
              for row in rows.itertuples()}
    key = f"itemize_pick_{month}_{st.session_state.get('itemize_round', 0)}"
    keep_choice(key, list(labels))  # a rule saved above may have sorted the row picked
    picked = st.selectbox("Itemize a row", list(labels), index=None, format_func=labels.get,
                          key=key,
                          placeholder="Choose a row to split across categories",
                          help="One charge that covers several things, such as an Amazon order: give each part its "
                               "category. Itemized rows leave this table.")
    if picked:
        itemize_panel(picked, "loose")


RECEIPT_FILE_TYPES = ["pdf", "png", "jpg", "jpeg", "heic"]


def itemize_panel(row_id: str, where: str = "items") -> None:
    """Itemize one row, by hand in one of two ways: a split (each line a category, an amount and a
    memo) or, with "From a receipt" ticked, the receipt's items with its tax, shipping and discount
    spread over them. Save is offered only once the lines add up to the row; Stop itemizing puts the
    row back to what the rules make of it. A row an imported receipt (Amazon, a taught layout) itemizes
    shows its items read-only first: a split saved here overrides it. `where` keeps its widgets apart
    from the same row's Itemize elsewhere on the page (the line items, the Uncategorized picker)."""
    row = queries.transaction(row_id)
    if row is None:
        return
    total = queries.cents(-row["amount"])
    existing = actions.split_lines_spent(row_id)
    found = queries.receipt(row_id)
    imported = found is not None and found["kind"] == "imported"
    try:
        typed = receipts.read_typed().get(row_id, [])
    except receipts.ReceiptError:
        typed = []
    if imported:
        receipt_panel(row_id)
    st.markdown(f"**Itemize** {row['date']} {queries.plain_markdown(row['description'])}, {queries.money_cents(total)}")
    round_number = st.session_state.get("itemize_round", 0)
    by_receipt = False
    if not imported and total > 0:
        by_receipt = st.checkbox("From a receipt", value=bool(typed) and not existing,
                                 key=f"receipt_tick_{where}_{row_id}_{round_number}",
                                 help="Type in the receipt's items, tax, shipping and discount: they are spread over the "
                                      "items to the cent. A PDF or photo of it can be kept with the row.")
    own = row["subcategory"] if isinstance(row["subcategory"], str) else row["category"]
    # An itemized row leaves Uncategorized, so each line says where it goes.
    own = None if own in ("uncategorized", config.UNSORTED) else own
    if by_receipt:
        receipt_form(row_id, where, row, total, own, typed, round_number)
    else:
        if typed:
            st.caption("This row has a receipt you typed in. Saving a split here replaces it.")
        split_form(row_id, where, total, own, existing, round_number)
    attachment_offer(row_id, where, typed)
    if (existing or typed) and st.button("Stop itemizing", key=f"stop_split_{where}_{row_id}",
                                         help="Remove its lines and receipt: the row counts as one again, as the rules sort it. "
                                              "A file attached to the receipt stays on disk."):
        finish_itemize(row_id, None, "Back to one line")


def split_form(row_id: str, where: str, total: float, own: str | None, existing: list[dict], round_number: int) -> None:
    """The split table: category, amount spent and memo for each line, and Save itemized."""
    start = pd.DataFrame(existing or [{"category": own, "amount": total, "memo": ""}],
                         columns=["category", "amount", "memo"])
    names = [name for name in (*config.spending_names(), *config.income_names()) if name != "uncategorized"]
    names += [line["category"] for line in existing if line["category"] not in names]  # one since removed: shown, refused on save
    edited = st.data_editor(start, num_rows="dynamic", hide_index=True, width="stretch",
                            key=f"itemize_{where}_{row_id}_{round_number}", column_config={
        "category": st.column_config.SelectboxColumn("Category", options=names, required=True),
        "amount": st.column_config.NumberColumn("Amount", format="dollar", required=True),
        "memo": st.column_config.TextColumn("Memo"),
    })
    lines, rest = itemize_lines(edited, total)
    unchanged = not existing and lines == itemize_lines(start, total)[0]  # saving it would only pin the row
    st.caption(f"Rest: {queries.money_cents(rest)}" + ("" if rest == 0 else " — the lines must add up to the row to save.")
               + (" Give each line a category." if any(not isinstance(name, str) for name in edited["category"]) else ""))
    if st.button("Save itemized", disabled=rest != 0 or not lines or unchanged, key=f"save_split_{where}_{row_id}"):
        finish_itemize(row_id, actions.lines_signed(lines), "Itemized")


def to_cents(value) -> int:
    """Dollars typed in a table or number box as integer cents, never through float arithmetic."""
    return int((Decimal(f"{float(value):.2f}") * 100).to_integral_value())


def item_rules_or_none() -> list[dict]:
    """The item rules for the Itemize preview; none when item_rules.csv is missing or can't be read
    (the page doesn't create it, and a mistake in it is reported under the import panel)."""
    try:
        return receipts.read_item_rules() if config.ITEM_RULES_PATH.exists() else []
    except (categorize.RulesError, config.CategoriesError):
        return []


def receipt_start(typed: list[dict]) -> tuple[pd.DataFrame, dict[str, float]]:
    """The receipt table's first rows (item name, quantity, price, category) and the tax, shipping and
    discount boxes' values, from the row's saved receipt, or one empty item."""
    items = [line for line in typed if line["kind"] == "item"]
    extras = {kind: sum(line["cents"] or 0 for line in typed if line["kind"] == kind) / 100 for kind in ("tax", "shipping", "discount")}
    rows = [{"name": line["name"], "quantity": line["quantity"] or 1, "price": (line["cents"] or 0) / 100,
             "category": line["category"] or None} for line in items]
    return pd.DataFrame(rows or [{"name": "", "quantity": 1, "price": None, "category": None}],
                        columns=["name", "quantity", "price", "category"]), extras


def receipt_items(edited: pd.DataFrame) -> list[dict]:
    """The receipt table's complete rows (a name and a price): name, quantity, price in cents and the
    category the user chose, if any."""
    items = []
    for line in edited.itertuples():
        if isinstance(line.name, str) and line.name.strip() and pd.notna(line.price):
            quantity = int(line.quantity) if pd.notna(line.quantity) and line.quantity >= 1 else 1
            chosen = line.category if isinstance(line.category, str) else ""
            items.append({"name": line.name.strip(), "quantity": quantity, "cents": to_cents(line.price), "category": chosen})
    return items


def receipt_form(row_id: str, where: str, row: dict, total: float, own: str | None, typed: list[dict], round_number: int) -> None:
    """Itemize from a receipt: items (name, quantity, price as spent, category) with tax, shipping and
    discount boxes; the spread lines are previewed, Rest is the row's amount less their total, and Save
    receipt is offered at zero. A category left empty is the item rule's, else the row's own."""
    start, extras = receipt_start(typed)
    suffix = f"{where}_{row_id}_{round_number}"
    names = [name for name in config.spending_names() if name != "uncategorized"]
    names += [line["category"] for line in typed if line["category"] and line["category"] not in names]
    edited = st.data_editor(start, num_rows="dynamic", hide_index=True, width="stretch", key=f"receipt_{suffix}", column_config={
        "name": st.column_config.TextColumn("Item name", required=True),
        "quantity": st.column_config.NumberColumn("Quantity", min_value=1, step=1, format="%d", width="small"),
        "price": st.column_config.NumberColumn("Price", format="$%.2f", min_value=0.0, width="small",
                                               help="What was spent on the item, before tax, shipping and discount."),
        "category": st.column_config.SelectboxColumn("Category", options=names,
                                                     help="Empty: the first item rule that matches the name, else the row's category."),
    })
    tax, shipping, discount = st.columns(3)
    boxes = {"tax": tax.number_input("Tax", min_value=0.0, step=0.01, format="%.2f", value=extras["tax"], key=f"receipt_tax_{suffix}"),
             "shipping": shipping.number_input("Shipping", min_value=0.0, step=0.01, format="%.2f", value=extras["shipping"],
                                               key=f"receipt_shipping_{suffix}"),
             "discount": discount.number_input("Discount", min_value=0.0, step=0.01, format="%.2f", value=extras["discount"],
                                               key=f"receipt_discount_{suffix}", help="Typed as a positive amount.")}
    cents = {kind: to_cents(value) for kind, value in boxes.items()}
    items = receipt_items(edited)
    spread_total = 0
    if items:
        try:
            spread = receipts.typed_lines(items, cents["tax"], cents["shipping"], cents["discount"])
        except (ValueError, receipts.ReceiptError):
            spread = []
        rules = item_rules_or_none()
        account = row.get("account")
        shown = []
        for item, line in zip(items, spread):
            chosen = item["category"] or receipts.item_category(
                {"name": item["name"], "cents": line["cents"], "account": account}, rules, own or "")[0]
            shown.append({"name": item["name"], "category": chosen or "", "amount": line["cents"] / 100, "memo": line["memo"]})
        spread_total = sum(line["cents"] for line in spread)
        if shown:
            st.dataframe(pd.DataFrame(shown), hide_index=True, width="stretch", height=35 * (min(len(shown), 12) + 1) + 3,
                         column_config={"name": st.column_config.TextColumn("Item"),
                                        "category": st.column_config.TextColumn("Category", width="small"),
                                        "amount": st.column_config.NumberColumn("Spent", format="$%.2f", width="small"),
                                        "memo": st.column_config.TextColumn("Memo", width="small")})
    rest = to_cents(total) - spread_total
    st.caption(f"Rest: {queries.money_cents(rest / 100)}"
               + (" — add an item with its price." if not items
                  else "" if rest == 0 else " — the items, tax and shipping less the discount must add up to the row to save."))
    upload = st.file_uploader("Attach the receipt", type=RECEIPT_FILE_TYPES, key=f"receipt_file_{suffix}",
                              help="A PDF or photo, kept with the row. It is stored and can be opened again, never read.")
    if st.button("Save receipt", disabled=rest != 0 or not items, key=f"save_receipt_{where}_{row_id}"):
        try:
            name = actions.save_attachment(row_id, upload.name, upload.getvalue()) if upload is not None else None
            actions.save_typed_receipt(
                row_id, [{"name": item["name"], "quantity": item["quantity"], "amount": f"{item['cents'] / 100:.2f}",
                          "category": item["category"]} for item in items],
                tax=f"{cents['tax'] / 100:.2f}", shipping=f"{cents['shipping'] / 100:.2f}",
                discount=f"{cents['discount'] / 100:.2f}", attachment=name)
        except (ValueError, receipts.ReceiptError, categorize.SplitsError, categorize.RulesError, config.CategoriesError) as error:
            st.error(queries.plain_markdown(error))
            return
        st.session_state["itemize_round"] = st.session_state.get("itemize_round", 0) + 1
        st.toast("Itemized from a receipt")
        st.rerun()


def attachment_offer(row_id: str, where: str, typed: list[dict]) -> None:
    """A button handing back the file attached to the row's receipt, when it is still in the receipts
    folder. The page only offers the bytes; it never reads, renders or prints them."""
    name = next((line["attachment"] for line in typed if line["attachment"]), "")
    path = config.RECEIPTS_DIR / name if name and receipts.safe_attachment_name(name) else None
    if path is not None and path.is_file():
        st.download_button("Open the attached receipt", data=path.read_bytes(), file_name=name,
                           key=f"receipt_open_{where}_{row_id}", help="The file kept with this row's receipt.")


def itemize_lines(edited: pd.DataFrame, total: float) -> tuple[list[dict], float]:
    """The Itemize table's complete lines (a category and an amount; the memo may be empty) as
    amounts spent, and what is left of the row's total once they are taken from it."""
    lines = [{"category": line.category, "amount": round(float(line.amount), 2) + 0.0, "memo": text_or_none(line.memo) or ""}
             for line in edited.itertuples() if isinstance(line.category, str) and pd.notna(line.amount)]
    return lines, queries.cents(total - sum(line["amount"] for line in lines))


def finish_itemize(row_id: str, lines: list[dict] | None, done: str) -> None:
    """Save an itemized row's split lines, or with None stop itemizing it (split and typed receipt
    both), and rerun, or say why not."""
    try:
        if lines is None:
            actions.stop_itemizing(row_id)
        else:
            actions.save_split(row_id, lines)
    except (categorize.SplitsError, receipts.ReceiptError, categorize.RulesError, config.CategoriesError) as error:
        st.error(queries.plain_markdown(error))
        return
    st.session_state["itemize_round"] = st.session_state.get("itemize_round", 0) + 1
    st.toast(done)
    st.rerun()


def static_table(key: str, frame: pd.DataFrame, headers: dict[str, str], figures: Collection[str]) -> None:
    """A plain table with the given columns, renamed to their headers, those in `figures` on the right
    (FIGURES_CSS, through the container's key: `key`, the table's own on the page, and their places). The budget
    tabs use these instead of interactive tables, which lay themselves out at zero width inside a hidden tab.
    Its cells are read as markdown, so names in them come through queries.plain_markdown."""
    places = "".join(f"-c{place}" for place, column in enumerate(headers, start=1) if column in figures)
    with st.container(key=f"table-{key}{places}-"):
        st.table(frame[list(headers)].rename(columns=headers), hide_index=True, border="horizontal")


# ---------------------------------------------------------------- net worth

DASH = "—"  # a figure the tab can't know yet
INDEX = "index:"  # the line's key among the accounts' keys, which hold no colon
INDEX_NAME = "All in S&P 500"


def estimate_runs(months: list[str], estimated: list[str]) -> list[tuple[int, int]]:
    """The positions (first, last) of each run of consecutive months that include an estimate."""
    runs: list[tuple[int, int]] = []
    for index, month in enumerate(months):
        if month not in estimated:
            continue
        if runs and runs[-1][1] == index - 1:
            runs[-1] = (runs[-1][0], index)
        else:
            runs.append((index, index))
    return runs


def spread_labels(values: list[float], gap: float) -> list[float]:
    """Heights for labels at `values`, nudged apart so no two sit closer than `gap`, in the
    values' own order."""
    order = sorted(range(len(values)), key=lambda index: values[index])
    placed = list(values)
    for before, index in zip(order, order[1:]):
        placed[index] = max(placed[index], placed[before] + gap)
    return placed


def net_worth_chart(by_account: pd.DataFrame, total: pd.Series, shown: list[str],
                    estimated: list[str] | None = None, today: date | None = None, index: pd.Series | None = None,
                    start_point: dict | None = None) -> go.Figure:
    """Net worth and each account over the months, as lines: net worth in gold, the accounts in
    cream, each named at its last point. Only the lines in `shown` are drawn ("total" for net
    worth, else account keys), and the dollar axis fits what is drawn. Months whose net worth
    includes an estimate sit in a shaded band labeled Estimated, with hollow net worth markers.
    With today given, the last point is today's (queries.today_balances) and is labeled Today. With
    start_point given (net_worth's), the lines begin there, on the history's first day. `index` is the
    net worth with every dollar in the S&P 500 fund (queries.index_line), dashed, drawn for INDEX."""
    estimated = estimated or []
    labels = [f"{queries.month_label(month)[:3]} {month[2:4]}" for month in total.index]
    if today:
        labels[-1] = "Today"
    if start_point:
        first = start_point["day"].isoformat()
        total = pd.concat([pd.Series({first: start_point["total"]}), total])
        by_account = pd.concat([pd.DataFrame(start_point["by_account"], index=[first], dtype=float), by_account])
        # "Dec '26", not "Dec 26", which beside a start on a day reads as one
        labels = ["Start", *(label if label == "Today" else f"{label[:3]} '{label[4:]}" for label in labels)]
    months = list(total.index)
    figure = go.Figure()
    for first, last in estimate_runs(months, estimated):
        figure.add_vrect(x0=first - 0.5, x1=last + 0.5, fillcolor=GRID, line_width=0, layer="below",
                         annotation_text="Estimated", annotation_position="top left", annotation_font={"size": 11})
    lines = [(key, config.ACCOUNTS[key]["name"], by_account[key], CREAM_MARK, 2)
             for key in by_account.columns if key in shown]
    if "total" in shown:
        lines.append(("total", "Net worth", total, GOLD_MARK, 3))
    if INDEX in shown and index is not None and len(index):  # over the gold line, which it starts on
        lines.append((INDEX, INDEX_NAME, index.reindex(months), CREAM_MARK, 2))
    ends = []
    for key, name, series, color, width in lines:
        hollow = key == "total"
        known_at = series.notna().tolist()
        # An account's line has no markers, except a point with no known month either side, which
        # a line alone can't draw.
        alone = [here and not (index and known_at[index - 1]) and not (index + 1 < len(months) and known_at[index + 1])
                 for index, here in enumerate(known_at)]
        figure.add_scatter(
            name=name, x=labels, y=series.values, mode="lines+markers", line={"color": color, "width": width, "dash": "dash" if key == INDEX else "solid"},
            marker={"size": 8 if hollow else [8 if point else 0 for point in alone], "color": color,
                    "symbol": ["circle-open" if month in estimated else "circle" for month in months]},
            customdata=[" (includes estimates)" if hollow and month in estimated else "" for month in months],
            hovertemplate=f"{name}: %{{y:$,.0f}}%{{customdata}}<extra></extra>")
        known = series.dropna()
        if len(known):
            ends.append((name, labels[months.index(known.index[-1])], float(known.iloc[-1])))
    from_zero = len(total) == 1 and config.NET_WORTH_START is not None
    if ends:
        heights = [value for _, _, value in ends]
        low, high = (min(0.0, *heights), max(0.0, *heights)) if from_zero else (min(heights), max(heights))
        span = (high - low) or abs(heights[0]) or 1.0
        for (name, x, _), y in zip(ends, spread_labels(heights, span * 0.06)):
            figure.add_annotation(x=x, y=y, text=name, showarrow=False, xanchor="left", xshift=8,
                                  font={"size": 12})
    figure.update_xaxes(showgrid=False)
    # A single point has no spread of its own: from zero, the axis doesn't repeat one figure on every tick.
    figure.update_yaxes(tickprefix="$", tickformat=",.0f", gridcolor=GRID, zerolinecolor=TAN, autorange=True,
                        rangemode="tozero" if from_zero else "normal")
    # No margin for the names on the right: the axis already ends far enough out to hold them.
    figure.update_layout(height=360, margin={"l": 0, "r": 0, "t": 30, "b": 0}, hovermode="x unified",
                         showlegend=False)
    return figure


def as_of_label(row: dict, month: str, today: date | None = None) -> str:
    """queries.as_of_label for a row of the accounts table; today when the table is today's."""
    return queries.as_of_label(row["kind"], row["as_of"], row["exact"], month, row["estimated"], end=today,
                               adjusted=row["adjusted"])


def when(month: str, today: date | None) -> str:
    """What the tab's figures are for: "end of October", or "today, Nov 28" for today's point."""
    return f"today, {today:%b} {today.day}" if today else f"end of {queries.month_label(month)}"


def optional_money(value: float | None) -> str:
    return DASH if value is None or pd.isna(value) else queries.signed_money(value)


def accounts_table(accounts: pd.DataFrame, month: str, today: date | None = None) -> None:
    """One row per account at the month end, with totals: balance, how it was known, the change
    since the month before, and for investment accounts money in and growth."""
    investment = accounts["kind"].isin(config.INVESTMENT_KINDS)
    growth, money_in = accounts.loc[investment, "growth"], accounts.loc[investment, "money_in"]
    shown = pd.DataFrame({
        "name": accounts["name"].map(queries.plain_markdown), "kind": accounts["kind"].map(KIND_LABELS),
        "balance": accounts["balance"].map(queries.money),
        "as_of": [as_of_label(row, month, today) for row in accounts.to_dict("records")],
        "change": accounts["change"].map(optional_money),
        "money_in": accounts["money_in"].map(optional_money), "growth": accounts["growth"].map(optional_money),
    })
    changes = accounts["change"].dropna()
    shown.loc[len(shown)] = {
        "name": "Total", "kind": "", "balance": queries.money(accounts["balance"].sum()), "as_of": "",
        "change": optional_money(changes.sum()) if len(changes) == len(accounts) else DASH,
        "money_in": optional_money(money_in.sum()) if len(money_in) and money_in.notna().all() else DASH,
        "growth": optional_money(growth.sum()) if len(growth) and growth.notna().all() else DASH,
    }
    static_table("accounts", shown, {"name": "Account", "kind": "Kind", "balance": "Balance", "as_of": "As of",
                                     "change": "Change", "money_in": "Money in", "growth": "Growth"},
                 figures=("balance", "change", "money_in", "growth"))


def record_balance_form() -> None:
    """Type a balance for one of your accounts, or for a new one: the Amex balance, a loan, an HSA
    held elsewhere. For a card or loan it asks what is owed. A save says what it stored and empties
    the amount, so it isn't offered for the next account; a new account stays picked, so a second
    Save can't add it again."""
    st.subheader("Record a balance")
    added = st.session_state.pop("balance_added", None)
    if added and st.session_state.get("balance_account") == "new":  # not over another account picked since
        st.session_state["balance_account"] = added
    saved = st.session_state.pop("balance_saved", None)
    if saved:
        st.session_state["balance_amount"] = None
        st.toast(queries.plain_markdown(saved))
    yours = actions.your_accounts()
    keys, labels = list(yours), account_labels(yours)
    choice = st.selectbox("Account", [*keys, "new"], key="balance_account",
                          format_func=lambda key: "A new account…" if key == "new" else labels[key])
    name, institution, cap = "", "", None
    kind = yours[choice]["kind"] if choice != "new" else None
    if choice == "new":
        name = st.text_input("New account's name", key="balance_name", placeholder="Student loan")
        kind = st.radio("It's", list(actions.KINDS), format_func=actions.KINDS.get, key="balance_kind")
        cap = limit_question(kind, name, "balance_cap")
        institution = st.text_input("Institution, as one short word", key="balance_institution", placeholder="nelnet")
    debt = kind in config.DEBT_KINDS
    as_of = st.date_input("As of", value=date.today(), max_value=date.today(), key="balance_date")
    amount = st.number_input("Owed" if debt else "Balance", min_value=0.0 if debt else None, step=100.0,
                             value=None, format="%.2f", key="balance_amount",
                             help="What the statement says you owe." if debt else "What the account holds.")
    ready = choice != "new" or bool(name.strip() and institution.strip())
    if st.button("Save", type="primary", key="balance_save", disabled=not ready):
        try:
            if amount is None:
                raise config.AccountsError("Type what is owed first." if debt else "Type the balance first.")
            if choice == "new":
                choice = st.session_state["balance_added"] = actions.add_account(name, kind, institution, cap=cap)
            actions.record_balance(choice, as_of, amount)
            st.session_state["balance_saved"] = (f"Saved: {config.ACCOUNTS[choice]['name']}, {queries.money_cents(amount)}"
                                                 f"{' owed' if debt else ''}, as of {as_of:%b} {as_of.day}, {as_of.year}.")
            st.rerun()
        except config.AccountsError as error:
            st.error(queries.plain_markdown(error))
    st.caption("A card or loan is recorded as what you owe. Bank of America's balance comes in with its export, and "
               "every Fidelity account's with a positions download (Portfolio → Positions → Download).")


def shares(quantity: float | None) -> str:
    """Shares to as many as four decimals, without trailing zeros: "10", "12.345"."""
    if quantity is None:
        return ""
    return f"{quantity:,.4f}".rstrip("0").rstrip(".")


def holdings_table(key: str, held: pd.DataFrame) -> None:
    """One account's holdings, largest first, then their total, which is what the reading said.
    Cost basis and gain total the holdings that have one, as the brokerage's own page does."""
    known = held["cost_basis"].notna()
    shown = pd.DataFrame({
        "symbol": held["symbol"].map(queries.plain_markdown), "description": held["description"].map(queries.plain_markdown),
        "shares": held["quantity"].map(shares),
        "price": held["price"].map(lambda price: "" if price is None else f"${price:,.2f}"),
        "value": held["value"].map(queries.money),
        "cost_basis": held["cost_basis"].map(lambda basis: "" if basis is None else queries.money(basis)),
        "gain": [optional_money(gain) if has_basis else "" for gain, has_basis in zip(held["gain"], known)],
    })
    shown.loc[len(shown)] = {
        "symbol": "Total", "description": "", "shares": "", "price": "",
        "value": queries.money(queries.cents(held["value"].sum())),
        "cost_basis": queries.money(queries.cents(held.loc[known, "cost_basis"].sum())) if known.any() else "",
        "gain": optional_money(queries.cents(held.loc[known, "gain"].sum())) if known.any() else "",
    }
    static_table(f"holdings-{key}", shown, {"symbol": "Symbol", "description": "Description", "shares": "Shares",
                                            "price": "Price", "value": "Value", "cost_basis": "Cost basis", "gain": "Gain"},
                 figures=("shares", "price", "value", "cost_basis", "gain"))


def holdings_section(accounts: pd.DataFrame, month: str, today: date | None = None) -> None:
    """What each investment account held at the month end, one expander per account titled with
    the balance and as-of label the accounts table shows. Its holdings add up to that balance, or
    a line under them names the money that came in (or went out) between their day and the month
    end: a balance read after the month end is from before that money, and one read earlier counts it."""
    held = queries.holdings(accounts)
    if held.empty:
        return
    st.subheader(f"Holdings, {when(month, today)}")
    for row in accounts.to_dict("records"):
        own = held[held["key"] == row["key"]]
        if own.empty:
            continue
        with st.expander(f"{queries.plain_markdown(row['name'])} · {queries.money(row['balance'])} · {as_of_label(row, month, today)}"):
            holdings_table(row["key"], own.reset_index(drop=True))
            if row["adjusted"]:
                more = queries.cents(own["value"].sum() - row["balance"])  # than the balance above
                if row["as_of"] > (today or queries.month_end(month)):
                    moved = "came in" if more > 0 else "went out"
                    told = f"{moved} after the {when(month, today)}; the balance above is from before that."
                else:
                    moved = "went out" if more > 0 else "came in"
                    until = when(month, today) if today else f"the {when(month, today)}"
                    told = f"{moved} after that, by {until}; the balance above counts it."
                st.caption(queries.plain_markdown(
                    f"What the account held on {row['as_of']:%b} {row['as_of'].day}. {queries.money(abs(more))} {told}"))
    st.caption("Each account's holdings come with the reading its balance is (a positions download, or a brokerage's "
               "OFX file), so they add up to its balance above, but for money that moved between the reading and the day "
               "the balance is for. Gain is value less cost basis, for the holdings that have one; OFX carries no "
               "cost basis.")


def history_start_control(worth: dict) -> None:
    """Where the net worth history starts (config.NET_WORTH_START): a day to start it on, suggested
    as the newest positions download's, and a way to show everything again. Closed until asked for."""
    start = config.NET_WORTH_START
    if not actions.your_accounts() or (start is None and not worth["months"]):
        return
    with st.expander(f"History starts on {statements.day_words(start)}" if start else "Start the history on a later day"):
        today = date.today()
        day = st.date_input("Start the history on", value=min(start or queries.newest_positions_day() or today, today),
                            max_value=today, key="history_start")
        buttons = st.container(horizontal=True)
        chosen = None
        if buttons.button("Save", key="history_save"):
            chosen = (day,)
        if start and buttons.button("Show everything again", key="history_clear"):
            chosen = (None,)
        st.caption("This tab and the balance sheet then show nothing from before that day. Nothing is deleted, and "
                   "spending and imports are not changed.")
        if chosen:
            try:
                actions.save_net_worth_start(*chosen)
                st.rerun()
            except config.AccountsError as error:
                st.error(queries.plain_markdown(error))


def index_note(worth: dict, index: float, prices: dict[date, float]) -> None:
    """Under the chart: the S&P 500 line's last figure, beside the real one when both are from the same day's market,
    what the line pretends, and how far the prices go."""
    day = worth["today"] or queries.month_end(worth["latest"])

    def last_price(until: date) -> date:
        return max((known for known in prices if known <= until), default=min(prices))

    priced, accounts = last_price(day), worth["accounts"]
    invested = accounts[accounts["kind"].isin(config.INVESTMENT_KINDS) & (accounts["balance"] != 0)]
    other_day = [as_of for as_of in invested["as_of"] if last_price(as_of) != priced]
    gap = round(index - worth["total"][worth["latest"]])
    stopped = (day - priced).days > 5  # longer than any weekend with a holiday
    if stopped:
        compared = "."
    elif other_day:
        compared = (f". Your investment accounts are from {min(other_day):%b} {min(other_day).day} and the fund's price from "
                    f"{priced:%b} {priced.day}, so the two can't be compared"
                    f"{' until a newer upload' if min(other_day) < priced else ''}.")
    elif gap:
        compared = f", {queries.money(abs(gap))} {'more' if gap > 0 else 'less'} than you have."
    else:
        compared = ", the same as you have."
    st.caption(queries.plain_markdown(
        f"{INDEX_NAME}, {when(worth['latest'], worth['today'])}: {queries.money(index)}{compared} As if every dollar in your "
        f"accounts had been in FXAIX, Fidelity's S&P 500 fund, since {statements.day_words(config.NET_WORTH_START)}: money "
        f"coming in is put in the day it arrives and taken out when you spend it, dividends are reinvested, and cards and "
        f"loans stay as they are. Prices from Yahoo Finance to {priced:%b} {priced.day}"
        + ("; it has given none since, so the line stands still." if stopped else ".")))


def net_worth_page() -> None:
    """The Net worth tab: the latest month end's net worth and how it changed, the lines over the
    months with a pill to show or hide each, each account's balance, the form for typing one, and
    what each investment account held."""
    worth = queries.net_worth()
    if not worth["months"] and config.NET_WORTH_START and not queries.readings().empty:
        empty(f"The history starts on {statements.day_words(config.NET_WORTH_START)}, and there is no balance from "
              "then yet.")
    elif not worth["months"]:
        empty("No balances yet. Import a Fidelity positions download or a Bank of America export from the "
              "sidebar, or record a balance below.")
    else:
        latest = worth["latest"]
        head, you, market = st.columns([2, 1, 1])
        delta = None
        if worth["change"] is not None:
            delta = f"{queries.signed_money(worth['change'])} since {queries.month_label(worth['previous'])[:3]}"
        head.metric(f"Net worth, {when(latest, worth['today'])}", queries.money(worth["total"][latest]), delta=delta)
        if worth.get("first_counted"):
            head.caption(queries.plain_markdown(f"Of that change, {queries.signed_money(worth['first_counted'])} is accounts "
                                                "counted for the first time."))
        if worth["market"] is not None:
            you.metric("You", queries.signed_money(worth["you"]),
                       help="The change that wasn't the market: money saved, spent and paid down.")
            market.metric("Market", queries.signed_money(worth["market"]),
                          help="The investment accounts' growth, beyond what was put into them.")
        index = pd.Series(dtype=float)
        if config.NET_WORTH_START:
            prices = fund_prices.prices(config.NET_WORTH_START)
            index = queries.index_line(worth, prices)
        lines = ["total", *([INDEX] if len(index) else []), *worth["by_account"].columns]
        labels = account_labels(config.ACCOUNTS)
        shown = st.pills("Lines", lines, selection_mode="multi", default=lines, key=f"net_worth_lines_{'_'.join(lines)}",
                         format_func=lambda key: {"total": "Net worth", INDEX: INDEX_NAME}.get(key)
                         or queries.plain_markdown(labels[key]),
                         label_visibility="collapsed")
        if shown:
            st.plotly_chart(net_worth_chart(worth["by_account"], worth["total"], shown, worth["estimated"], worth["today"],
                                            index, worth["start_point"]),
                            width="stretch", config=CHART_CONFIG, key="net_worth")
        else:
            st.caption("Pick a line above to draw it.")
        if len(index) and INDEX in shown:
            index_note(worth, float(index.iloc[-1]), prices)
        elif config.NET_WORTH_START and not prices:
            st.caption(f"No {INDEX_NAME} line right now: Yahoo Finance gave no prices. The page tries again in an hour.")
    history_start_control(worth)
    table, form = st.columns([2, 1], gap="large")
    with table:
        if worth["months"]:
            st.subheader(f"Accounts, {when(worth['latest'], worth['today'])}")
            accounts_table(worth["accounts"], worth["latest"], worth["today"])
            st.caption("Change, money in and growth are since the month before. An investment balance read before the "
                       "month ended adds the money put in since, and one read after it leaves that out. An "
                       "investment account's growth is its change minus the money put in, and shows only between two "
                       "real readings. Before an account's first reading its balance is estimated: that reading less "
                       "the money put in since, as if the market stood still.")
            if missing := worth.get("without_balance"):
                names = ", ".join(queries.plain_markdown(labels[key]) for key in missing)
                st.caption(f"Not counted yet: {names}. Record a balance for {'it' if len(missing) == 1 else 'each'}.")
            if worth["before_start"]:
                rows_now = worth["accounts"].set_index("key")
                carried = ", ".join(f"{queries.plain_markdown(rows_now.loc[key, 'name'])} "
                                    f"({rows_now.loc[key, 'as_of']:%b} {rows_now.loc[key, 'as_of'].day})"
                                    for key in worth["before_start"])
                st.caption(f"Still counted with a value from before the history starts: {carried}. If one was already "
                           f"empty on {statements.day_words(config.NET_WORTH_START)}, record a balance of 0 for it "
                           "with that date.")
    with form:
        record_balance_form()
    if worth["months"]:
        holdings_section(worth["accounts"], worth["latest"], worth["today"])


def money_table(frame: pd.DataFrame, label: str) -> None:
    """A summary table of label, monthly, annual and share of gross, formatted as the spreadsheet does."""
    shown = frame.assign(label=frame["label"].map(queries.plain_markdown), monthly=frame["monthly"].map(dollars), annual=frame["annual"].map(dollars),
                         share=frame["share"].map(lambda share: f"{share:z.1%}"))
    static_table(label.lower().replace(" ", "-"), shown, {"label": label, "monthly": "Monthly", "annual": "Annual", "share": "% gross"},
                 figures=("monthly", "annual", "share"))


def rows(pairs: list[tuple[str, str]]) -> pd.DataFrame:
    """A two-column table of labels and already-formatted values."""
    return pd.DataFrame([{"label": label, "value": shown} for label, shown in pairs])


def dollars(amount: float) -> str:
    """Dollars and cents, as the spreadsheet shows them: "$1,234.56", "-$500.00"."""
    return queries.money_cents(amount)


def percent(rate: float) -> str:
    """A rate or share as typed, to as many as four decimals: "6%", "4.5%", "4.125%"."""
    return f"{rate * 100:.4f}".rstrip("0").rstrip(".") + "%"


def read_budget() -> tuple[dict | None, bool]:
    """The live budget, or the example when there is none yet (second value True)."""
    path = budget.budget_path()
    example = not path.exists()
    try:
        return budget.load(budget.BUDGET_EXAMPLE if example else path), example
    except budget.BudgetError as error:
        st.error(queries.plain_markdown(error))
        return None, example


def under_or_over(difference: float) -> str:
    """Budget minus spent in words, so the state never rests on color: "$80 under", "$120 over"."""
    if round(difference) < 0:
        return f"{queries.money(-difference)} over"
    return f"{queries.money(difference)} under" if round(difference) > 0 else "on budget"


def comparison_page(plan: dict, example: bool) -> None:
    """The Budget vs actual tab: each spending category's monthly budget against what was spent, for
    one month and for the year so far."""
    if example:
        empty("Fill in your budget first (Edit on the Budget tab, or `uv run budget.py --interview`); comparing "
              "your spending with the made-up example would mean nothing.")
        return
    available = queries.months()
    if not available:
        empty("No spending yet. Import your bank exports from the sidebar.")
        return
    choices = list(reversed(available))
    pick, summary_month, summary_year = st.columns([1, 2, 2], vertical_alignment="bottom")
    month = pick.selectbox("Month", choices, index=choices.index(queries.default_month()),
                           format_func=queries.month_label, key="compare_month")
    frame, first = queries.budget_vs_actual(plan, month)
    total = frame.iloc[-1]
    span = queries.month_label(month)[:3] if first == month else (
        f"{queries.month_label(first)[:3]}–{queries.month_label(month)[:3]}")
    summary_month.metric(f"{queries.month_label(month)}, against budget", under_or_over(total["difference"]))
    summary_year.metric(f"{span} {month[:4]}, against budget", under_or_over(total["ytd_difference"]))

    shown = frame.assign(
        category=[queries.plain_markdown(category_label(name)) for name in frame["category"]],
        lines=frame["lines"].map(queries.plain_markdown),
        budget=frame["budget"].map(queries.money), spent=frame["spent"].map(queries.money),
        difference=frame["difference"].map(under_or_over),
        ytd_budget=frame["ytd_budget"].map(queries.money), ytd_spent=frame["ytd_spent"].map(queries.money),
        ytd_difference=frame["ytd_difference"].map(under_or_over),
    )
    short_month = queries.month_label(month)[:3]
    static_table("compared", shown, {
        "category": "Category", "budget": "Monthly budget", "spent": f"Spent in {short_month}",
        "difference": f"{short_month}, under or over", "ytd_budget": "Budget, year to date",
        "ytd_spent": "Spent, year to date", "ytd_difference": "Year to date, under or over", "lines": "Budget lines",
    }, figures=("budget", "spent", "difference", "ytd_budget", "ytd_spent", "ytd_difference"))
    st.caption(f"Year to date is {span} {month[:4]}: it starts in {queries.month_label(first)}, the first month with data this year. Spending "
               "is net, so refunds count against it. Each category's budget is the sum of the budget lines beside "
               "it; change which line counts where with Edit on the Budget tab (Compared with)."
               + (" Each month's budget includes its adjustments." if budget.adjustments_of(plan) else ""))
    left_out = budget.uncompared_lines(plan)
    if left_out:
        st.caption(f"Not compared with any category: {queries.plain_markdown(', '.join(left_out))}.")


def category_label(name: str) -> str:
    """A category as a table shows it: capitalized, and a subcategory indented under its parent
    ("utilities/electric" as "    Electric")."""
    if name == "Total":
        return name
    top, _, child = name.partition(config.SUB)
    return f"{INDENT}{child.capitalize()}" if child else top.capitalize()


def edit_switch(key: str) -> bool:
    """A tab's Edit switch. A save turns it off again, before it is drawn, and says what it did."""
    done = st.session_state.pop(f"{key}_done", None)
    if done:
        st.session_state[key] = False
        st.toast(queries.plain_markdown(done))
    return st.toggle("Edit", key=key)


def finish_edit(key: str, done: str) -> None:
    """Close an editor after Save: rerun with its switch off, so every tab reads the saved file."""
    st.session_state[f"{key}_done"] = done
    st.rerun()


BUDGET_SECTIONS = ["Lines", "Groups", "Adjustments", "Classes"]
NO_LINE_USES_IT = " (no line uses it)"
NOT_COUNTED = "not counted: no line takes it"


def whole_dollars(amount: float) -> str:
    """Whole dollars for the Month by month table: "$1,234", "-$500"."""
    rounded = round(amount)
    return f"-${-rounded:,}" if rounded < 0 else f"${rounded:,}"


def saved_message(edit: dict, written: bool) -> str:
    """What a save says: "Saved to budget.toml." and anything that went with it, or "Nothing changed."."""
    return " ".join(["Saved to budget.toml.", *edit["notes"]]) if written else "Nothing changed."


def budget_shown(plan: dict) -> tuple[dict, list[str]]:
    """All that the Edit tables are drawn from: the budget, and the categories a line can name."""
    return plan, config.spending_names()


def save_budget_edit(make_edit, plan: dict) -> None:
    """Build an edit from the section's tables and write it in one checked save. A refusal names the
    item and leaves the section open; a save turns Edit off and says what it did. A budget or a list of
    categories that changed since the tables were drawn (another tab, a hand edit) draws them anew, without
    what was typed here, so that is refused, never taken for "Nothing changed"."""
    try:
        if st.session_state.get("edit_budget_shown", budget_shown(plan)) != budget_shown(plan):
            raise budget.BudgetError("The budget or its categories changed after the page showed this table, so nothing "
                                     "was saved. The table shows them as they are now: make the change again.")
        edit = make_edit()
        written = actions.save_budget(edit, plan)
    except budget.BudgetError as error:
        st.error(queries.plain_markdown(error))
        return
    st.session_state["edit_budget_section_saved"] = st.session_state.get("edit_budget_section")  # the radio is gone once Edit is off
    finish_edit("edit_lines", saved_message(edit, written))


def table_height(rows: int, spare: int = 4) -> int:
    """A data editor tall enough for every row and room for a few new ones, so it never scrolls under a click."""
    return 35 * (rows + spare) + 3


def lines_editor(plan: dict) -> None:
    """The Lines section: one group's lines in a table (reorder with No., move with Group, remove with
    a tick), with new rows joining the group. Calculated lines take their amounts from Assumptions & taxes."""
    group = st.selectbox("Group", budget.group_names(plan), key="edit_lines_group")
    st.caption("A new row joins this group at its end. Calculated lines have no amount to type here: theirs come "
               "from Assumptions & taxes. To copy a calculated amount into a typed line, change its Source to "
               "Typed and type what Now shows.")
    shown = pd.DataFrame(budget.line_editor_rows(plan, group))
    names = budget.class_names(plan)
    with st.form("lines_form", border=False):
        # No column is marked required: Streamlit would quietly drop a new row missing one, where
        # budget.edited_group_lines names it. Monthly has no minimum either: the cell would strip a
        # typed minus sign and save the positive amount, where edited_group_lines refuses it.
        edited = st.data_editor(
            shown, key=f"edit_lines_table_{group}", num_rows="add", hide_index=True, width="stretch",
            height=table_height(len(shown)), placeholder="", disabled=["now"], column_config={
                "no": st.column_config.NumberColumn("No.", format="%d", min_value=1, step=1),
                "item": st.column_config.TextColumn("Line item"),
                "group": st.column_config.SelectboxColumn("Group", options=budget.group_names(plan), default=group),
                "class": st.column_config.SelectboxColumn(
                    "Class", options=names, default="Discretionary" if "Discretionary" in names else names[0]),
                "source": st.column_config.SelectboxColumn("Source", options=[budget.TYPED, *budget.CALCULATED],
                                                           default=budget.TYPED),
                "now": st.column_config.NumberColumn("Now", format="dollar"),
                "monthly": st.column_config.NumberColumn("Monthly", format="dollar"),
                "covers": st.column_config.SelectboxColumn("Covers", options=[line["item"] for line in plan["line"] if "monthly" in line]),
                "category": st.column_config.SelectboxColumn("Compared with", options=config.spending_names()),
                "saving": st.column_config.CheckboxColumn("Saving", default=False),
                "note": st.column_config.TextColumn("Notes"),
                "remove": st.column_config.CheckboxColumn("Remove", default=False),
                "at": None,
            })
        saved = st.form_submit_button("Save", type="primary", key="save_lines")
    if saved:
        save_budget_edit(lambda: budget.edited_group_lines(plan, group, edited.to_dict("records")), plan)


def groups_editor(plan: dict) -> None:
    """The Groups section: rename, reorder or remove whole groups, add a group with its first line,
    and add back what the starter set has and the file doesn't."""
    names = budget.class_names(plan)
    shown = pd.DataFrame(budget.group_rows(plan))
    version = zlib.crc32(shown.to_csv().encode())  # a table of fixed rows keeps edits by row number: never on other groups
    starter = [entry["label"] for entry in budget.starter_missing(plan)]
    st.caption("A group exists while it has lines. Renaming one renames it on every line in it.")
    with st.form("groups_form", border=False):
        edited = st.data_editor(
            shown, key=f"edit_groups_table_{version}", num_rows="fixed", hide_index=True, width="stretch",
            height=table_height(len(shown), 1), disabled=["lines"], column_config={
                "no": st.column_config.NumberColumn("No.", format="%d", min_value=1, step=1),
                "group": st.column_config.TextColumn("Group"),
                "lines": st.column_config.NumberColumn("Lines", format="%d"),
                "remove": st.column_config.CheckboxColumn("Remove", default=False),
                "was": None,
            })
        delete = st.checkbox("Delete the lines of removed groups", key="delete_group_lines",
                             help="Removing a group removes its lines, and their adjustments.")
        st.subheader("Add a group")
        name, item, kind, amount = st.columns(4)
        new_name = name.text_input("Group name", key="new_group_name")
        new_item = item.text_input("First line item", key="new_group_item")
        new_class = kind.selectbox("Class", names, index=names.index("Discretionary") if "Discretionary" in names else 0,
                                   key="new_group_class")
        new_amount = amount.number_input("Monthly ($)", min_value=0.0, value=None, format="%.2f", key="new_group_monthly")
        back = st.multiselect("Add back from the starter set", starter, key="add_back_starter",
                              placeholder="Nothing is missing" if not starter else "Choose what to add back",
                              help="Lines come back at $0, in the example's group and class.")
        saved = st.form_submit_button("Save", type="primary", key="save_groups")
    if saved:
        new_group = ({"group": new_name, "item": new_item, "class": new_class, "monthly": new_amount}
                     if new_name.strip() or new_item.strip() else None)
        save_budget_edit(lambda: budget.edited_groups(plan, edited.to_dict("records"), delete, new_group, back), plan)


ADJUSTMENT_COLUMNS_NARROW = ["line", "year", "months", "change", "amount"]  # what fits a 390 px phone; the rest sit behind the switch


def phone_browser() -> bool:
    """Whether this request comes from a phone's browser, by its User-Agent: the page can't read the width."""
    try:
        return "Mobile" in ((st.context.headers or {}).get("User-Agent") or "")
    except Exception:  # no request to read (a bare script run)
        return False


def adjustments_editor(plan: dict) -> None:
    """The Adjustments section: every adjustment in one table, taking added rows. A blank Year is every year."""
    typed = [line["item"] for line in plan["line"] if "monthly" in line]
    columns = ["line", "year", "months", "change", "amount", "funding", "note", "remove", "at"]
    shown = pd.DataFrame(budget.adjustment_rows(plan), columns=columns)
    shown = shown.astype({"year": float, "amount": float, "remove": bool, "at": float})
    st.caption("An adjustment changes a typed line's amount in some months. Leave Year blank for every year. From "
               "surplus: that month's surplus absorbs the change. Keep the year's total: the line's other months "
               "in that year pay for it. The saved result shows in Month by month on the Budget tab. Flip Show every column before "
               "typing: it reloads the table.")
    # Eight columns scroll sideways at 390 px: a phone starts with the five that say what changes, and
    # one switch brings back Funding, Note and Remove (the table keeps their values either way). The
    # switch sits outside the form and reruns the page, so the caption asks for it before any typing.
    st.session_state.setdefault("adjustments_all_columns", not phone_browser())
    every_column = st.toggle("Show every column", key="adjustments_all_columns")
    with st.form("adjustments_form", border=False):
        edited = st.data_editor(
            shown, key="edit_adjustments_table", num_rows="add", hide_index=True, width="stretch",
            height=table_height(len(shown)), placeholder="",
            column_order=None if every_column else ADJUSTMENT_COLUMNS_NARROW, column_config={
                "line": st.column_config.SelectboxColumn("Line", options=typed),
                "year": st.column_config.NumberColumn("Year", format="%d", min_value=2000, max_value=2100, step=1,
                                                      width="small"),
                "months": st.column_config.MultiselectColumn("Months", options=budget.MONTH_NAMES),
                "change": st.column_config.SelectboxColumn("Change", options=list(budget.CHANGES), default="Set to $",
                                                           width="small"),
                "amount": st.column_config.NumberColumn("Amount", width="small"),
                "funding": st.column_config.SelectboxColumn("Funding", options=list(budget.FUNDING_LABELS),
                                                            default="From surplus"),
                "note": st.column_config.TextColumn("Note"),
                "remove": st.column_config.CheckboxColumn("Remove", default=False),
                "at": None,
            })
        saved = st.form_submit_button("Save", type="primary", key="save_adjustments")
    if saved:
        rows = [{**row, "months": list(row["months"]) if isinstance(row["months"], (list, tuple, np.ndarray)) else row["months"]}
                for row in edited.to_dict("records")]
        save_budget_edit(lambda: budget.edited_adjustments(plan, rows), plan)


def classes_editor(plan: dict) -> None:
    """The Classes section: the order of the summary's rows, a rename, new classes, and Necessary or
    Discretionary back when they were dropped. Surplus stays."""
    shown = pd.DataFrame(budget.class_rows(plan))
    lost = budget.missing_classes(plan)
    st.caption("Every line has a class. The summary by class lists them in this order. Surplus can't be renamed or removed.")
    with st.form("classes_form", border=False):
        edited = st.data_editor(
            shown, key="edit_classes_table", num_rows="add", hide_index=True, width="stretch",
            height=table_height(len(shown), 2), placeholder="", disabled=["lines"], column_config={
                "no": st.column_config.NumberColumn("No.", format="%d", min_value=1, step=1),
                "class": st.column_config.TextColumn("Class"),
                "lines": st.column_config.NumberColumn("Lines", format="%d"),
                "remove": st.column_config.CheckboxColumn("Remove", default=False),
                "was": None,
            })
        back = st.multiselect("Add back", lost, key="restore_classes") if lost else []
        saved = st.form_submit_button("Save", type="primary", key="save_classes")
    if saved:
        save_budget_edit(lambda: budget.edited_classes(plan, edited.to_dict("records"), back), plan)


def budget_editor(plan: dict) -> None:
    """The Edit view: a choice of section, and only the chosen one drawn, so no editor sits in a hidden tab."""
    saved = st.session_state.get("edit_budget_section_saved")
    if "edit_budget_section" not in st.session_state and saved in BUDGET_SECTIONS:
        st.session_state["edit_budget_section"] = saved  # Edit comes back to the section last saved from
    section = st.radio("Section", BUDGET_SECTIONS, horizontal=True, key="edit_budget_section",
                       label_visibility="collapsed")
    st.caption("Each section saves on its own. Changing section or group, or turning Edit off, drops edits you "
               "haven't saved.")
    with st.container(key=f"section-{BUDGET_SECTIONS.index(section)}"):  # slides in (SLIDES)
        {"Lines": lines_editor, "Groups": groups_editor, "Adjustments": adjustments_editor,
         "Classes": classes_editor}[section](plan)
    st.session_state["edit_budget_shown"] = budget_shown(plan)  # as the next edits are typed


def year_picker(plan: dict) -> int | None:
    """The Budget tab's Year, when the file has adjustments: this year, next year and any year one names."""
    if not budget.adjustments_of(plan):
        return None
    this_year = date.today().year
    years = budget.budget_years(plan, this_year)
    return st.selectbox("Year", years, index=years.index(this_year), key="budget_year")


def over_budget_banners(plan: dict, lines: pd.DataFrame) -> None:
    """The usual month over budget, today's message; and with adjustments, every month of every year
    the picker offers, whichever year is picked."""
    surplus = budget.surplus_monthly(plan, lines)
    if round(surplus, 2) < 0:
        st.error(f"Over budget: the lines add up to {queries.money_cents(-surplus)} a month more than gross pay.",
                 icon=":material/error:")
    over = budget.over_budget_months(plan, budget.budget_years(plan, date.today().year))
    if over:
        st.error(queries.plain_markdown(budget.over_budget_text(over)), icon=":material/error:")


def month_by_month(plan: dict, year: int) -> None:
    """The Month by month table: each line an adjustment touches in the year, then Surplus and Total
    allocated, Jan to Dec and the year, in whole dollars. A month an adjustment decides is marked " *"."""
    st.subheader("Month by month")
    lines = budget.line_items(plan)
    amounts = budget.month_amounts(plan, year)
    marked = budget.adjusted_months(plan, year)
    touched = budget.touched_lines(plan, year)
    surplus = pd.Series([line.get("from") == "surplus" for line in plan["line"]]).to_numpy()  # the surplus line, by source
    if not any(flag and not is_surplus for flag, is_surplus in zip(touched, surplus)):
        st.caption(f"No adjustment changes a line in {year}.")
        return
    shown = []

    def add(label: str, months: pd.Series, marks: set[int] = frozenset()) -> None:
        """One row: the label, each month's whole dollars (marked), and the year's total."""
        row = {"item": label, "year": whole_dollars(math.fsum(months))}
        row.update({f"m{month}": whole_dollars(months[month]) + (" *" if month in marks else "") for month in range(1, 13)})
        shown.append(row)

    for position, item in enumerate(lines["item"]):
        if touched[position] and not surplus[position]:
            add(queries.plain_markdown(item), amounts.iloc[position], marked.get(item, set()))
    add("Surplus", amounts[surplus].sum())
    add("Total allocated", amounts.sum())
    headers = {"item": "Line item", **{f"m{month}": name for month, name in enumerate(budget.MONTH_ABBR, start=1)},
               "year": f"{year}"}
    static_table("months", pd.DataFrame(shown), headers, figures=headers.keys() - {"item"})
    st.caption(f"{year}, in whole dollars. * An adjustment decides that month. Where an adjustment keeps the "
               "year's total, the line's other months are lowered to pay for it, and they are not marked.")


def budget_page(plan: dict, example: bool) -> None:
    """The Budget tab: the spreadsheet's summary by class, summary by group and every line, and with
    adjustments a Year picker and the month-by-month table. Edit opens the four sections."""
    if example:
        st.warning(f"Showing the made-up example. Copy budget.example.toml to {queries.plain_markdown(budget.budget_path())} "
                   "and fill in your amounts to see your own budget, or Edit it here: saving starts yours.")
    if edit_switch("edit_lines"):
        budget_editor(plan)
        return
    st.session_state.pop("edit_budget_shown", None)
    year = year_picker(plan)
    lines = budget.line_items(plan, year)
    gross = plan["income"]["salary"] / 12
    split, pay = budget.summary_by_class(plan, lines)
    over_budget_banners(plan, lines)
    st.caption("Every dollar of gross pay is assigned to a line; whatever is left is surplus for the taxable "
               "brokerage. Calculated lines (taxes, payroll savings, the premium and the commuter benefit) "
               "come from the Assumptions & taxes tab."
               + (f" Monthly is the usual month; Annual is {year}'s, with its adjustments, and the taxes "
                  "and limits as they are on that tab now." if year else ""))
    by_class, by_group = st.columns(2, gap="large")
    with by_class:
        st.subheader("Summary by class")
        money_table(split, "Class")
        money_table(pay, "Pay and saving")
    with by_group:
        st.subheader("Summary by group")
        money_table(budget.summary_by_group(lines, gross), "Group")
    st.subheader("Line items")
    shown = lines.assign(**{column: lines[column].map(queries.plain_markdown) for column in ("group", "item", "class", "note")},
                         monthly=lines["monthly"].map(dollars), annual=lines["annual"].map(dollars),
                         share=lines["share"].map(lambda share: f"{share:z.1%}"),
                         calculated=lines["calculated"].map(lambda calculated: "calculated" if calculated else ""))
    static_table("lines", shown, {"group": "Group", "item": "Line item", "class": "Class", "monthly": "Monthly",
                                  "annual": "Annual", "share": "% gross", "calculated": "Source", "note": "Notes"},
                 figures=("monthly", "annual", "share"))
    if year:
        month_by_month(plan, year)


def assumptions_editor(plan: dict) -> None:
    """The Assumptions & taxes tab's inputs, brackets and pay schedule as a form. Save writes what
    changed into budget.toml and accounts.toml, and every tab reads them on the rerun. Changed means
    against what the form showed when it was opened: its boxes keep those values, so against the file
    as it is now they would undo what another browser tab saved since."""
    year = date.today().year
    caps = config.CAPS.get(year, {})
    yours = bool(actions.your_accounts())
    answers: dict[tuple[str, str], float] = {}
    unused = budget.unused_inputs(plan)
    if "edit_income_salary" not in st.session_state or "edit_assumptions_shown" not in st.session_state:
        st.session_state["edit_assumptions_shown"] = plan, dict(config.CONTRIBUTIONS_PER_YEAR), set(config.PLANNED_CAPS)
    shown, *shown_schedule = st.session_state["edit_assumptions_shown"]
    shown_brackets = shown["tax"]["federal_brackets"]  # not the file's: new rows would empty the table of what is typed
    with st.form("assumptions_form", border=False):
        inputs, parameters = st.columns(2, gap="large")
        heading = None
        for section, key, question, kind in budget.QUESTIONS:
            column = parameters if section == "tax" else inputs
            if section != heading:
                column.subheader(INPUT_HEADINGS[section])
                heading = section
            percent = kind == "percent"
            cap = caps.get(CAP_INPUTS.get((section, key), ""))
            answers[section, key] = column.number_input(
                f"{question} ({'%' if percent else '$'})" + (NO_LINE_USES_IT if (section, key) in unused else ""),
                min_value=0.0, format="%.2f",
                max_value=100.0 if (section, key) in budget.FRACTIONS else None,
                value=float(plan[section][key]) * (100 if percent else 1),
                step=0.01 if percent else 1.0 if key.endswith("monthly") else 100.0,
                help=f"The IRS limit for {year} is {queries.money(cap)}." if cap else None, key=f"edit_{section}_{key}")
        parameters.subheader("Federal brackets (single)" + (NO_LINE_USES_IT if ("tax", "federal_brackets") in unused else ""))
        brackets = parameters.data_editor(
            pd.DataFrame([{"over": float(over), "rate": rate * 100} for over, rate in shown_brackets]),
            key="edit_brackets", num_rows="dynamic", hide_index=True, width="stretch", column_config={
                "over": st.column_config.NumberColumn("Taxable income over", min_value=0, format="dollar", width="medium"),
                "rate": st.column_config.NumberColumn("Rate (%)", min_value=0, max_value=100, format="%.2f", width="small"),
            })
        inputs.subheader("Pay schedule")
        per_year = {cap: int(inputs.number_input(
            f"{label} contributions a year", min_value=1, value=int(config.CONTRIBUTIONS_PER_YEAR[cap]),
            max_value=max(52, int(config.CONTRIBUTIONS_PER_YEAR[cap]), int(shown_schedule[0][cap])),
            disabled=not yours, help="26 if you're paid every two weeks, 24 twice a month, 12 monthly.",
            key=f"edit_per_year_{cap}")) for cap, label in queries.CAP_LABELS.items()}
        planned = inputs.multiselect(
            "Assumed maxed, with no export to measure yet", list(queries.CAP_LABELS), default=sorted(config.PLANNED_CAPS),
            format_func=queries.CAP_LABELS.get, disabled=not yours, key="edit_planned")
        if not yours:
            inputs.caption("The pay schedule is kept with your accounts, which start when the page learns your first file.")
        saved = st.form_submit_button("Save", type="primary", key="save_assumptions")
    if not saved:
        return
    written = []
    try:
        changes = budget.changed_inputs(shown, budget.typed_inputs(answers, list(zip(brackets["over"], brackets["rate"]))))
        if "federal_brackets" in changes.get("tax", {}) and plan["tax"]["federal_brackets"] != shown_brackets:
            raise budget.BudgetError("The federal brackets changed after the page showed them, so nothing was saved. "
                                     "Turn Edit off and on to see them, then make the change again.")
        if actions.save_budget_inputs(changes):
            written.append("budget.toml")
            saved_plan = {**shown, **{section: {**shown[section], **values} for section, values in changes.items()}}
            st.session_state["edit_assumptions_shown"] = saved_plan, *shown_schedule  # should accounts.toml refuse below
        if yours and actions.save_pay_schedule(per_year, planned, tuple(shown_schedule)):
            written.append("accounts.toml")
    except (budget.BudgetError, config.AccountsError) as error:
        st.error(queries.plain_markdown(error) + (f" ({' and '.join(written)} saved.)" if written else ""))
        return
    finish_edit("edit_assumptions", f"Saved to {' and '.join(written)}." if written else "Nothing changed.")


def assumptions_page(plan: dict, example: bool) -> None:
    """The Assumptions & taxes tab: the inputs, the tax parameters and brackets, the pay schedule,
    and the annual tax calculation that feeds the Budget tab. Edit turns the first four into a form."""
    if example:
        st.warning("Showing the made-up example's assumptions. Saving an edit starts your own budget.toml from them.")
    if edit_switch("edit_assumptions"):
        assumptions_editor(plan)
        return
    calc = budget.tax_calculation(plan)
    income, hsa, tax, match = plan["income"], plan["hsa"], plan["tax"], plan["employer_match"]
    unused, taken = budget.unused_inputs(plan), budget.sources_taken(plan)

    def unmarked(label: str, section: str, key: str) -> str:
        """An input's label, marked when no line uses it."""
        return label + (NO_LINE_USES_IT if (section, key) in unused else "")

    def tax_amount(key: str) -> str:
        """A tax's annual amount, or why it isn't counted when no line takes it."""
        return dollars(calc[key]) if key in taken else NOT_COUNTED

    def values(key: str, pairs: list[tuple[str, str]], label: str = "Input", value: str = "Value") -> None:
        """A table of labels and their values."""
        static_table(key, rows(pairs), {"label": label, "value": value}, figures=("value",))
    inputs, parameters = st.columns(2, gap="large")
    with inputs:
        st.subheader("Income and savings")
        values("income", [
            ("Annual salary", dollars(income["salary"])),
            (unmarked("401(k) contribution, annual (pre-tax)", "income", "retirement_401k"), dollars(income["retirement_401k"])),
            (unmarked("HSA contribution, annual via payroll (the limit minus the employer's)", "hsa", "limit"), dollars(calc["hsa_payroll"])),
            (unmarked("Roth IRA contribution, annual (after-tax)", "income", "roth_ira"), dollars(income["roth_ira"])),
            (unmarked("HDHP premium, monthly (pre-tax)", "income", "hdhp_premium_monthly"), dollars(income["hdhp_premium_monthly"])),
            (unmarked("Employer commuter benefit cap, monthly", "income", "commuter_benefit_cap_monthly"), dollars(income["commuter_benefit_cap_monthly"])),
        ])
        st.subheader("Employer money")
        values("employer", [
            ("401(k) match rate", percent(match["rate"])),
            ("Match cap (share of salary)", percent(match["cap_share_of_salary"])),
            ("Annual employer match", dollars(calc["employer_match"])),
            ("Monthly employer match", dollars(calc["employer_match"] / 12)),
            (unmarked("HSA annual limit (self-only)", "hsa", "limit"), dollars(hsa["limit"])),
            (unmarked("Employer HSA contribution, annual", "hsa", "employer"), dollars(hsa["employer"])),
        ])
        st.subheader("Pay schedule")
        planned = [label for cap, label in queries.CAP_LABELS.items() if cap in config.PLANNED_CAPS]
        values("schedule", [(f"{label} contributions a year", str(config.CONTRIBUTIONS_PER_YEAR[cap]))
                            for cap, label in queries.CAP_LABELS.items()]
               + [("Assumed maxed, with no export to measure yet", ", ".join(planned) or "None")])
    with parameters:
        st.subheader("Tax parameters")
        values("tax", [
            (unmarked("Federal standard deduction (single)", "tax", "federal_standard_deduction"), dollars(tax["federal_standard_deduction"])),
            (unmarked("Social Security rate", "tax", "social_security_rate"), f"{tax['social_security_rate']:.2%}"),
            (unmarked("Social Security wage base", "tax", "social_security_wage_base"), dollars(tax["social_security_wage_base"])),
            (unmarked("Medicare rate, without the extra 0.9% above $200,000", "tax", "medicare_rate"), f"{tax['medicare_rate']:.2%}"),
            (unmarked("Illinois income tax rate (flat)", "tax", "illinois_rate"), f"{tax['illinois_rate']:.2%}"),
            (unmarked("Illinois personal exemption", "tax", "illinois_exemption"), dollars(tax["illinois_exemption"])),
        ])
        st.caption("The taxes and limits stay as they are until you change them: update them each January.")
        st.subheader(unmarked("Federal brackets (single)", "tax", "federal_brackets"))
        values("brackets", [(f"Taxable income over {dollars(over)}", percent(rate)) for over, rate in tax["federal_brackets"]],
               "Bracket", "Rate")
    st.subheader("Tax calculation (annual)")
    values("calculation", [
        ("Gross salary", dollars(calc["gross_salary"])),
        ("Less: 401(k)", dollars(-calc["retirement_401k"])),
        ("Less: HSA (payroll)", dollars(-calc["hsa_payroll"])),
        ("Less: HDHP premium", dollars(-calc["hdhp_premium"])),
        ("Taxable wages (federal and Illinois)", dollars(calc["taxable_wages"])),
        ("Federal taxable income (after the standard deduction)", dollars(calc["federal_taxable_income"])),
        ("Federal income tax", tax_amount("federal_income_tax")),
        ("FICA wages (the 401(k) doesn't reduce them; payroll HSA and the premium do)", dollars(calc["fica_wages"])),
        ("Social Security tax", tax_amount("social_security")),
        ("Medicare tax", tax_amount("medicare")),
        ("Illinois taxable income", dollars(calc["illinois_taxable_income"])),
        ("Illinois income tax", tax_amount("illinois_income_tax")),
        ("Total taxes", dollars(calc["total_taxes"])),
        ("Effective tax rate on gross", f"{calc['effective_tax_rate']:.1%}"),
        ("Annual take-home pay", dollars(calc["take_home"])),
        ("Monthly take-home pay (compare with a real paycheck)", dollars(calc["take_home"] / 12)),
    ], "Step", "Amount")


# ---------------------------------------------------------------- finance mode

INDENT = " " * 4  # a static table collapses plain spaces


def mode_toggle() -> str:
    """Personal | Finance at the top right, remembered in the page's query string (?mode=finance)
    so a refresh, a bookmark or the phone's home-screen icon opens in the mode it was saved with."""
    saved = "Finance" if st.query_params.get("mode") == "finance" else "Personal"
    # A right-aligned row, not a narrow column: a fifth of the page is too narrow for both labels
    # on a laptop with the sidebar open, and the button rows' wrap rule then stacked them.
    corner = st.container(horizontal=True, horizontal_alignment="right")
    chosen = corner.segmented_control("Mode", MODES, default=saved, required=True, key="mode",
                                      label_visibility="collapsed")
    if chosen == "Finance":
        st.query_params["mode"] = "finance"
    elif "mode" in st.query_params:
        del st.query_params["mode"]
    return chosen


def period_picker() -> dict | None:
    """The kind of period and which one, for every Finance tab; None while there is no complete
    period of that kind with data."""
    kind_column, which_column = st.columns([3, 2])
    kind = kind_column.radio("Period", queries.PERIOD_KINDS, horizontal=True, key="period_kind", label_visibility="collapsed")
    options = queries.periods(kind)
    if not options:
        return None
    return which_column.selectbox("Which", options, format_func=lambda period: period["label"], key=f"period_{kind}",
                                  label_visibility="collapsed")


def statement_table(lines: pd.DataFrame, period: dict, key: str) -> None:
    """A statement the accounting way: lines indented under their section, a rule above each
    subtotal, totals in bold, figures right-aligned (by the page's style rule, through the
    container's key), parentheses for negatives, dashes for the unknown."""
    shown = pd.DataFrame({
        "Line": [row.label if row.level in ("section", "subtotal", "total")
                 else INDENT * (2 if row.level == "detail" else 1) + queries.plain_markdown(row.label) for row in lines.itertuples()],
        period["label"]: ["" if level == "section" else statements.accounting(amount)
                          for level, amount in zip(lines["level"], lines["amount"])],
        period["previous"]["label"]: ["" if level == "section" else statements.accounting(prior)
                                      for level, prior in zip(lines["level"], lines["prior"])],
        "Change": ["" if level == "section" else statements.accounting(change)
                   for level, change in zip(lines["level"], lines["change"])],
    })
    styles = {"section": "font-weight: 600", "subtotal": "border-top: 1px solid var(--muted); font-weight: 600",
              "total": "border-top: 1px solid var(--muted); font-weight: 700"}
    levels = lines["level"].tolist()
    styler = shown.style.apply(lambda row: [styles.get(levels[row.name], "")] * len(row), axis=1).hide(axis="index")
    with st.container(key=f"statement-{key}"):
        st.table(styler)


def balance_sheet_page(period: dict) -> None:
    """The Balance sheet tab: assets, liabilities and net worth as of the period's end, beside the
    previous period's end, each line opening to its accounts."""
    sheet = statements.balance_sheet(period)
    note = statements.start_note(period)
    if note and queries.month_end(period["end"]) < config.NET_WORTH_START:
        empty(f"{note} The day is set on the Net worth tab in Personal mode.")
        return
    if sheet["end"] is None:
        empty(f"No balances at the end of {period['label']} yet. Balances come from a Fidelity positions download, "
              "Bank of America's export, or Record a balance on the Net worth tab in Personal mode.")
        return
    ends = f"as of {queries.month_label(sheet['end'])}"
    if sheet["prior_end"]:
        ends += f", beside {queries.month_label(sheet['prior_end'])}"
    st.caption(f"Balance sheet {ends}. Liabilities are shown as what is owed; net worth is total assets less total liabilities.")
    if note:
        st.caption(note)
    statement_table(sheet["lines"], period, "balance-sheet")
    for label, accounts in sheet["accounts"].items():
        with st.expander(f"{label}: {len(accounts)} account{'s' * (len(accounts) != 1)}"):
            shown = accounts.assign(name=accounts["name"].map(queries.plain_markdown),
                                    amount=accounts["amount"].map(statements.accounting),
                                    prior=accounts["prior"].map(statements.accounting))
            static_table(f"sheet-{label.lower().replace(' ', '-')}", shown,
                         {"name": "Account", "amount": period["label"], "as_of": "As of",
                          "prior": period["previous"]["label"], "prior_as_of": "Prior, as of"}, figures=("amount", "prior"))


def income_statement_page(period: dict) -> None:
    """The Income statement tab: the period's income and expenses on a cash basis, beside the
    period before."""
    statement = statements.income_statement(period)
    st.caption(f"Income statement for {period['label']}, beside {period['previous']['label']}. Cash basis: take-home pay "
               "is income, and expenses are net of refunds.")
    statement_table(statement["lines"], period, "income-statement")


def cash_flow_page(period: dict) -> None:
    """The Cash flow tab: the period's cash flow by the indirect method, reconciled to the balance
    sheets at its start and end."""
    flow = statements.cash_flow(period)
    opens = queries.month_label(queries.period_before(period["kind"], period)["end"])
    st.caption(f"Cash flow for {period['label']}, from the end of {opens}, beside {period['previous']['label']}, by the "
               "indirect method, reconciled to the balance sheet. The last line is zero when every transaction is categorized and every transfer matched within the period.")
    note = statements.flow_start_note(period)
    if note:
        st.info(f"{note} Cash at those days and the change in card balances show as —, as do the totals that need "
                "them, and the cash flow is not checked against them.")
    statement_table(flow["lines"], period, "cash-flow")


def finance_page() -> None:
    """Finance mode: the period picker, then the three statements."""
    period = period_picker()
    sheet_tab, income_tab, flow_tab = st.tabs(["Balance sheet", "Income statement", "Cash flow"])
    if period is None:
        kind = st.session_state["period_kind"]
        for tab in (sheet_tab, income_tab, flow_tab):
            with tab:
                empty(f"No complete {kind.lower()} with data yet." + (" Year to date covers the year so far." if kind == "Year" else ""))
        return
    with sheet_tab:
        balance_sheet_page(period)
    with income_tab:
        income_statement_page(period)
    with flow_tab:
        cash_flow_page(period)


def page() -> None:
    """The sidebar, any file waiting to be taught, the mode toggle, then Personal mode's five tabs
    or Finance mode's statements."""
    version_line()
    import_panel()
    teach_panel()
    if mode_toggle() == "Finance":
        finance_page()
        return
    this_month, worth_tab, comparison_tab, budget_tab, assumptions_tab = st.tabs(
        ["This month", "Net worth", "Budget vs actual", "Budget", "Assumptions & taxes"])
    with this_month:
        month_page()
    with worth_tab:
        net_worth_page()
    plan, example = read_budget()
    if plan:
        with comparison_tab:
            comparison_page(plan, example)
        with budget_tab:
            budget_page(plan, example)
        with assumptions_tab:
            assumptions_page(plan, example)


try:
    frame()
    page()
except (AttributeError, ImportError) as error:
    if not stale_code(error):
        raise
    show_stale(str(error))
