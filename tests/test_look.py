"""The page wears seanbattey.com's look, in the computer's light or dark setting (docs/spec.md,
Dashboard: The look)."""

import ast
import re
import tomllib
from pathlib import Path

from test_net_worth import database
from test_receipts_ui import app

ROOT = Path(__file__).resolve().parent.parent


def test_the_charts_take_the_palette_from_each_theme():
    """The charts are drawn in placeholders Streamlit swaps for the theme's chart colors, so each
    mode needs all ten of both: categorical (the chart roles) and sequential (the ring's ramp)."""
    with (ROOT / ".streamlit" / "config.toml").open("rb") as file:
        theme = tomllib.load(file)["theme"]
    for mode in ("light", "dark"):
        for option in ("chartCategoricalColors", "chartSequentialColors"):
            colors = theme[mode][option]
            assert len(colors) == 10 and all(color.startswith("#") and len(color) == 7 for color in colors)
    assert theme["dark"]["chartSequentialColors"][-1] == theme["dark"]["textColor"]  # ends at the cream ink


def test_the_theme_holds_the_design_systems_colors():
    """config.toml can't read assets/tokens.css, so it repeats its values: they must agree. The
    cards behind are the surface (the test also allows surface-2). The charts' palettes are
    the design system's chart group: its slots that name a token are checked here, and the colors
    only charts use (the dimmed gold, the tan, the ramps) are set only in config.toml. Dark's
    highlight and other lines are the accent and the ink; light's are charts-only colors (#ac8307,
    espresso #2d1c12), so light checks only the background and grid slots. primaryColor and
    linkColor are the text gold (--accent), never the mustard fill (--accent-fill)."""
    import tokens

    with (ROOT / ".streamlit" / "config.toml").open("rb") as file:
        theme = tomllib.load(file)["theme"]
    roles = {"primaryColor": "accent", "linkColor": "accent", "backgroundColor": "bg", "textColor": "text",
             "borderColor": "border", "redColor": "danger", "redBackgroundColor": "danger-soft",
             "orangeColor": "warn", "orangeBackgroundColor": "warn-soft", "greenColor": "ok",
             "greenBackgroundColor": "ok-soft", "blueColor": "accent", "blueBackgroundColor": "accent-soft"}
    for mode, colors in tokens.read().items():
        assert {option: theme[mode][option] for option in roles} == {option: colors[name] for option, name in roles.items()}
        assert theme[mode]["secondaryBackgroundColor"] in (colors["surface"], colors["surface-2"])
        slots = theme[mode]["chartCategoricalColors"]
        assert [slots[4], slots[5]] == [colors["bg"], colors["border"]]
        if mode == "dark":
            assert [slots[0], slots[1]] == [colors["accent"], colors["text"]]


def test_every_chart_mark_stands_out_from_the_page():
    """The marks (gold, the other lines, the dimmed gold of money taken out, spending's tan) are data,
    so each holds 3:1 against the page in both modes. The ring's paler steps don't: its slices are
    labeled with their names and amounts."""
    with (ROOT / ".streamlit" / "config.toml").open("rb") as file:
        theme = tomllib.load(file)["theme"]

    def luminance(color: str) -> float:
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    for mode in ("light", "dark"):
        page = luminance(theme[mode]["backgroundColor"])
        for mark in theme[mode]["chartCategoricalColors"][:4]:
            light, dark = sorted((luminance(mark), page), reverse=True)
            assert (light + 0.05) / (dark + 0.05) >= 3, (mode, mark)


def test_the_style_rules_use_the_tokens_and_follow_the_theme():
    """Every token is a variable on the page; a color that differs by mode is light-dark(light, dark),
    and nothing forces the dark scheme on a light page."""
    import tokens

    css = tokens.css()
    assert "--accent: light-dark(#806000, #f2c14e);" in css
    assert "--accent-fill: light-dark(#e8b105, #f2c14e);" in css
    assert "--accent-fill-hover: light-dark(#d59f05, #ffd36e);" in css and "--font-mono: ui-monospace" in css
    assert "color-scheme" not in css


def test_the_tokens_copy_follows_the_rules_the_design_system_checks():
    """build.py checks these on the kit's copy: no braces inside a :root block, only colors differ in
    light, and nothing is in light that dark lacks. The newer tokens come through css() too."""
    import tokens

    text = (ROOT / "assets" / "tokens.css").read_text(encoding="utf-8")
    blocks = tokens.BLOCK.findall(text)
    assert len(blocks) == 2  # the dark :root and the light one; the auto copy sits in a media query
    assert all("{" not in body and "}" not in body for _, body in blocks)
    assert text.count("{") == text.count("}")
    values = tokens.read()
    assert set(values["light"]) <= set(values["dark"])
    for name, light in values["light"].items():
        if light != values["dark"][name]:
            assert re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", light), name
            assert re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", values["dark"][name]), name
    css = tokens.css()
    for name in values["dark"]:
        assert f"{name}:" in css, name


def this_month_page(tmp_path, monkeypatch):
    """The page on made-up rows: four kinds of spending in October, and money into brokerage in
    September and back out in October."""
    import config

    rows = [
        ("groceries", "bofa_checking", "2026-10-03", -500.0, "WHOLE FOODS", "groceries", None),
        ("dining", "bofa_checking", "2026-10-04", -300.0, "CORNER CAFE", "dining", None),
        ("travel", "bofa_checking", "2026-10-05", -100.0, "METRA", "travel", None),
        ("gas", "bofa_checking", "2026-10-06", -50.0, "SHELL", "gas", None),
        ("shopping", "bofa_checking", "2026-10-07", -30.0, "TARGET", "shopping", None),
        ("health", "bofa_checking", "2026-10-08", -20.0, "WALGREENS", "health", None),
        ("hobbies", "bofa_checking", "2026-10-09", -10.0, "REI", "hobbies", None),
        ("pay", "bofa_checking", "2026-10-15", 3000.0, "ACME CORP PAYROLL", "income", None),
        ("in_cash", "bofa_checking", "2026-09-10", -1000.0, "FID BKG SVC", "transfer", "in_broker"),
        ("in_broker", "fidelity_brokerage", "2026-09-10", 1000.0, "TRANSFER RECEIVED", "transfer", "in_cash"),
        ("out_broker", "fidelity_brokerage", "2026-10-20", -200.0, "TRANSFER PAID", "transfer", "out_cash"),
        ("out_cash", "bofa_checking", "2026-10-20", 200.0, "FID BKG SVC", "transfer", "out_broker"),
    ]
    database(tmp_path, rows)
    monkeypatch.setattr(config, "CAPS", {2026: {"401k": 24_000, "roth": 7_200, "hsa": 4_400}})
    page = app()
    return {key: json_spec(element) for key, element in zip(("pie", "inflow", "trend"), page.tabs[0].get("plotly_chart"))}


def json_spec(element) -> dict:
    import json

    return json.loads(element.proto.spec)


def numbers(array) -> list[float]:
    """A Plotly array as numbers: Plotly writes numeric ones as base64 typed arrays."""
    import base64

    import numpy

    if isinstance(array, dict):
        return numpy.frombuffer(base64.b64decode(array["bdata"]), dtype=array["dtype"]).tolist()
    return list(array)


def test_the_charts_use_their_palette_slots(tmp_path, monkeypatch):
    charts = this_month_page(tmp_path, monkeypatch)
    pie = charts["pie"]["data"][0]
    colors = dict(zip(pie["labels"], pie["marker"]["colors"]))
    # The ramp's ten steps are #000011 (darkest yellow) to #000020 (lightest off-white); each slice
    # down in size is two steps lighter, and from the sixth on they share the last.
    assert colors == {"Groceries": "#000011", "Dining": "#000013", "Travel": "#000015", "Gas": "#000017",
                      "Shopping": "#000019", "Health": "#000020", "Hobbies": "#000020"}
    assert pie["marker"]["line"] == {"color": "#000005", "width": 2}  # a gap of background between slices
    # Brokerage bars are gold for money in and a dimmed gold for money out.
    inflow = charts["inflow"]["data"][0]
    assert inflow["type"] == "bar"
    by_month = dict(zip(inflow["x"], zip(numbers(inflow["y"]), inflow["marker"]["color"])))
    assert by_month["September 2026"] == (1000.0, "#000001") and by_month["October 2026"] == (-200.0, "#000003")
    trend = {trace["name"]: trace["marker"]["color"] for trace in charts["trend"]["data"]}
    assert trend["Income"] == "#000002" and trend["Spending"] == "#000004"
    assert {"#000001", "#000003"} <= set(trend["Brokerage inflow"])


STREAMLIT_PAGE = ('<!doctype html><html><head><link rel="shortcut icon" href="./favicon.png" />'
                  '<title>Streamlit</title></head><body></body></html>')


def test_safari_gets_the_app_icon_at_an_address_of_its_own(tmp_path, monkeypatch):
    """Safari shows the favicon Streamlit's own page names as it loads, which Streamlit serves as
    immutable for a year: the icon goes in that file, and the page's link gets the icon's hash, so a
    browser holding Streamlit's logo fetches the new one, and a changed icon gets a new address."""
    import icon

    monkeypatch.setattr(icon, "draw", lambda size, square=False: b"icon %d %d" % (size, square))  # test_icon.py draws
    (tmp_path / "favicon.png").write_bytes(b"streamlit's logo")
    (tmp_path / "index.html").write_text(STREAMLIT_PAGE, encoding="utf-8")
    assert icon.install_favicon(tmp_path)
    assert (tmp_path / "favicon.png").read_bytes() == icon.draw(icon.FAVICON_SIZE, square=True)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    first = re.search(r'<link rel="shortcut icon" href="\./favicon\.png\?v=([0-9a-f]{12})" />', page)
    assert first and page.count("favicon") == 1
    assert not icon.install_favicon(tmp_path)  # already so: nothing written

    monkeypatch.setattr(icon, "draw", lambda size, square=False: b"a new icon")
    assert icon.install_favicon(tmp_path)
    again = re.search(r'favicon\.png\?v=([0-9a-f]{12})"', (tmp_path / "index.html").read_text(encoding="utf-8"))
    assert again.group(1) != first.group(1) and (tmp_path / "favicon.png").read_bytes() == b"a new icon"


def test_safari_favorites_find_the_home_screen_icon_in_streamlits_page(tmp_path, monkeypatch):
    """Safari's Favorites show a site's home-screen icon, which Safari finds only in the page's markup
    or at /apple-touch-icon.png, never one a script adds; without one it drew the tab icon in a white
    tile. So it goes beside favicon.png in Streamlit's folder, which serves it at the root, and the
    page names it right after the tab icon, at the icon's hash, and only once however often it's
    installed."""
    import icon

    monkeypatch.setattr(icon, "draw", lambda size, square=False: b"icon %d %d" % (size, square))  # test_icon.py draws
    (tmp_path / "favicon.png").write_bytes(b"streamlit's logo")
    (tmp_path / "index.html").write_text(STREAMLIT_PAGE, encoding="utf-8")
    assert icon.install_favicon(tmp_path)
    assert (tmp_path / "apple-touch-icon.png").read_bytes() == icon.draw(icon.TOUCH_SIZE, square=True)
    assert (f'<link rel="shortcut icon" href="./favicon.png?v={icon.version()}" />'
            f'<link rel="apple-touch-icon" href="./apple-touch-icon.png?v={icon.version()}" />'
            ) in (tmp_path / "index.html").read_text(encoding="utf-8")

    monkeypatch.setattr(icon, "draw", lambda size, square=False: b"a new icon, %d px" % size)
    assert icon.install_favicon(tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert page.count('rel="apple-touch-icon"') == 1 and f"apple-touch-icon.png?v={icon.version()}" in page
    assert (tmp_path / "apple-touch-icon.png").read_bytes() == b"a new icon, 180 px"


def test_the_home_screen_icon_has_an_address_of_its_own_too(monkeypatch):
    """Safari can show the home-screen icon the page's script adds as the tab's icon, and keeps each
    address's picture for good: an unversioned apple-touch-icon.png kept Safari's tab on the old green
    ring after the icon turned gold. So its address carries the icon's hash, as the tab icon's does."""
    import icon

    script, _ = head_script_and_style(monkeypatch)
    assert re.fullmatch(r"[0-9a-f]{12}", icon.version())
    assert f'href: "./app/static/apple-touch-icon.png?v={icon.version()}"' in script
    assert "apple-touch-icon.png\"" not in script  # no address without the hash


def test_the_installed_streamlit_is_where_the_icon_goes():
    import icon

    static = icon.streamlit_static()
    assert static and (static / "index.html").exists()
    assert icon.FAVICON_LINK.search((static / "index.html").read_text(encoding="utf-8"))  # Streamlit still names it so


def test_launch_sh_and_the_server_image_put_the_icon_in_the_tab_before_the_page_starts():
    launch = (ROOT / "launch.sh").read_text(encoding="utf-8")
    block = launch[launch.index('if [ "${1:-}" = --serve ]; then'):]
    assert block.index("tab_icon") < block.index("streamlit run")
    assert "icon.py --favicon" in launch
    assert re.search(r"RUN .*icon\.py .*--favicon", (ROOT / "Dockerfile").read_text(encoding="utf-8"))


def test_the_monogram_opens_the_site_in_the_same_tab_and_carries_no_phone_address(monkeypatch):
    """The SB monogram in the top-left corner links to the site. seanbattey.com no longer reads
    "#phone=" links, so the monogram only opens the site in this tab, and keeps Streamlit's
    rel="noreferrer". AppTest doesn't keep the logo, so the test watches st.logo itself."""
    import streamlit

    logos = []
    streamlit_logo = streamlit.logo

    def logo(image, **options):
        logos.append(options)
        streamlit_logo(image, **options)  # raises on a link Streamlit won't take

    monkeypatch.setattr(streamlit, "logo", logo)
    script, _ = head_script_and_style(monkeypatch)
    assert [options.get("link") for options in logos] == ["https://seanbattey.com"]
    handler = script[script.index('"logoInThisTab"'):script.index("const still")]
    assert 'link.target = "_self"' in handler
    assert "#phone=" not in handler and "ts.net" not in handler and "here." not in handler
    assert "setAttribute" not in handler and ".rel" not in handler  # Streamlit's rel="noreferrer" stays
    # A click that opens a tab or a window goes its own way, and less motion means no fade.
    for skip in ("event.button", "event.metaKey", "event.ctrlKey", "event.shiftKey", "event.altKey", "calm()", "defaultPrevented"):
        assert skip in handler


def test_the_page_waits_for_its_style_and_then_fades_in_once(tmp_path):
    """The arrival stylesheet sits beside the icons in Streamlit's folder. It may keep the page out of sight only for a
    moment that ends by itself, and only where motion is welcome."""
    import icon
    import tokens

    (tmp_path / "index.html").write_text(STREAMLIT_PAGE, encoding="utf-8")
    assert icon.install_favicon(tmp_path) and not icon.install_favicon(tmp_path)
    style = (tmp_path / "arrival.css").read_text(encoding="utf-8")
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<link rel="stylesheet" href="\./arrival\.css\?v=[0-9a-f]{12}" /><title>', page) and page.count("arrival.css") == 1
    colors, motion = style.split("@media (prefers-reduced-motion: no-preference) {")
    assert "animation" not in colors and "opacity" not in colors
    assert "{animation: pf-hold 2.5s;}" in motion and "infinite" not in motion
    assert not re.search(r"^[^@]*opacity: 0", motion)  # hidden by an animation that ends, never by a rule that stays
    dark = tokens.read()["dark"]
    assert f"pf-arrive {dark['motion-long']} {dark['motion-ease']}" in motion and dark["bg"] in colors


# Rows of choices that are no place to go, by the label they carry: filters that change what a table or a chart shows,
# and fields of a form. Nothing slides for them.
NOT_PLACES = {"Period", "Lines", "Show the biggest items in", "Counts as", "It's", "This file is", "Amounts are",
              "Spending shows as", "Its dates have the", "A purchase shows as", "Which kind?", "which_row"}


def rows_of_choices() -> dict[str, str | None]:
    """Every radio, pills and segmented control in dashboard.py, with or without data to draw it: its label, or the
    name of the variable that holds it -> its key."""
    calls = [node for node in ast.walk(ast.parse((ROOT / "dashboard.py").read_text(encoding="utf-8")))
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
    assert not [node for node in calls if node.func.attr in ("navigation", "switch_page", "page_link", "dialog")]
    assert not (ROOT / "pages").exists()  # a second page of Streamlit's would need a movement of its own
    return {getattr(node.args[0], "value", None) or node.args[0].id: next((ast.unparse(word.value).strip("'") for word in node.keywords if word.arg == "key"), None)
            for node in calls if node.func.attr in ("radio", "pills", "segmented_control")}


def container_keys(block) -> set[str]:
    """The keys of the containers under a block, which Streamlit puts in each one's id."""
    found = set()
    for child in getattr(block, "children", {}).values():
        found |= {getattr(getattr(child, "proto", None), "id", "")[len("$$ID-") + 33:]} | container_keys(child)
    return found


def test_every_mode_tab_and_section_moves(monkeypatch):
    """Goes through both modes, all their tabs and the Budget's Edit sections. A new tab moves by itself, since the rule
    is on Streamlit's own tab panel. A new row of choices fails here until it is named: as a place to go
    (SLIDING_ROWS and SLIDES in dashboard.py) or as a filter or a field (NOT_PLACES)."""
    import streamlit
    from streamlit.testing.v1 import AppTest

    script, style = head_script_and_style(monkeypatch)
    moving = style[style.index("@media (prefers-reduced-motion: no-preference)"):]

    def moves(part: str) -> None:
        """This part has a keyframe name nothing else has, which fades it in and starts it from the row's side."""
        [name] = re.findall(re.escape(part) + r" \{animation: ([\w-]+) var\(--motion-long\) var\(--motion-ease\);\}", moving)
        assert moving.count(f"animation: {name} ") == 1
        assert f"@keyframes {name} {{from {{opacity: var(--pf-dim, 0); transform: translateX(var(--pf-from, 0px));}}}}" in moving

    places = {label: key for label, key in rows_of_choices().items() if label not in NOT_PLACES}
    assert places == {"Mode": "mode", "Section": "edit_budget_section"}
    for row in ("[role='tablist']", *(f".st-key-{key} [role='radiogroup']" for key in places.values())):
        assert row in script[script.index("const slide"):]
    assert "slide(changes.filter(" in script and "/^pf-(tab|section)/.test(event.animationName)) still();" in script  # starts it, ends it
    moves("[data-testid='stTabPanel']")

    monkeypatch.setattr(streamlit, "iframe", lambda source, **options: None)
    tabs = {}
    for mode in ("Personal", "Finance"):
        page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
        if mode == "Finance":
            page.query_params["mode"] = "finance"
        page.run()
        assert not page.exception
        tabs[mode] = [tab.label for tab in page.tabs]
    assert tabs == {"Personal": ["This month", "Net worth", "Budget vs actual", "Budget", "Assumptions & taxes"],
                    "Finance": ["Balance sheet", "Income statement", "Cash flow"]}

    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()
    page.toggle(key="edit_lines").set_value(True).run()
    drawn = set()
    for section in page.radio(key="edit_budget_section").options:
        page.radio(key="edit_budget_section").set_value(section).run()
        assert not page.exception
        [key] = [key for key in container_keys(page.main) if key.startswith("section-")]
        assert key not in drawn  # the same container for two sections would not start the slide again
        drawn.add(key)
        moves(f".st-key-{key}")


def test_the_arrival_plays_once_and_never_without_its_stylesheet(monkeypatch):
    import icon

    script, style = head_script_and_style(monkeypatch)
    arrival = style[style.index(":root:not([data-arrived])"):]
    assert "{animation: var(--pf-arrive, none) var(--motion-long) var(--motion-ease);}" in arrival[:250]
    assert ":has([data-testid='stTabs']):not(:has([data-testid='stSkeleton']))" in arrival[:250]  # with content, not grey bars
    assert "--pf-arrive:" not in style and "--pf-arrive: pf-arrive;" in icon.arrival_css()  # only the arrival stylesheet sets it
    assert "{from {opacity: var(--pf-seen, 0);}}" in icon.arrival_css()  # a page in sight already does not vanish
    assert 'if (event.animationName === "pf-arrive") arrived();' in script


def test_a_page_standing_in_for_the_app_is_one_the_arrival_stylesheet_knows():
    import icon

    source = (ROOT / "dashboard.py").read_text(encoding="utf-8")
    assert source.count('with st.container(key="standin")') == 2  # a restart needed, and a setup file that can't be read
    assert ".st-key-standin" in icon.arrival_css()


def head_script_and_style(monkeypatch) -> tuple[str, str]:
    """The page's head script and its style block, from one run on an empty data folder."""
    import streamlit

    added = []
    monkeypatch.setattr(streamlit, "iframe", lambda source, **options: added.append(source))
    page = app()
    [script] = added
    [style] = [element.value for element in page.markdown if element.value.startswith("<style>")]
    return script, style


def test_a_finger_gets_room_and_a_field_never_makes_an_iphone_zoom(monkeypatch):
    """Fields are 16 px and what takes a tap 44 px high where a finger points (measured in a browser when built)."""
    _, style = head_script_and_style(monkeypatch)
    touch = style[style.index("@media (pointer: coarse)"):style.index("@media (prefers-reduced-motion: reduce)")]
    assert ":is(input, textarea)" in touch and "font-size: 1rem" in touch
    for part in ("[role='tab']", "summary", "stButtonGroup", "stBaseButton-", "stRadioOption", "stCheckbox", "stSelectbox",
                 "stTextInputRootElement", "stNumberInputContainer", "stDateInputField", "stLogoLink", "stExpandSidebarButton"):
        assert part in touch
    assert "--size-touch: 44px;" in style


def test_tab_passes_over_the_closed_sidebar(monkeypatch):
    """Streamlit only moves it off the screen. Seen in a browser when built, as its slide is, which the rule repeats."""
    _, style = head_script_and_style(monkeypatch)
    rule = "[data-testid='stSidebar'][data-collapsed='true'] {visibility: hidden; transition: transform 0.3s,"
    assert style.index(rule) < style.index("@media (prefers-reduced-motion: reduce)")  # which takes the wait away


def test_every_scroll_bar_wears_the_design_systems_colors(monkeypatch):
    """The line tokens.css holds, which css() leaves out since it is no variable. Streamlit sets its own on * and
    *:hover, so the page's must name both; the width stays on a bare *, below the classes that hide a bar. A dropdown
    list lies outside the app's box, so :root needs a color scheme for it to follow the theme. A data
    table's bars stay thin, or they would cover its last row."""
    line = "scrollbar-color: var(--border-strong) var(--bg);"
    assert line in (ROOT / "assets" / "tokens.css").read_text(encoding="utf-8")
    _, style = head_script_and_style(monkeypatch)
    assert f" :root {{color-scheme: light dark;}} *, *:hover {{{line}}} * {{scrollbar-width: auto;}} .dvn-scroller {{scrollbar-width: thin;}}" in style


def test_the_head_names_the_logo_link_and_the_browser_bars_colors(monkeypatch):
    import tokens

    script, _ = head_script_and_style(monkeypatch)
    assert 'link.setAttribute("aria-label", new URL(link.href).host)' in script  # Streamlit's own name is only "Logo"
    for mode in ("dark", "light"):
        assert (f'{{media: "(prefers-color-scheme: {mode})", name: "theme-color", content: "{tokens.read()[mode]["bg"]}"}}'
                in script)


PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"


def refund_month(tmp_path, monkeypatch, *extra: tuple):
    """The page on one month: 500 of groceries, 100 of dining out, and 200 back on shopping."""
    from contextlib import closing

    from streamlit.testing.v1 import AppTest

    import config
    import db

    path = tmp_path / "finance.db"
    monkeypatch.setattr(config, "DB_PATH", path)
    rows = [("g", -500.0, "groceries"), ("d", -100.0, "dining"), ("s", 200.0, "shopping"), *extra]
    with closing(db.connect(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
            " VALUES (?, 'amex', '2026-10-05', ?, 'SHOP', ?, '2026-10', 'test')", rows)
    return AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()


def test_the_middle_of_the_ring_is_the_months_spending_after_refunds(tmp_path, monkeypatch):
    import queries

    page = refund_month(tmp_path, monkeypatch)
    assert not page.exception
    pie = json_spec(page.tabs[0].get("plotly_chart")[0])
    assert dict(zip(pie["data"][0]["labels"], numbers(pie["data"][0]["values"]))) == {"Groceries": 500.0, "Dining": 100.0}
    assert queries.verdict("2026-10")["spending"] == 400.0  # what the banner counts with
    assert pie["layout"]["annotations"][0]["text"] == "<b>$400</b><br>spent"
    assert r"Not in the ring, but taken off its total\: Shopping, \$200 back." in [note.value for note in page.tabs[0].caption]


def test_a_month_without_such_a_refund_has_no_line_about_one(tmp_path, monkeypatch):
    page = refund_month(tmp_path, monkeypatch, ("s2", -250.0, "shopping"))  # still 50 spent on shopping
    pie = json_spec(page.tabs[0].get("plotly_chart")[0])
    assert pie["layout"]["annotations"][0]["text"] == "<b>$650</b><br>spent" and len(pie["data"][0]["labels"]) == 3
    assert not any("Not in the ring" in note.value for note in page.tabs[0].caption)


def test_a_few_cents_back_are_not_named_as_nothing(tmp_path, monkeypatch):
    page = refund_month(tmp_path, monkeypatch, ("s2", -199.70, "shopping"))
    assert not any("Not in the ring" in note.value for note in page.tabs[0].caption)


def test_the_ring_is_lower_on_a_phone(tmp_path, monkeypatch):
    import streamlit as st

    heights = []
    for agent in ("Mozilla/5.0 (Macintosh)", PHONE):
        monkeypatch.setattr(type(st.context), "headers", {"User-Agent": agent})
        heights.append(json_spec(refund_month(tmp_path / agent[13:16], monkeypatch).tabs[0].get("plotly_chart")[0])["layout"]["height"])
    assert heights == [440, 340]


def test_empty_tabs_say_so_without_a_box():
    page = app()
    assert not page.main.info
    for tab, words in zip(page.tabs, ("No data yet", "No balances yet", "Fill in your budget first")):
        assert words in tab.caption[0].value
    page.segmented_control[0].set_value("Finance").run()
    assert not page.exception and not page.main.info
    assert [tab.caption[0].value for tab in page.tabs] == ["No complete month with data yet."] * 3
    page.radio(key="period_kind").set_value("Year").run()
    assert page.tabs[0].caption[0].value == "No complete year with data yet. Year to date covers the year so far."


def test_every_tables_figures_stand_on_the_right():
    """static_table puts the places of its figures in the key of the container around it; the style rules know them."""
    text = (ROOT / "dashboard.py").read_text(encoding="utf-8")
    rules = text[text.index("FIGURES_CSS = "):].split("\n\n")[0]
    assert "range(2, 15)" in rules  # Month by month, the widest, has fourteen columns
    script = text[text.index("def static_table("):].split("\n\n\n")[0]
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_string("from __future__ import annotations\nimport pandas as pd\nimport streamlit as st\n" + script + """
static_table("t", pd.DataFrame({"a": ["x"], "b": ["$1"], "c": ["y"], "d": ["$2"]}),
             {"a": "A", "b": "B", "c": "C", "d": "D"}, figures=("b", "d"))""").run()
    assert not app.exception
    [box] = [block.proto.id for block in app.main.children.values() if getattr(block.proto, "id", "")]
    assert box.endswith("table-t-c2-c4-")
