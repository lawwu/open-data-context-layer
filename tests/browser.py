"""Optional live browser checks. Run with a disposable test database and Playwright as described in docs/developing.md."""
import os

import pytest

from odcl import users
from test_regressions import TABLE, build, change_one_column, competing_write, import_v17, sync_history
from test_server import GOLD

pytest_plugins = ["test_server"]

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        with p.chromium.launch(channel=os.getenv("ODCL_TEST_BROWSER")) as browser:
            yield browser


@pytest.fixture
def web(browser, serve):
    errors = []
    page = browser.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(5000)
    yield page, serve()
    page.close()
    assert not errors


def ready(page, title):
    page.locator("main:not([aria-busy]) h1").filter(has_text=title).wait_for()


@pytest.mark.parametrize("fail", [False, True])
def test_navigation_owns_render_and_sidebar_errors_are_retriable(web, catalog, fail):
    page, url = web
    # Simulate a transport that still settles after its signal was cancelled.
    page.add_init_script("""const real = window.fetch;
        window.fetch = async (path, options) => {
          if (!path.startsWith('/v1/tables/page?')) return real(path, options);
          const response = await real(path, {...options, signal: undefined});
          await new Promise(resolve => {
            window.releaseTable = resolve;
            document.documentElement.dataset.tableReady = "yes";
          });
          document.documentElement.dataset.cancelled = String(options.signal.aborted);
          if (window.failTables) throw new Error("Late failure");
          return response;
        };""")
    page.goto(url + "/#/tables")
    page.locator("html[data-table-ready]").wait_for()
    page.get_by_role("link", name="Projects", exact=True).click()
    ready(page, "Projects")
    page.evaluate("fail => { window.failTables = fail; releaseTable(); }", fail)
    page.locator("html[data-cancelled=true]").wait_for()
    ready(page, "Projects")
    page.route("**/diff", lambda r: r.fulfill(status=503, json={"error": {"message": "Offline"}}), times=1)
    page.goto(url + "/#/entry/table:" + GOLD)
    ready(page, GOLD)
    page.get_by_text("Changes unavailable.", exact=False).wait_for()
    page.get_by_role("button", name="Retry", exact=True).click()
    page.locator('[aria-label="Changes"] table').wait_for()


def test_mobile_navigation_scroll_and_focus(web, catalog):
    page, url = web
    for width in (360, 390, 768):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(url + "/#/tables")
        ready(page, "Tables")
        region = page.get_by_role("region", name="Tables, usage and measurements")
        region.focus()
        assert region.evaluate("node => node === document.activeElement")
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        page.get_by_role("button", name="Menu").click()
        page.get_by_role("link", name="Runs", exact=True).click()
        ready(page, "Runs")
        for route, title in [("/entry/table:", GOLD), ("/lineage/table:", "Lineage of")]:
            page.goto(url + "/#" + route + GOLD)
            ready(page, title)
            assert page.locator(".graph .node.focus").evaluate("""async focus => {
              await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
              const r = focus.getBoundingClientRect(), box = focus.closest('.graph').getBoundingClientRect();
              return r.left >= box.left && r.right <= box.right;
            }""")
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def test_project_comparison_is_separate_from_general_history(web, catalog):
    change_one_column(catalog)
    page, url = web
    page.goto(url)
    page.get_by_role("link", name="breaking", exact=False).first.click()
    comparison = page.locator(".comparison")
    comparison.get_by_text("INT → STRING", exact=False).wait_for()
    assert "weekly" in comparison.inner_text()
    page.get_by_role("heading", name="History", exact=True).wait_for()
    page.goto(url + "/#/lineage/table:" + TABLE)
    page.get_by_text("No lineage is recorded", exact=False).wait_for()
    assert not page.get_by_placeholder("Highlight…").count()
    page.get_by_role("link", name=TABLE).click()
    ready(page, TABLE)
    page.keyboard.press("Control+k")
    page.get_by_label("Find data or a command").fill("metrics")
    page.locator(".palette-pane .palette-title").wait_for()
    assert "null" not in page.locator(".palette-pane").inner_text()
    page.keyboard.press("Escape")


def test_account_cancel_create_revoke(web, catalog):
    page, url = web
    page.goto(url)
    page.get_by_role("link", name="Sign in", exact=True).wait_for()
    users.add(catalog, "reader", "reader")
    token = users.make_token(catalog, "reader", "initial")["token"]
    page.evaluate("t => sessionStorage.setItem('odcl-token', t)", token)
    page.goto(url + "/#/account")
    make = page.get_by_role("button", name="Make an API token")
    page.once("dialog", lambda dialog: dialog.dismiss())
    make.click()
    assert len(users.tokens(catalog, "reader")) == 1
    page.once("dialog", lambda dialog: dialog.accept("extra"))
    make.click()
    row = page.get_by_role("row").filter(has_text="extra")
    row.wait_for()
    assert page.locator(".notice pre").count() == 1
    page.route("**/revoke", lambda r: r.fulfill(status=503, json={"error": {"message": "Offline"}}), times=1)
    row.get_by_role("button", name="Revoke").click()
    page.get_by_text("Could not revoke", exact=False).wait_for()
    row.get_by_role("button", name="Revoke").click()
    row.wait_for(state="detached")
    assert len(users.tokens(catalog, "reader")) == 1


def test_browse_continues_and_filters_remain_shareable(web, catalog):
    for i in range(102):
        catalog.put("table", {"path": f"demo.data.sample{i:03}", "layer": "example"})
    page, url = web
    for route in ("tables?layer=example", "search?q=sample&kind=table&layer=example"):
        page.goto(url + "/#/" + route)
        if route.startswith("tables"):
            page.get_by_role("link", name="Next →").first.click()
            ready(page, "Tables")
            assert "page=2" in page.url
        else:
            page.get_by_text("First 100", exact=False).wait_for()
            page.get_by_role("button", name="Show more").click()
        page.get_by_role("link", name="demo.data.sample101").wait_for()
        assert "layer=example" in page.url
        assert not page.get_by_role("button", name="Show more").count()


def test_conflict_is_visible_on_both_traces(web, catalog):
    build(catalog)
    import_v17(catalog)
    sync_history(catalog, extra=[competing_write("1788314398000")])
    page, url = web
    page.goto(url + "/#/model/staffing-forecast/v17")
    for i in range(2):
        page.get_by_role("alert").filter(has_text="other-writer").wait_for()
        assert "Every link" not in page.locator("main").inner_text()
        if i == 0:
            page.locator('a[href^="#/dataset/"]').first.click()
            ready(page, "frozen")
