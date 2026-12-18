"""Site-wide parts (#116): header tabs, page titles, the skip link, and error pages."""

from test_auth import make_admin, site  # noqa: F401 (fixture)


def test_header_tabs_mark_the_current_page(site):  # noqa: F811
    admin = make_admin(site)
    board = admin.get("/").text
    assert '<a class="skip-link" href="#main">Skip to content</a>' in board and '<main id="main"' in board
    assert '<a class="tab" href="/" aria-current="page">Scoreboard</a>' in board
    assert '<a class="tab" href="/admin">Admin</a>' in board

    devices = admin.get("/admin").text
    assert "<title>Devices · " in devices
    assert '<a class="tab" href="/admin" aria-current="page">Admin</a>' in devices
    assert '<a class="tab" href="/" >' not in devices and '<a class="tab" href="/">Scoreboard</a>' in devices
    # The admin sub-menu uses the same tabs, with the current one marked.
    assert '<a class="tab" href="/admin" aria-current="page">Devices</a>' in devices
    assert '<a class="tab" href="/admin/board">Board settings</a>' in devices
    config = admin.get("/admin/config").text
    assert '<a class="tab" href="/admin/config" aria-current="page">Configuration</a>' in config
    assert '<a class="tab" href="/admin" aria-current="page">Admin</a>' in config


def test_wrong_addresses_get_the_message_page(site):  # noqa: F811
    admin = make_admin(site)
    r = admin.get("/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
    assert "Page not found" in r.text and "nothing at this address" in r.text
    assert 'href="/">Back to the scoreboard</a>' in r.text and '{"detail"' not in r.text

    r = admin.get("/teams/99-9999")
    assert r.status_code == 404 and "no team 99-9999 on the board" in r.text and "Check the number" in r.text

    # Scripts and the API still get JSON.
    r = admin.get("/api/nope")
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}
    r = admin.get("/nope", headers={"HX-Request": "true"})
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}


def test_analysis_has_one_main_button_and_collection_controls_in_a_box(site):  # noqa: F811
    admin = make_admin(site)
    page = admin.get("/analysis").text
    assert 'class="button primary" href="/analysis/seasons' not in page
    assert '<button type="submit" class="primary">Set</button>' not in page
