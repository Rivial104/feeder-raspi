"""Browser smoke test: the real page in headless Chromium against the app in --sim mode.

Catches what static checks cannot: JavaScript errors at run time, a WebSocket that never
connects, broken buttons. Skipped when Playwright or its Chromium is not installed:
    .venv/bin/pip install playwright && .venv/bin/python -m playwright install chromium
Screenshots go to $FEEDER_SCREENSHOTS (if set), for a quick visual check.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.e2e


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def app_url(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    port = _free_port()
    config = data / "feeder.toml"
    config.write_text(
        f'[web]\nport = {port}\n[storage]\ndata_dir = "{data}"\n'
        '[capture]\nactive_hours = ""\ncapture_interval_s = 0.5\n'
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "feeder", "--sim", "--config", str(config)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{url}/api/state", timeout=0.5)
                break
            except OSError:
                if proc.poll() is not None:
                    pytest.fail(f"app exited: {proc.stderr.read()[-2000:]}")
                time.sleep(0.1)
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # browser binary not installed
            pytest.skip(f"Chromium for Playwright is not available: {exc}")
        yield b
        b.close()


def _open(browser, url, **context_args):
    context = browser.new_context(**context_args)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
    page.on(
        "console",
        lambda msg: (
            errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None
        ),
    )
    page.goto(url)
    return context, page, errors


def _shot(page, name: str) -> None:
    folder = os.environ.get("FEEDER_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


def _run(page, line: str) -> None:
    box = page.locator("#terminal .term-input")
    box.fill(line)
    box.press("Enter")


def test_page_connects_without_errors(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 1400, "height": 900})
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_function(
            "document.querySelector('#conn-text').textContent.includes('connected')",
            timeout=10_000,
        )
        # the camera picture arrives and the overlay goes away
        page.wait_for_function(
            "document.querySelector('#camera img').naturalWidth > 0", timeout=10_000
        )
        page.wait_for_function(
            "document.querySelector('#camera .overlay').hidden === true", timeout=10_000
        )
        page.wait_for_timeout(1500)  # let the status panel fill
        _shot(page, "desktop")
        assert errors == []
    finally:
        context.close()


def test_terminal_commands_history_and_highlight(browser, app_url):
    context, page, errors = _open(browser, app_url)
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        _run(page, "help")
        page.wait_for_selector("#terminal .tok-cmd", timeout=5_000)  # commands highlighted
        _run(page, "status")
        page.wait_for_function(
            "document.querySelector('#terminal').textContent.includes('stm clock')",
            timeout=5_000,
        )
        box = page.locator("#terminal .term-input")
        box.press("ArrowUp")
        assert box.input_value() == "status"  # the last command, not the one before
        box.press("ArrowUp")
        assert box.input_value() == "help"
        box.press("ArrowDown")
        assert box.input_value() == "status"
        assert errors == []
    finally:
        context.close()


def test_gallery_buttons(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 1400, "height": 900})
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        toolbar = page.locator("#camera .toolbar button:visible")
        assert toolbar.all_inner_texts() == ["Fullscreen", "Captures", "Stats"]
        page.wait_for_timeout(3000)  # fake camera motion -> captures -> fake "bird" tags
        page.get_by_role("button", name="Captures").click()
        page.wait_for_selector(".gallery", state="visible", timeout=5_000)
        page.locator(".gallery-tabs").get_by_role("button", name="Birds").click()
        page.wait_for_selector(".gallery img", timeout=10_000)
        page.wait_for_timeout(800)
        _shot(page, "gallery-birds")
        assert "Birds" in page.locator(".gallery").inner_text()

        # Photo viewer: the boxes can be hidden to look at the bird itself.
        page.locator(".gallery-cell").first.click()
        box = page.locator(".gallery-photo .gallery-box").first
        box.wait_for(state="visible", timeout=5_000)
        page.get_by_role("button", name="Hide boxes").click()
        box.wait_for(state="hidden", timeout=2_000)
        _shot(page, "viewer-no-boxes")
        page.keyboard.press("ArrowRight")  # the choice stays while browsing
        page.wait_for_timeout(300)
        assert page.get_by_role("button", name="Show boxes").is_visible()
        page.keyboard.press("b")
        page.locator(".gallery-photo .gallery-box").first.wait_for(state="visible", timeout=2_000)
        page.locator(".gallery-photo").click()  # tapping the photo toggles too
        page.locator(".gallery-photo .gallery-box").first.wait_for(state="hidden", timeout=2_000)

        page.keyboard.press("Escape")  # back to the grid
        page.keyboard.press("Escape")  # close the gallery
        page.wait_for_selector(".gallery", state="hidden", timeout=5_000)
        assert errors == []
    finally:
        context.close()


def test_phone_layout_fits_the_screen(browser, app_url):
    context, page, errors = _open(
        browser, app_url, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_timeout(1500)
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        _shot(page, "phone")
        assert overflow <= 1, f"page is {overflow}px wider than the phone screen"
        assert errors == []
    finally:
        context.close()


def test_stats_view(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 1400, "height": 900})
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_timeout(4000)  # fake camera motion -> captures -> fake "bird" tags
        page.get_by_role("button", name="Stats").click()
        page.wait_for_selector(".stats", state="visible", timeout=5_000)
        assert "Bird visits" in page.locator(".stats").inner_text()
        # at least one visit -> a non-zero column in the time-of-day chart
        page.wait_for_selector(".stats-hourly .stats-bar", timeout=15_000)
        height = page.locator(".stats-hourly .stats-bar").first.evaluate("e => e.offsetHeight")
        assert height > 0
        page.locator(".stats-hourly .stats-slot").nth(0).hover()
        _shot(page, "stats")
        for days in ("7", "30", "14"):
            page.locator(".stats .stats-range", has_text=days).click()
            page.wait_for_selector(".stats-chart", timeout=5_000)
        page.get_by_role("button", name="Table").click()
        page.wait_for_selector(".stats table", timeout=5_000)
        page.keyboard.press("Escape")
        page.wait_for_selector(".stats", state="hidden", timeout=5_000)
        assert errors == []
    finally:
        context.close()


def test_species_labelling(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 390, "height": 844})
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_timeout(3000)  # fake camera motion -> captures -> fake "bird" tags
        page.get_by_role("button", name="Captures").click()
        page.wait_for_selector(".gallery", state="visible", timeout=5_000)
        page.get_by_role("button", name="Label birds").click()
        picker = page.locator(".gallery .gallery-species").first
        picker.wait_for(state="visible", timeout=10_000)
        picker.fill("zieba")
        page.get_by_text("Zięba", exact=False).first.wait_for(state="visible", timeout=5_000)
        assert "Zięba" in page.locator(".gallery .gallery-option").first.inner_text()
        assert "Fringilla coelebs" in page.locator(".gallery .gallery-option").first.inner_text()
        picker.fill("bogat")
        page.locator(".gallery .gallery-option").first.wait_for(state="visible", timeout=5_000)
        assert (
            "Bogatka (Parus major)" in page.locator(".gallery .gallery-option").first.inner_text()
        )
        picker.press("Enter")
        page.wait_for_function(
            "document.querySelector('.gallery .gallery-save').textContent.includes('saved')",
            timeout=5_000,
        )
        _shot(page, "labeling")
        resp = page.request.get(f"{app_url}/api/captures?filter=birds")
        assert resp.ok
        labels = [lab for c in resp.json()["captures"] for lab in c.get("labels", [])]
        assert any(lab["species"] == "parus_major" for lab in labels)
        stats = page.request.get(f"{app_url}/api/labels").json()
        assert stats["labeled_captures"] >= 1
        assert errors == []
    finally:
        context.close()


def test_species_tab(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 1400, "height": 900})
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_timeout(3000)  # fake camera motion -> captures -> fake "bird" tags
        birds = page.request.get(f"{app_url}/api/captures?filter=birds").json()["captures"]
        assert birds, "no bird captures yet"
        for capture in birds[:2]:
            box = next(d["box"] for d in capture["detections"] if d["label"] == "bird")
            resp = page.request.put(
                f"{app_url}/api/captures/{capture['id']}/labels",
                data={"labels": [{"box": box, "species": "sitta_europaea"}]},
            )
            assert resp.ok
        expected = page.request.get(f"{app_url}/api/labels").json()["photos_per_species"]

        page.get_by_role("button", name="Captures").click()
        page.wait_for_selector(".gallery", state="visible", timeout=5_000)
        page.locator(".gallery-tabs").get_by_role("button", name="Species").click()
        row = page.locator(".gallery-sp-row", has_text="Kowalik")
        row.wait_for(state="visible", timeout=5_000)
        assert row.locator(".gallery-sp-count").inner_text() == str(expected["sitta_europaea"])
        assert page.locator(".gallery-sp-row").count() == len(expected)
        assert "select a species" in page.locator(".gallery-empty").inner_text()

        page.locator(".gallery-sp-select").select_option("sitta_europaea")
        page.wait_for_selector(".gallery-cell", timeout=5_000)
        assert page.locator(".gallery-cell").count() == expected["sitta_europaea"]
        tags = page.locator(".gallery-cell .gallery-tag").all_inner_texts()
        assert tags and all(t == "Kowalik" for t in tags)
        assert page.locator(".gallery-sp-row.active").inner_text().startswith("Kowalik")
        _shot(page, "species-tab")

        page.locator(".gallery-cell").first.click()
        page.wait_for_selector(".gallery-photo", timeout=5_000)
        page.keyboard.press("Escape")
        page.locator(".gallery-sp-select").select_option("")
        page.wait_for_selector(".gallery-cell", state="detached", timeout=5_000)
        assert errors == []
    finally:
        context.close()


def test_labelling_several_birds_one_by_one(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 1400, "height": 900})

    # The fake detector finds one bird: add a second one to every photo in the labelling queue.
    def two_birds(route):
        response = route.fetch()
        data = response.json()
        for capture in data["captures"]:
            if any(d["label"] == "bird" for d in capture["detections"]):
                capture["detections"].append(
                    {"label": "bird", "score": 0.8, "box": [0.05, 0.05, 0.2, 0.3]}
                )
        route.fulfill(response=response, json=data)

    page.route("**/api/captures?*filter=unlabeled*", two_birds)
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_timeout(3000)  # fake camera motion -> captures -> fake "bird" tags
        page.get_by_role("button", name="Captures").click()
        page.wait_for_selector(".gallery", state="visible", timeout=5_000)
        page.get_by_role("button", name="Label birds").click()
        pickers = page.locator(".gallery .gallery-species")
        pickers.nth(1).wait_for(state="visible", timeout=10_000)
        capture = page.locator(".gallery-viewer-bar a.btn").get_attribute("download")

        # Labelling zooms in on the first bird.
        assert page.locator(".gallery-photo.cropped").is_visible()
        assert page.get_by_role("button", name="Whole photo").is_visible()
        assert page.locator(".gallery-row.active .gallery-swatch").inner_text() == "1"
        first_crop = page.locator(".gallery-photo .gallery-canvas").get_attribute("style")
        _shot(page, "labelling-zoom-1")

        pickers.nth(0).fill("bogat")
        page.locator(".gallery .gallery-option").first.wait_for(state="visible", timeout=5_000)
        pickers.nth(0).press("Enter")
        page.wait_for_function(
            "document.querySelector('.gallery .gallery-save').textContent.includes('saved')",
            timeout=5_000,
        )
        page.wait_for_timeout(800)  # longer than the auto-advance delay

        # Still the same photo: bird 1 keeps its label, bird 2 is next and zoomed in on.
        assert page.locator(".gallery-viewer-bar a.btn").get_attribute("download") == capture
        assert "Bogatka" in pickers.nth(0).input_value()
        assert page.locator(".gallery-row.active .gallery-swatch").inner_text() == "2"
        assert page.locator(".gallery-photo .gallery-canvas").get_attribute("style") != first_crop
        _shot(page, "labelling-zoom-2")

        page.keyboard.press("z")  # whole photo and back
        page.locator(".gallery-photo.cropped").wait_for(state="detached", timeout=2_000)
        page.get_by_role("button", name="Zoom", exact=True).click()
        page.locator(".gallery-photo.cropped").wait_for(state="visible", timeout=2_000)

        pickers.nth(1).fill("zieba")
        page.locator(".gallery .gallery-option").first.wait_for(state="visible", timeout=5_000)
        pickers.nth(1).press("Enter")
        page.wait_for_function(
            f"(document.querySelector('.gallery-viewer-bar a.btn').download !== '{capture}')"
            " || document.querySelector('.gallery-viewer').hidden",
            timeout=5_000,
        )
        capture_id = int(capture.removeprefix("feeder-").removesuffix(".jpg"))
        found = page.request.get(f"{app_url}/api/captures?limit=1&before={capture_id + 1}").json()
        labels = next(c["labels"] for c in found["captures"] if c["id"] == capture_id)
        assert sorted(lab["species"] for lab in labels) == ["fringilla_coelebs", "parus_major"]
        assert errors == []
    finally:
        context.close()


def test_favorites_star_and_best_tab(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 1400, "height": 900})
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_timeout(3000)  # fake camera motion -> captures
        page.get_by_role("button", name="Captures").click()
        page.wait_for_selector(".gallery", state="visible", timeout=5_000)
        page.locator(".gallery .gallery-cell").first.click()
        star = page.locator(".gallery-photo .gallery-fav")
        star.wait_for(state="visible", timeout=5_000)
        assert star.inner_text() == "☆"
        box = star.bounding_box()
        photo = page.locator(".gallery-photo").bounding_box()
        assert box["x"] - photo["x"] < 20 and box["y"] - photo["y"] < 20  # top left corner
        capture = page.locator(".gallery-viewer-bar a.btn").get_attribute("download")
        capture_id = int(capture.removeprefix("feeder-").removesuffix(".jpg"))

        star.click()
        page.wait_for_function(
            "document.querySelector('.gallery-photo .gallery-fav').textContent === '★'"
        )
        # the star is not a tap on the photo: the boxes stay visible
        assert "no-boxes" not in page.locator(".gallery-stage").get_attribute("class")
        page.wait_for_function(
            f"fetch('/api/captures?filter=best').then(r => r.json())"
            f".then(d => d.captures.some(c => c.id === {capture_id}))",
            timeout=5_000,
        )
        _shot(page, "favorite-on")
        page.get_by_role("button", name="Back").click()
        assert page.locator(".gallery .gallery-cell .gallery-fav-mark").count() >= 1

        page.get_by_role("button", name="★ Best").click()
        page.wait_for_function(
            "document.querySelectorAll('.gallery .gallery-cell').length === 1", timeout=5_000
        )
        assert page.locator(".gallery-title").inner_text() == "Best"
        page.locator(".gallery .gallery-cell").first.click()
        star.wait_for(state="visible", timeout=5_000)
        assert star.inner_text() == "★"
        page.keyboard.press("f")  # F toggles it too
        page.wait_for_function(
            "document.querySelector('.gallery-photo .gallery-fav').textContent === '☆'"
        )
        page.wait_for_function(
            "fetch('/api/captures?filter=best').then(r => r.json())"
            ".then(d => d.captures.length === 0)",
            timeout=5_000,
        )
        assert errors == []
    finally:
        context.close()


def test_labelling_from_any_tab_moves_on(browser, app_url):
    context, page, errors = _open(browser, app_url, viewport={"width": 1400, "height": 900})
    try:
        page.wait_for_selector('#conn[data-state="open"]', timeout=10_000)
        page.wait_for_timeout(3000)  # fake camera motion -> captures -> fake "bird" tags
        page.get_by_role("button", name="Captures").click()
        page.wait_for_selector(".gallery", state="visible", timeout=5_000)
        page.get_by_role("button", name="Birds", exact=True).click()
        page.wait_for_timeout(500)
        tiles = page.locator(".gallery .gallery-cell:not(:has(.gallery-check))")
        tiles.first.wait_for(state="visible", timeout=5_000)
        tiles.first.click()
        picker = page.locator(".gallery .gallery-species").first
        picker.wait_for(state="visible", timeout=5_000)
        first = page.locator(".gallery-viewer-bar a.btn").get_attribute("download")
        picker.fill("bogat")
        page.locator(".gallery .gallery-option").first.wait_for(state="visible", timeout=5_000)
        picker.press("Enter")
        # not in "Label birds" mode, yet the viewer moves on to the next photo to label
        page.wait_for_function(
            f"document.querySelector('.gallery-viewer-bar a.btn').download !== '{first}'",
            timeout=5_000,
        )
        assert page.locator(".gallery .gallery-species").first.input_value() == ""

        # correcting a photo that was labelled already keeps it on screen
        page.get_by_role("button", name="Back").click()
        done = page.locator(
            ".gallery .gallery-cell:has(img[alt]):has(.gallery-check)"
        ).first
        done.click()
        picker.wait_for(state="visible", timeout=5_000)
        again = page.locator(".gallery-viewer-bar a.btn").get_attribute("download")
        picker.fill("zieba")
        page.locator(".gallery .gallery-option").first.wait_for(state="visible", timeout=5_000)
        picker.press("Enter")
        page.wait_for_function(
            "document.querySelector('.gallery .gallery-save').textContent.includes('saved')",
            timeout=5_000,
        )
        page.wait_for_timeout(800)  # longer than the auto-advance delay
        assert page.locator(".gallery-viewer-bar a.btn").get_attribute("download") == again
        assert errors == []
    finally:
        context.close()
