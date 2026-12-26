"""The page wears seanbattey.com's look, in the computer's light or dark setting (docs/spec.md,
Dashboard: The look)."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_theme_comes_in_light_and_dark_with_the_colors_the_page_reads():
    """The page follows the computer's setting, so both themes exist, and each holds the ink and
    the gold that dashboard.py reads for what a theme can't style."""
    with (ROOT / ".streamlit" / "config.toml").open("rb") as file:
        theme = tomllib.load(file)["theme"]
    for mode in ("light", "dark"):
        assert theme[mode]["base"] == mode
        assert all(theme[mode][option].startswith("#") for option in ("textColor", "primaryColor"))


def test_the_charts_take_the_palette_from_each_theme():
    """The charts are drawn in placeholders Streamlit swaps for the theme's chart colors, so each
    mode needs all ten of both: categorical (the chart roles) and sequential (the ring's ramp)."""
    with (ROOT / ".streamlit" / "config.toml").open("rb") as file:
        theme = tomllib.load(file)["theme"]
    for mode in ("light", "dark"):
        for option in ("chartCategoricalColors", "chartSequentialColors"):
            colors = theme[mode][option]
            assert len(colors) == 10 and all(color.startswith("#") and len(color) == 7 for color in colors)
        roles = theme[mode]["chartCategoricalColors"]
        assert roles[4] == theme[mode]["backgroundColor"]  # the gaps between slices are the page itself
    assert theme["dark"]["chartCategoricalColors"][0] == theme["dark"]["primaryColor"]  # the site's gold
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
    from contextlib import closing

    from streamlit.testing.v1 import AppTest

    import config
    import db

    path = tmp_path / "finance.db"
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
    with closing(db.connect(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, transfer_id, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'test')", [(*row, row[2][:7]) for row in rows])
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "RULES_PATH", tmp_path / "rules.csv")
    monkeypatch.setattr(config, "EXPORTS_DIR", tmp_path / "exports")
    monkeypatch.setattr(config, "BUDGET_PATH", tmp_path / "budget.toml")
    monkeypatch.setattr(config, "CAPS", {2026: {"401k": 24_000, "roth": 7_200, "hsa": 4_400}})
    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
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


def test_the_ring_fades_fast_from_darkest_yellow_and_the_smallest_share_off_white(tmp_path, monkeypatch):
    pie = this_month_page(tmp_path, monkeypatch)["pie"]["data"][0]
    colors = dict(zip(pie["labels"], pie["marker"]["colors"]))
    # The ramp's ten steps are #000011 (darkest yellow) to #000020 (lightest off-white); each slice
    # down in size is two steps lighter, and from the sixth on they share the last.
    assert colors == {"Groceries": "#000011", "Dining": "#000013", "Travel": "#000015", "Gas": "#000017",
                      "Shopping": "#000019", "Health": "#000020", "Hobbies": "#000020"}
    assert pie["marker"]["line"] == {"color": "#000005", "width": 2}  # a gap of background between slices


def test_brokerage_bars_are_gold_for_money_in_and_a_dimmed_gold_for_money_out(tmp_path, monkeypatch):
    charts = this_month_page(tmp_path, monkeypatch)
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

    (tmp_path / "favicon.png").write_bytes(b"streamlit's logo")
    (tmp_path / "index.html").write_text(STREAMLIT_PAGE, encoding="utf-8")
    assert icon.install_favicon(tmp_path)
    assert (tmp_path / "apple-touch-icon.png").read_bytes() == icon.draw(icon.TOUCH_SIZE, square=True)
    assert (f'<link rel="shortcut icon" href="./favicon.png?v={icon.version()}" />'
            f'<link rel="apple-touch-icon" href="./apple-touch-icon.png?v={icon.version()}" />'
            ) in (tmp_path / "index.html").read_text(encoding="utf-8")
    assert not icon.install_favicon(tmp_path)  # already so: nothing written

    monkeypatch.setattr(icon, "draw", lambda size, square=False: b"a new icon, %d px" % size)
    assert icon.install_favicon(tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert page.count('rel="apple-touch-icon"') == 1 and f"apple-touch-icon.png?v={icon.version()}" in page
    assert (tmp_path / "apple-touch-icon.png").read_bytes() == b"a new icon, 180 px"


def test_the_home_screen_icon_has_an_address_of_its_own_too(tmp_path, monkeypatch):
    """Safari can show the home-screen icon the page's script adds as the tab's icon, and keeps each
    address's picture for good: an unversioned apple-touch-icon.png kept Safari's tab on the old green
    ring after the icon turned gold. So its address carries the icon's hash, as the tab icon's does."""
    import streamlit
    import streamlit.components.v1 as components
    from streamlit.testing.v1 import AppTest

    import icon

    added = []

    def html(source, **options):
        added.append(source)
        streamlit.stop()  # the rest of the page isn't this test's

    monkeypatch.setattr(components, "html", html)
    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
    [script] = added
    assert re.fullmatch(r"[0-9a-f]{12}", icon.version())
    assert f'href: "./app/static/apple-touch-icon.png?v={icon.version()}"' in script
    assert "apple-touch-icon.png\"" not in script  # no address without the hash


def test_the_installed_streamlit_is_where_the_icon_goes():
    import icon

    static = icon.streamlit_static()
    assert static and (static / "index.html").exists()
    assert icon.FAVICON_LINK.search((static / "index.html").read_text(encoding="utf-8"))  # Streamlit still names it so


def test_every_launcher_puts_the_icon_in_the_tab_before_the_page_starts():
    launch = (ROOT / "launch.sh").read_text(encoding="utf-8")
    for mode in ("--serve",):
        block = launch[launch.index(f'if [ "${{1:-}}" = {mode} ]; then'):]
        assert block.index("tab_icon") < block.index("streamlit run")
    assert "icon.py --favicon" in launch
    assert re.search(r"RUN .*icon\.py .*--favicon", (ROOT / "Dockerfile").read_text(encoding="utf-8"))


def test_a_click_on_the_monogram_opens_seanbattey_com(tmp_path, monkeypatch):
    """The SB monogram in the top-left corner links to the site. AppTest doesn't keep the logo, so
    the test watches st.logo itself, lets Streamlit check the link, and stops the page there."""
    import streamlit
    from streamlit.testing.v1 import AppTest

    logos = []
    streamlit_logo = streamlit.logo

    def logo(image, **options):
        logos.append(options)
        streamlit_logo(image, **options)  # raises on a link Streamlit won't take
        streamlit.stop()  # the rest of the page isn't this test's

    monkeypatch.setattr(streamlit, "logo", logo)
    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
    assert [options.get("link") for options in logos] == ["https://seanbattey.com"]


def test_the_monogram_opens_the_site_in_the_same_tab_and_carries_no_phone_address(tmp_path, monkeypatch):
    """seanbattey.com no longer reads "#phone=" links, so the monogram only opens the site in this
    tab, and keeps Streamlit's rel="noreferrer"."""
    import streamlit
    import streamlit.components.v1 as components
    from streamlit.testing.v1 import AppTest

    added = []

    def html(source, **options):
        added.append(source)
        streamlit.stop()  # the rest of the page isn't this test's

    monkeypatch.setattr(components, "html", html)
    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
    [script] = added
    handler = script[script.index("page.logoInThisTab = "):script.index("page.addEventListener")]
    assert 'link.target = "_self"' in handler
    assert "#phone=" not in handler and "ts.net" not in handler and "here." not in handler
    assert "rel" not in handler  # Streamlit's rel="noreferrer" stays


def test_a_tabs_content_fades_in_with_the_motion_tokens_only_where_motion_is_welcome(tmp_path, monkeypatch):
    """A change of tab fades the new panel in, by opacity alone so no chart or table moves, and not
    at all where the device asks for less motion. A redraw keeps the panel, so nothing replays
    unless something above the tabs appears or goes (checked in a browser when this was built)."""
    from streamlit.testing.v1 import AppTest

    import config

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "finance.db")
    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
    [style] = [element.value for element in page.markdown if element.value.startswith("<style>")]
    assert "--motion-long: 380ms;" in style and "--motion-ease:" in style
    fade = ("@media (prefers-reduced-motion: no-preference) {[data-testid='stTabPanel']"
            " {animation: pf-tab-fade var(--motion-long) var(--motion-ease);}}")
    assert fade in style and style.count("animation:") == 1
    assert "@keyframes pf-tab-fade {from {opacity: 0;} to {opacity: 1;}}" in style
