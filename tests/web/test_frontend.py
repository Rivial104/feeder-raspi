"""Static checks of the browser code (no browser or Node.js in the test environment)."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from feeder.web.server import STATIC_DIR, WebContext, create_app
from tests.support import ConsoleRig

JS_DIR = STATIC_DIR / "js"
JS_FILES = sorted(JS_DIR.glob("*.js"))
INDEX = (STATIC_DIR / "index.html").read_text()


@pytest.fixture
def client(tmp_path):
    rig = ConsoleRig(tmp_path)
    ctx = WebContext(service=rig.service, console=rig.console, bus=rig.bus, events=rig.events)
    return TestClient(create_app(ctx))


def test_every_asset_in_index_is_served(client):
    assets = re.findall(r'(?:href|src)="(/static/[^"]+)"', INDEX)
    assert assets, "index.html references no assets"
    for path in assets:
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache"
        if path.endswith(".js"):
            assert response.headers["content-type"].startswith("text/javascript"), path
        if path.endswith(".css"):
            assert response.headers["content-type"].startswith("text/css"), path


def test_expected_modules_exist():
    names = {p.name for p in JS_FILES}
    assert {"main.js", "ws.js", "terminal.js", "status.js", "camera.js", "gallery.js"} <= names


def exports_of(path: Path) -> set[str]:
    text = path.read_text()
    return set(re.findall(r"export\s+(?:async\s+)?(?:class|function|const|let)\s+(\w+)", text))


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_imports_resolve(path):
    for names, target in re.findall(r'import\s*\{([^}]*)\}\s*from\s*"([^"]+)"', path.read_text()):
        assert target.startswith("./"), f"{path.name}: only relative imports are possible"
        module = JS_DIR / target[2:]
        assert module.exists(), f"{path.name}: {target} not found"
        exported = exports_of(module)
        for name in (n.strip() for n in names.split(",") if n.strip()):
            assert name in exported, f"{path.name}: {name} is not exported by {target}"


def test_element_ids_used_by_main_exist():
    main = (JS_DIR / "main.js").read_text()
    for element_id in re.findall(r'getElementById\("([^"]+)"\)', main):
        assert f'id="{element_id}"' in INDEX, element_id


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_no_html_injection_sinks(path):
    # Log messages and actors come from users: text must go through textContent.
    text = strip_js(path.read_text())  # comments may mention them
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in text, f"{path.name} uses {sink}"


def strip_js(text: str) -> str:
    """Remove comments, strings, template literals and regex literals (roughly)."""
    out = []
    i, n = 0, len(text)
    last_significant = ""
    while i < n:
        c = text[i]
        two = text[i : i + 2]
        if two == "//":
            i = text.find("\n", i)
            i = n if i < 0 else i
            continue
        if two == "/*":
            end = text.find("*/", i + 2)
            assert end >= 0, "unterminated block comment"
            i = end + 2
            continue
        if c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                elif c != "`" and text[j] == "\n":
                    raise AssertionError(f"unterminated string near: {text[i : i + 40]!r}")
                j += 1
            assert j < n, f"unterminated string near: {text[i : i + 40]!r}"
            out.append('""')
            last_significant = '"'
            i = j + 1
            continue
        if c == "/" and (last_significant == "" or last_significant in "(,=:[!&|?{};"):
            j = i + 1
            in_class = False
            while j < n and (text[j] != "/" or in_class):
                if text[j] == "\\":
                    j += 1
                elif text[j] == "[":
                    in_class = True
                elif text[j] == "]":
                    in_class = False
                elif text[j] == "\n":
                    raise AssertionError(f"unterminated regex near: {text[i : i + 40]!r}")
                j += 1
            out.append("/r/")
            last_significant = "/"
            i = j + 1
            continue
        out.append(c)
        if not c.isspace():
            last_significant = c
        i += 1
    return "".join(out)


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_brackets_balance(path):
    # A cheap syntax sanity check: (), [] and {} must nest correctly outside strings.
    code = strip_js(path.read_text())
    pairs = {")": "(", "]": "[", "}": "{"}
    stack = []
    for line_no, line in enumerate(code.splitlines(), 1):
        for c in line:
            if c in "([{":
                stack.append((c, line_no))
            elif c in pairs:
                assert stack and stack[-1][0] == pairs[c], f"{path.name}:{line_no}: unmatched {c}"
                stack.pop()
    assert not stack, f"{path.name}: unclosed {stack[-1][0]} from line {stack[-1][1]}"


def test_css_braces_balance():
    for path in sorted((STATIC_DIR / "css").glob("*.css")):
        text = re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.S)
        assert text.count("{") == text.count("}"), path.name
