"""Real Chromium rendering checks, offline and independent of Test5 accounts."""

from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

from app.qa_agent.verification.halftime_banner import HALFTIME_BANNER_PROBE

_PIXEL = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="
_PLAYER = f"""
    <style>
    body {{ margin: 0 }}
    .roomLiveVideo, .roomHalfTimeBanner, img {{ width: 100%; height: 190px }}
    .roomLiveVideo {{ position: relative }}
    .roomHalfTimeBanner {{ position: absolute; inset: 0 }}
    .mark {{ position: absolute; right: 8px; bottom: 8px }}
    </style>
    <div class="roomLiveVideo">
        <video></video>
        <div class="roomHalfTimeBanner">
            <img src="{_PIXEL}">
            <span class="mark">Halftime AD</span>
        </div>
    </div>
"""


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def page(chromium: Browser) -> Iterator[Page]:
    context = chromium.new_context(offline=True)
    try:
        tab = context.new_page()
        tab.set_content(_PLAYER)
        yield tab
    finally:
        context.close()


@pytest.mark.parametrize("width", [390, 1440])
def test_rendered_banner_does_not_need_an_exact_asset_url_or_decoded_stream(page: Page, width: int):
    page.set_viewport_size({"width": width, "height": 820})
    snapshot = page.evaluate(HALFTIME_BANNER_PROBE)
    assert snapshot["foreground"] and snapshot["visible_players"] == 1
    banner, = snapshot["banners"]
    assert banner["image_loaded"] and banner["at_front"] and banner["label_present"]
    assert banner["center_image_loaded"] and not banner["loading_text_present"]
    assert banner["rect"] == {"x": 0, "y": 0, "width": width, "height": 190}
    assert page.locator("video").evaluate("v => v.readyState") == 0
    assert _PIXEL not in str(snapshot) and "Halftime AD" not in str(snapshot)
    page.locator(".roomHalfTimeBanner").evaluate("e => e.remove()")
    observation = page.evaluate(HALFTIME_BANNER_PROBE)
    assert observation == {"foreground": True, "visible_players": 1, "banners": []}


@pytest.mark.parametrize(
    "css",
    [
        ".roomHalfTimeBanner { display: none }",
        ".roomLiveVideo { visibility: hidden }",
        "body { opacity: 0 }",
        ".roomLiveVideo { transform: translateY(-120%) }",
        ".roomHalfTimeBanner { transform: translateY(110%) }",
        ".roomHalfTimeBanner { width: 0 }",
        ".roomLiveVideo { height: 0; overflow: hidden }",
    ],
)
def test_clipped_or_hidden_banner_has_no_visible_area(page: Page, css: str):
    page.add_style_tag(content=css)
    assert page.evaluate(HALFTIME_BANNER_PROBE)["banners"] == []


def test_covering_dialog_and_unloaded_image_are_distinct_from_foreground_artwork(page: Page):
    page.locator("img").evaluate("e => e.removeAttribute('src')")
    page.evaluate("""() => {
        const blocker = document.createElement('div');
        blocker.style.cssText = 'position:fixed;inset:0;background:black;z-index:9999';
        document.body.append(blocker);
    }""")
    banner, = page.evaluate(HALFTIME_BANNER_PROBE)["banners"]
    assert banner["label_present"] and not banner["image_loaded"] and not banner["at_front"]


def test_halftime_label_and_icon_can_be_visible_while_the_ad_is_still_loading(page: Page):
    page.add_style_tag(content="img { position:absolute; bottom:8px; right:8px; width:32px; height:16px }")
    page.locator(".roomHalfTimeBanner").evaluate(
        "e => e.insertAdjacentHTML('afterbegin', '<div>AD LOADING...</div>')"
    )
    banner, = page.evaluate(HALFTIME_BANNER_PROBE)["banners"]
    assert banner["at_front"] and banner["image_loaded"] and banner["label_present"]
    assert banner["loading_text_present"] and not banner["center_image_loaded"]
    assert "AD LOADING" not in str(banner)


def test_banner_elsewhere_cannot_stand_in_for_player_observation(page: Page):
    page.locator(".roomLiveVideo").evaluate("e => e.replaceWith(...e.children)")
    assert page.evaluate(HALFTIME_BANNER_PROBE) == {"foreground": True, "visible_players": 0, "banners": []}
    page.evaluate("""() => {
        document.body.className = 'roomLive';
        const box = document.createElement('div');
        box.className = 'roomLiveVideo';
        document.body.prepend(box);
    }""")
    assert len(page.evaluate(HALFTIME_BANNER_PROBE)["banners"]) == 1
    page.locator(".roomLiveVideo").evaluate("e => e.after(e.cloneNode())")
    assert not page.evaluate(HALFTIME_BANNER_PROBE)["banners"]
