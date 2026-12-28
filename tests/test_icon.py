"""Tests for icon.py: the app's icon, drawn without a browser."""

import os
import struct

import icon


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    return struct.unpack(">II", data[16:24])


def test_the_icon_is_a_png_of_the_size_asked_for():
    assert png_size(icon.draw(64)) == (64, 64)


def test_the_icon_is_a_ring_on_a_rounded_square():
    size = 180
    assert icon.pixel(1, 1, size)[3] == 0  # the rounded corner is see-through
    assert icon.pixel(size / 2, size / 2, size)[:3] == icon.BACKGROUND  # the ring's hole
    assert icon.pixel(size / 2, size * 0.8, size)[:3] == icon.RING  # the ring, at six o'clock
    assert icon.pixel(size * 0.79, size / 2, size)[:3] == icon.SLICE  # the light slice, at three


def test_the_tab_and_home_screen_icons_have_no_clear_pixel():
    """Safari puts white behind a tab icon's clear pixels, so the rounded square showed in a white
    box there: the tab's and the home screen's icons are the square filled to the edge, with no
    alpha channel at all, like seanbattey.com's and Job Search's home-screen icons, which Safari
    shows as they are. The Desktop app's rounded square keeps its clear corners."""
    import io

    from PIL import Image

    assert icon.pixel(0.5, 0.5, 64, square=True)[3] == 255  # a corner, filled
    # Lighter at the top, as Job Search's icon is: Safari drew a white outline around the flat
    # square in its tab bar, and none around this.
    top, bottom = icon.pixel(32, 0.5, 64, square=True), icon.pixel(32, 63.5, 64, square=True)
    assert top[:3] != bottom[:3] and sum(top[:3]) > sum(bottom[:3])
    assert all(abs(a - b) <= 1 for a, b in zip(top[:3], icon.TOP))
    assert all(abs(a - b) <= 1 for a, b in zip(bottom[:3], icon.BACKGROUND))
    assert icon.pixel(0.5, 0.5, 64)[3] == 0  # the Desktop app's rounded square keeps its clear corner
    for size in (icon.FAVICON_SIZE, icon.TOUCH_SIZE):
        image = Image.open(io.BytesIO(icon.draw(size, square=True)))
        assert image.mode == "RGB" and image.size == (size, size)
        assert image.getpixel((0, 0)) == icon.TOP  # the top corner, filled with the lighter brown
        assert image.getpixel((0, size - 1)) == icon.BACKGROUND  # the bottom one, the site's brown
    rounded = Image.open(io.BytesIO(icon.draw(64)))
    assert rounded.mode == "RGBA" and rounded.getpixel((0, 0))[3] == 0


def test_the_iconset_has_every_size_macos_wants(tmp_path, monkeypatch):
    # Only the names and the sizes asked for matter here; drawing them all takes half a minute.
    monkeypatch.setattr(icon, "draw", lambda size, square=False: str((size, square)).encode())
    icon.write_iconset(tmp_path / "icon.iconset")
    names = sorted(path.name for path in (tmp_path / "icon.iconset").iterdir())
    assert "icon_16x16.png" in names and "icon_512x512@2x.png" in names and len(names) == 12
    assert (tmp_path / "icon.iconset" / "icon_512x512@2x.png").read_bytes() == b"(1024, False)"
    assert (tmp_path / "icon.iconset" / "icon_16x16.png").read_bytes() == b"(16, False)"


def test_the_tab_icon_changes_only_this_copy_s_streamlit_not_the_files_uv_links_it_to(tmp_path):
    """uv hard-links a package's files from its cache into each environment, so writing in place
    would change Streamlit for every other project too."""
    cache, static = tmp_path / "cache", tmp_path / "static"
    cache.mkdir()
    static.mkdir()
    was = {"favicon.png": b"Streamlit's", "apple-touch-icon.png": b"another icon",
           "index.html": b'<link rel="shortcut icon" href="./favicon.png" />'}
    for name, data in was.items():
        (cache / name).write_bytes(data)
        (cache / name).chmod(0o640)
        os.link(cache / name, static / name)
    assert icon.install_favicon(static)
    assert {name: (cache / name).read_bytes() for name in was} == was
    assert all((static / name).read_bytes() != data for name, data in was.items())
    assert {(static / name).stat().st_mode for name in was} == {(cache / "index.html").stat().st_mode}
    assert sorted(path.name for path in static.iterdir()) == sorted(was)  # nothing left beside them
