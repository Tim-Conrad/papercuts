"""Browser check of the widget and the JS API.

Run: uv run --no-project --with playwright python3 test/browser/check_widget.py
It starts test/browser/harness.js (fake GitHub, relay, test page) and drives Chromium at 412 and 1440 px.
"""
import json
import os
import re
import subprocess
import urllib.parse
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
failures = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def control(base, path):
    with urllib.request.urlopen(base + path) as r:
        return json.loads(r.read())


WIDGET = "document.querySelector('papercuts-widget')"
SHADOW = WIDGET + "?.shadowRoot"


def ready(page):
    page.wait_for_function(f"window.papercuts && {SHADOW}?.querySelector('.tab')")


def issues(ctl):
    return control(ctl, "/mode?m=ok")["issues"]


def v2_base_checks(browser, ctl, page_url, width):
    """Widget v0.2 base: languages, hide hook, drag, dialogs, Ctrl+Enter, redacted queue, download, place."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860}, accept_downloads=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    page.goto(page_url + "?lang=de")
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    check(f"{width}: German labels", host.locator("button.send").inner_text() == "Senden", host.locator("button.send").inner_text())
    check(f"{width}: people get one input, no kind chips", host.locator(".kinds").count() == 0 and host.locator("textarea").count() == 1)

    page.goto(page_url)
    ready(page)
    page.evaluate("window.papercutsHidden = () => true")
    page.wait_for_function(f"{SHADOW}.querySelector('.tab').hidden === true", timeout=3000)
    check(f"{width}: hide hook hides the tab", True)
    page.evaluate("window.papercutsHidden = () => false")
    page.wait_for_function(f"{SHADOW}.querySelector('.tab').hidden === false", timeout=3000)

    tab = host.locator(".tab")
    box = tab.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 - 150, steps=8)
    page.mouse.up()
    moved = tab.bounding_box()["y"]
    check(f"{width}: drag moves the tab", moved < box["y"] - 100, f"{box['y']} -> {moved}")
    check(f"{width}: drag does not open the panel", host.locator(".panel").is_hidden())
    page.reload()
    ready(page)
    check(f"{width}: tab position kept after reload", abs(host.locator(".tab").bounding_box()["y"] - moved) < 3)
    page.evaluate("localStorage.removeItem('papercuts-pos-v1')")

    page.click("#open-dlg")
    page.keyboard.press("Alt+Shift+P")
    page.wait_for_function(f"{WIDGET}.parentElement?.id === 'dlg'", timeout=3000)
    host.locator("textarea").click()
    host.locator("textarea").fill("Dialog report " + str(width))
    check(f"{width}: panel inside modal dialog is usable", host.locator("textarea").input_value() == "Dialog report " + str(width))
    check(f"{width}: dialog stays open", page.evaluate("document.getElementById('dlg').open"))
    before = len(issues(ctl))
    host.locator("textarea").press("Control+Enter")
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')")
    check(f"{width}: Ctrl+Enter sends", len(issues(ctl)) == before + 1)
    host.locator("button.close").click()
    page.click("#close-dlg")
    page.wait_for_function(f"{WIDGET}.parentElement === document.documentElement", timeout=3000)
    check(f"{width}: widget moves back after the dialog closes", True)

    page.evaluate("location.hash = 'far'; window.scrollTo(0, 600)")
    page.wait_for_timeout(200)
    r = page.evaluate("papercuts.report({kind: 'ux', text: 'place check ' + innerWidth, from: 'human'})")
    body = issues(ctl)[-1]["body"]
    marker = re.search(r"<!-- papercut-place: (\S+) -->", body)
    place = json.loads(urllib.parse.unquote(marker.group(1))) if marker else {}
    check(f"{width}: place has hash, scroll and viewport", place.get("hash") == "#far" and place.get("scrollY", 0) > 0 and place.get("viewport", {}).get("width") == width, str(place))

    control(ctl, "/mode?m=redirect")
    page.evaluate("papercuts.report({kind: 'bug', text: 'password=hunter2 in the log ' + innerWidth, from: 'human'})")
    stored = page.evaluate("""new Promise((ok) => { const q = indexedDB.open('papercuts-queue-v1', 1);
        q.onsuccess = () => { const g = q.result.transaction('reports').objectStore('reports').getAll(); g.onsuccess = () => ok(JSON.stringify(g.result)); }; })""")
    check(f"{width}: queue stores redacted text", "hunter2" not in stored and "[redacted]" in stored, stored[:200])
    control(ctl, "/mode?m=ok")
    page.evaluate("papercuts.flush()")

    page.goto(page_url + "?papercuts=download")
    ready(page)
    host.locator(".tab").click()
    check(f"{width}: download mode button", host.locator("button.send").inner_text() == "Download report", host.locator("button.send").inner_text())
    host.locator("textarea").fill("offline report " + str(width))
    n_before = len(issues(ctl))
    with page.expect_download() as dl:
        host.locator("button.send").click()
    saved = json.loads(Path(dl.value.path()).read_text())
    ok = subprocess.run(["node", "--input-type=module", "-e",
                         "import { normalizeReport } from './src/format.js'; const p = JSON.parse(process.argv[1]); process.exit(normalizeReport(p.report, p.from).ok ? 0 : 1);",
                         json.dumps(saved)], cwd=ROOT).returncode == 0
    check(f"{width}: downloaded file is a valid report", ok and saved.get("from") == "human", str(saved)[:200])
    check(f"{width}: download mode sends nothing", len(issues(ctl)) == n_before)
    check(f"{width}: no page errors in v0.2 checks", not errors, "; ".join(errors))
    ctx.close()


def sheet_checks(browser, ctl, page_url, width):
    """Drawing sheet with pen and pins, screen capture and voice buttons."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    check(f"{width}: no mark button before a picture is picked", host.locator("button.mark-pic").is_hidden())
    host.locator("button.pick").click()
    page.locator("#pic").click()
    host.locator(".marktools button.done").click()
    check(f"{width}: mark button after picking a picture", host.locator("button.mark-pic").is_visible())
    host.locator("button.mark-pic").click()
    canvas = host.locator(".sheet canvas")
    canvas.wait_for(state="visible", timeout=3000)
    b = canvas.bounding_box()
    def at(fx, fy):
        return b["x"] + b["width"] * fx, b["y"] + b["height"] * fy
    for y in (0.3, 0.6):
        page.mouse.move(*at(0.2, y)); page.mouse.down(); page.mouse.move(*at(0.7, y), steps=6); page.mouse.up()
    host.locator(".sheet button.tool-pin").click()
    for fx in (0.3, 0.8):
        page.mouse.click(*at(fx, 0.5))
    pins = host.locator(".sheet .pins input")
    check(f"{width}: two pins with text fields", pins.count() == 2, str(pins.count()))
    host.locator(".sheet button.undo").click()
    check(f"{width}: undo removes the last mark", pins.count() == 1, str(pins.count()))
    page.mouse.click(*at(0.8, 0.5))
    pins.nth(0).fill("too dark")
    pins.nth(1).fill("cut off")
    host.locator(".sheet button.done").click()
    check(f"{width}: sheet closes and the panel shows the picture", host.locator(".sheet").is_hidden() and host.locator(".panel img.preview").is_visible())
    host.locator("textarea").fill(f"marked picture {width}")
    before = len(issues(ctl))
    host.locator("button.send").click()
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')", timeout=10000)
    st = control(ctl, "/mode?m=ok")
    body = st["issues"][-1]["body"] if len(st["issues"]) > before else ""
    check(f"{width}: issue has the picture and the pins", "![papercut](" in body and "1. too dark" in body and "2. cut off" in body, body[:300])
    check(f"{width}: uploaded file is a PNG", st["uploads"] and st["uploads"][-1] == "89504e470d0a1a0a", str(st["uploads"][-1:]))
    check(f"{width}: panel forgets the picture after sending", host.locator(".panel img.preview").is_hidden())
    host.locator("button.another").click()
    if width > 800:
        check(f"{width}: mark screen offered on desktop", host.locator("button.mark-screen").is_visible())
    check(f"{width}: no page errors in sheet checks", not errors, "; ".join(errors))
    ctx.close()

    touch = browser.new_context(viewport={"width": width, "height": 860}, has_touch=True, is_mobile=width < 800)
    page = touch.new_page()
    page.add_init_script("delete window.SpeechRecognition; delete window.webkitSpeechRecognition;")
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    if width < 800:
        check(f"{width}: mark screen hidden on touch", host.locator("button.mark-screen").is_hidden())
    check(f"{width}: microphone hidden without speech API", host.locator("button.mic").is_hidden())
    touch.close()


def small_tab_checks(browser, ctl, page_url, width):
    """On a touch screen the tab is a small sign: no label, a target of 44 px, and a name with the number."""
    control(ctl, "/mode?m=ok")
    touch = browser.new_context(viewport={"width": width, "height": 860}, has_touch=True, is_mobile=True)
    page = touch.new_page()
    page.goto(page_url)
    ready(page)
    tab = page.locator("papercuts-widget").locator(".tab")
    name = tab.get_attribute("aria-label")
    check(f"{width}: touch: the tab has no visible label", tab.locator(".label").is_hidden())
    box = tab.bounding_box()
    check(f"{width}: touch: the target of the tab is at least 44 px", box["width"] >= 44 and box["height"] >= 44, str(box))
    check(f"{width}: touch: the tab stays small", box["width"] <= 48 and box["height"] <= 72, str(box))
    check(f"{width}: touch: the tab keeps its name", "Report a papercut" in name, name)

    control(ctl, "/mode?m=down")
    page.evaluate("papercuts.report({kind: 'bug', text: 'waits for the relay ' + innerWidth, from: 'human'})")
    page.wait_for_function(f"{SHADOW}.querySelector('.tab .count').textContent === '1'", timeout=5000)
    name = tab.get_attribute("aria-label")
    check(f"{width}: touch: the name of the tab tells the reports that wait", "1 waiting" in name, name)
    check(f"{width}: touch: the number is visible", tab.locator(".count").is_visible())
    control(ctl, "/mode?m=ok")
    tab.tap()
    check(f"{width}: touch: a tap opens the panel", page.locator("papercuts-widget").locator(".panel").is_visible())
    touch.close()

    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    page.goto(page_url)
    ready(page)
    check(f"{width}: mouse: the tab keeps its label", page.locator("papercuts-widget").locator(".tab .label").is_visible())
    ctx.close()


def list_checks(browser, ctl, page_url, width):
    """The list of open papercuts in the panel: replies, badge, go to place."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(page_url + "#far")
    ready(page)
    page.evaluate("window.scrollTo(0, 700)")
    r = page.evaluate("papercuts.report({kind: 'ux', text: 'list check ' + innerWidth, from: 'human'})")
    n = r.get("issue")
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    host.locator("button.list").click()
    items = host.locator(".items li")
    titles = items.all_inner_texts()
    check(f"{width}: list shows the open papercuts", any(f"list check {width}" in x for x in titles), str(titles)[:200])
    page.evaluate("history.replaceState(null, '', location.pathname); window.scrollTo(0, 0)")
    host.locator(f".items li[data-issue='{n}'] button.goto").click()
    page.wait_for_timeout(300)
    check(f"{width}: go to place restores hash and scroll", page.evaluate("location.hash") == "#far" and page.evaluate("scrollY") > 300, page.evaluate("location.hash + ' ' + scrollY"))

    control(ctl, f"/comment?n={n}&text=Fixed+in+abc1234")
    page.reload()
    ready(page)
    page.wait_for_function(f"{SHADOW}.querySelector('.tab .replies')?.textContent.trim().length > 0", timeout=5000)
    check(f"{width}: badge shows a new reply", True)
    host.locator(".tab").click()
    host.locator("button.list").click()
    reply = host.locator(f".items li[data-issue='{n}'] .reply").inner_text()
    check(f"{width}: list shows the reply text", "Fixed in abc1234" in reply, reply)
    page.reload()
    ready(page)
    page.wait_for_timeout(800)
    check(f"{width}: badge clears after the list was opened", host.locator(".tab .replies").inner_text().strip() == "")

    evil = urllib.parse.quote("x\n\n<!-- papercut-place: " + urllib.parse.quote(json.dumps({"url": "javascript:window.__pwned=1", "hash": ""})) + " -->\n")
    control(ctl, "/inject?body=" + evil)
    page.reload()
    ready(page)
    host.locator(".tab").click()
    host.locator("button.list").click()
    item = host.locator(".items li", has_text="injected")
    if item.locator("button.goto").count():
        item.locator("button.goto").click()
        page.wait_for_timeout(300)
    check(f"{width}: go to place never runs a javascript: URL", page.evaluate("window.__pwned") is None)
    host.locator("button.close").click() if host.locator("button.close").is_visible() else None

    page.goto(page_url)
    ready(page)
    page.click("#open-dlg")
    page.keyboard.press("Alt+Shift+P")
    page.wait_for_function(f"{WIDGET}.parentElement?.id === 'dlg'", timeout=3000)
    host.locator("button.pick").click()
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    check(f"{width}: Esc in pick mode keeps the dialog open", page.evaluate("document.getElementById('dlg').open"))
    check(f"{width}: Esc in pick mode returns to the panel", host.locator(".panel").is_visible())
    host.locator("button.close").click()
    page.click("#close-dlg")

    # A noisy picture as large as the sheet allows: its PNG is far above 8 MB.
    page.evaluate("""(() => { const c = document.createElement('canvas'); c.width = 2000; c.height = 2000; const x = c.getContext('2d');
        const d = x.createImageData(2000, 2000); for (let i = 0; i < d.data.length; i++) d.data[i] = (Math.random() * 256) | 0; x.putImageData(d, 0, 0);
        const img = document.createElement('img'); img.id = 'noise'; img.width = 200; img.height = 200; img.src = c.toDataURL('image/png'); document.body.prepend(img); })()""")
    page.wait_for_function("document.getElementById('noise').complete")
    host.locator(".tab").click()
    host.locator("button.pick").click()
    page.locator("#noise").click()
    host.locator(".marktools button.done").click()
    host.locator("button.mark-pic").click()
    host.locator(".sheet button.done").click()
    host.locator("textarea").fill(f"noisy picture {width}")
    before = len(issues(ctl))
    host.locator("button.send").click()
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.length > 0 && !{SHADOW}.querySelector('.status').textContent.includes('…')", timeout=60000)
    st = host.locator(".status").inner_text()
    check(f"{width}: a picture above 8 MB still sends the report", len(issues(ctl)) == before + 1 and "#" in st, st)
    host.locator("button.close").click()

    control(ctl, "/mode?m=nolist")
    page.reload()
    ready(page)
    page.wait_for_timeout(800)
    host.locator(".tab").click()
    check(f"{width}: no list button when the relay refuses the list", host.locator("button.list").is_hidden())
    control(ctl, "/mode?m=ok")
    check(f"{width}: no page errors in list checks", not errors, "; ".join(errors))
    ctx.close()


def parity_checks(browser, ctl, page_url, width):
    """Features ported from anmerkung: Smaller after Parent, fullscreen, all storage keys."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(page_url + "?storage=all")
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    host.locator("button.pick").click()
    page.locator("#buy").click()
    check(f"{width}: Smaller is off before Larger", host.locator(".marktools button.child").is_disabled())
    host.locator(".marktools button.parent").click()
    host.locator(".marktools button.done").click()
    check(f"{width}: Larger goes up", "card" in host.locator(".marklist li").first.inner_text())
    host.locator("button.pick").click()
    host.locator(".marktools button.child").click()
    host.locator(".marktools button.done").click()
    check(f"{width}: Smaller goes back down", "buy" in host.locator(".marklist li").first.inner_text())

    page.evaluate("localStorage.setItem('theme', 'dark'); localStorage.setItem('deck', 'k12'); localStorage.setItem('room-code', 'SECRET-ROOM')")
    page.evaluate("papercuts.report({kind: 'ux', text: 'storage all ' + innerWidth, from: 'human'})")
    body = issues(ctl)[-1]["body"]
    check(f"{width}: storage * sends all keys but the skipped ones", "k12" in body and "dark" in body and "SECRET-ROOM" not in body, body[:400])
    host.locator("button.close").click()

    page.evaluate("document.getElementById('tall').requestFullscreen()")
    page.wait_for_function("document.fullscreenElement && document.fullscreenElement.id === 'tall'", timeout=3000)
    page.wait_for_function(f"{WIDGET}.parentElement?.id === 'tall'", timeout=3000)
    check(f"{width}: widget moves into the fullscreen element", True)
    page.evaluate("document.exitFullscreen()")
    page.wait_for_function(f"{WIDGET}.parentElement === document.documentElement", timeout=3000)
    check(f"{width}: widget moves back after fullscreen", True)
    check(f"{width}: no page errors in parity checks", not errors, "; ".join(errors))
    ctx.close()


def v022_checks(browser, ctl, page_url, width):
    """Closed papercuts in the list, own strings for a language, replay steps."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("""window.papercutsStrings = { fr: { send: 'Envoyer', close: 'Fermer' } };
        window.papercutsReplay = () => [{ click: '#open-dlg' }];""")
    page.goto(page_url + "?lang=fr")
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    check(f"{width}: a site can add a language", host.locator("button.send").inner_text() == "Envoyer")
    check(f"{width}: missing strings fall back to English", host.locator("button.pick").inner_text() == "Mark")
    r = page.evaluate("papercuts.report({kind: 'ux', text: 'steps check ' + innerWidth, from: 'human'})")
    body = issues(ctl)[-1]["body"]
    marker = re.search(r"<!-- papercut-place: (\S+) -->", body)
    place = json.loads(urllib.parse.unquote(marker.group(1))) if marker else {}
    check(f"{width}: place carries the replay steps", place.get("steps") == [{"click": "#open-dlg"}], str(place.get("steps")))
    control(ctl, f"/close?n={r['issue']}&fix=done+in+abc1234")
    page.reload()
    ready(page)
    host.locator(".tab").click()
    host.locator("button.list").click()
    item = host.locator(f".items li[data-issue='{r['issue']}']")
    txt = item.inner_text() if item.count() else ""
    check(f"{width}: list shows a recently closed papercut with its fix", "done in abc1234" in txt and item.get_attribute("class") == "closed", txt)
    check(f"{width}: no page errors in v0.2.2 checks", not errors, "; ".join(errors))
    ctx.close()
    # Papercut #17: only a fixed papercut in the list. The button names it, it does not say "0 open".
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    fixed_only = {"ok": True, "repo": "Tim-Conrad/shop", "items": [{"issue": 9, "state": "closed", "closedAt": "2026-11-12T10:00:00Z", "fix": "done",
        "kind": "ux", "from": "human", "title": "fixed one", "url": "https://github.com/x/y/issues/9", "created": "2026-11-11T10:00:00Z",
        "where": "", "place": None, "plus": 0, "replyCount": 1, "replies": [{"at": "2026-11-12T10:00:00Z", "text": "Fixed: done"}]}]}
    both = {**fixed_only, "items": fixed_only["items"] + [{**fixed_only["items"][0], "issue": 10, "state": "open", "replyCount": 0, "replies": []}]}
    for data, want in ((fixed_only, ["1 fixed"]), (both, ["1 open", "1 fixed"])):
        page.unroute("**/list?**")
        page.route("**/list?**", lambda route, _req, d=data: route.fulfill(status=200, content_type="application/json",
            headers={"access-control-allow-origin": page_url.split("/", 3)[0] + "//" + page_url.split("/", 3)[2], "access-control-allow-credentials": "true"}, body=json.dumps(d)))
        page.goto(page_url)
        ready(page)
        host = page.locator("papercuts-widget")
        host.locator(".tab").click()
        page.wait_for_timeout(300)
        label = host.locator("button.list").inner_text() if host.locator("button.list").is_visible() else "(hidden)"
        check(f"{width}: list button says {' and '.join(want)}", all(w in label for w in want) and "0 open" not in label, label)
    ctx.close()


V03_CONFIG = json.dumps({
    "kinds": ["ux", "bug", "idea"],
    "fields": [{"id": "expected", "label": "What did you expect?", "required": True}, {"id": "device", "label": "Device", "options": ["phone", "desktop"]}],
    "presets": [{"kind": "ux", "text": "Too small to tap"}, {"kind": "bug", "text": "This does not load"}],
    "labels": ["area:web"],
})

FAKE_SPEECH = """
class FakeSpeech { constructor() { this.lang = ''; }
  start() { window.__speechLang = this.lang; if (this.used) return; this.used = true; setTimeout(() => {
    const r = (t, f) => { const a = [{ transcript: t }]; a.isFinal = f; return a; };
    this.onresult && this.onresult({ resultIndex: 0, results: [r('the menu', false)] });
    this.onresult && this.onresult({ resultIndex: 0, results: [r('the menu covers the button', true)] });
    this.onend && this.onend(); }, 60); }
  stop() { this.onend && this.onend(); } }
window.SpeechRecognition = FakeSpeech; window.webkitSpeechRecognition = FakeSpeech;
"""


def v03_checks(browser, ctl, page_url, width):
    """Ticket config in the widget, open(draft), shortcuts, deep link, two-finger press, voice first on phones."""
    control(ctl, "/mode?m=ok")
    control(ctl, "/config?json=" + urllib.parse.quote(V03_CONFIG))
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(page_url + "?shortcut=ctrl%2Bk")
    ready(page)
    host = page.locator("papercuts-widget")
    page.keyboard.press("Control+k")
    check(f"{width}: custom shortcut opens the panel", host.locator(".panel").is_visible())
    check(f"{width}: no voice-first button with a mouse", host.locator("button.speak").is_hidden())
    check(f"{width}: no kind chips even with a config", host.locator(".kinds").count() == 0)
    check(f"{width}: presets show as chips", host.locator(".presets button").count() == 2)
    host.locator(".presets button", has_text="Too small to tap").click()
    check(f"{width}: a preset fills the text", host.locator("textarea").input_value() == "Too small to tap")
    check(f"{width}: fields are not shown to people", host.locator(".fields").count() == 0)
    before = len(issues(ctl))
    host.locator("button.send").click()
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')", timeout=10000)
    issue = issues(ctl)[-1]
    names = [l["name"] for l in issue["labels"]]
    check(f"{width}: a person is not blocked by a required field", len(issues(ctl)) == before + 1)
    check(f"{width}: the preset kind and the config labels go into the issue", "kind:ux" in names and "area:web" in names, str(names))
    host.locator("button.close").click()
    page.evaluate("papercuts.open({ kind: 'idea', text: 'A dark mode for the cart', fields: { expected: 'Dark colors', device: 'desktop' } })")
    check(f"{width}: open(draft) fills the panel", host.locator(".panel").is_visible() and host.locator("textarea").input_value() == "A dark mode for the cart")
    host.locator("button.send").click()
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')", timeout=10000)
    issue = issues(ctl)[-1]
    check(f"{width}: draft kind and fields go into the issue", "**What did you expect?** Dark colors" in issue["body"] and any(l["name"] == "kind:idea" for l in issue["labels"]), issue["body"][:300])
    host.locator("button.close").click()

    page.goto(page_url + "#papercut")
    ready(page)
    page.wait_for_timeout(300)
    check(f"{width}: #papercut opens the panel", host.locator(".panel").is_visible())
    check(f"{width}: #papercut is removed from the URL", page.evaluate("location.hash") == "")
    check(f"{width}: no page errors in v0.3 checks", not errors, "; ".join(errors))
    ctx.close()

    phone = browser.new_context(viewport={"width": width, "height": 860}, has_touch=True, is_mobile=width < 800)
    page = phone.new_page()
    page.add_init_script(FAKE_SPEECH)
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    page.evaluate("""(() => {
      const t = (id, x, y) => new Touch({ identifier: id, target: document.body, clientX: x, clientY: y });
      const a = [t(1, 100, 300), t(2, 160, 300)];
      document.body.dispatchEvent(new TouchEvent('touchstart', { touches: a, targetTouches: a, changedTouches: a, bubbles: true }));
    })()""")
    page.wait_for_timeout(800)
    check(f"{width}: a long press with two fingers opens the panel", host.locator(".panel").is_visible())
    page.evaluate("document.body.dispatchEvent(new TouchEvent('touchend', { touches: [], bubbles: true }))")
    check(f"{width}: voice first on a touch screen", host.locator("button.speak").is_visible())
    host.locator("button.speak").click()
    page.wait_for_timeout(400)
    check(f"{width}: speech fills the text", host.locator("textarea").input_value() == "the menu covers the button", host.locator("textarea").input_value())
    check(f"{width}: speech uses the page language", page.evaluate("window.__speechLang") == "en", str(page.evaluate("window.__speechLang")))
    phone.close()
    control(ctl, "/config?json=")


# Each start() says the next phrase and ends, as Chrome does after a short pause.
# Without a phrase, it ends with "no-speech" after 5 s, as Chrome does.
PAUSING_SPEECH = """
window.__phrases = ['the menu', 'covers the button']; window.__starts = 0;
class PausingSpeech { constructor() { this.lang = ''; }
  start() { window.__starts++; const said = window.__phrases.shift();
    if (said) { setTimeout(() => { const a = [{ transcript: said }]; a.isFinal = true;
      this.onresult && this.onresult({ resultIndex: 0, results: [a] }); this.onend && this.onend(); }, 50); }
    else { this.timer = setTimeout(() => { this.onerror && this.onerror({ error: 'no-speech' }); this.onend && this.onend(); }, 5000); } }
  stop() { clearTimeout(this.timer); this.onend && this.onend(); } }
window.SpeechRecognition = PausingSpeech; window.webkitSpeechRecognition = PausingSpeech;
"""


def speech_checks(browser, ctl, page_url, width):
    """A pause to think does not end speech input. Tap stop or 10 s of silence ends it."""
    def open_speech(phrases):
        ctx = browser.new_context(viewport={"width": width, "height": 860}, has_touch=True, is_mobile=width < 800)
        page = ctx.new_page()
        page.clock.install()
        page.add_init_script(PAUSING_SPEECH + f"window.__phrases = {json.dumps(phrases)};")
        page.goto(page_url)
        ready(page)
        host = page.locator("papercuts-widget")
        host.locator(".tab").click()
        host.locator("button.speak").click()
        return ctx, page, host

    pressed = lambda host: host.locator("button.speak").get_attribute("aria-pressed")
    ctx, page, host = open_speech(["the menu", "covers the button"])
    page.clock.run_for(500)
    check(f"{width}: speech continues after a pause", host.locator("textarea").input_value() == "the menu covers the button", host.locator("textarea").input_value())
    page.clock.run_for(6000)
    check(f"{width}: speech still listens after 6 s of silence", pressed(host) == "true", str(pressed(host)))
    page.clock.run_for(6000)
    check(f"{width}: speech stops after 10 s of silence", pressed(host) == "false", str(pressed(host)))
    check(f"{width}: no warning when words came in", "heard nothing" not in host.locator(".status").inner_text(), host.locator(".status").inner_text())
    ctx.close()

    ctx, page, host = open_speech(["the menu"])
    page.clock.run_for(500)
    host.locator("button.speak").click()
    starts = page.evaluate("window.__starts")
    page.clock.run_for(12000)
    check(f"{width}: tap stop ends speech at once", pressed(host) == "false" and page.evaluate("window.__starts") == starts, f"{pressed(host)} {starts} {page.evaluate('window.__starts')}")
    ctx.close()

    ctx, page, host = open_speech([])
    page.clock.run_for(12000)
    check(f"{width}: silence from the start ends with a plain message", pressed(host) == "false" and "heard nothing" in host.locator(".status").inner_text(), host.locator(".status").inner_text())
    ctx.close()


# Each start() records the language. The first start says "the menu", the next "covers the button";
# then it listens until stop(), as Chrome does while the person speaks.
LANG_SPEECH = """
window.__langs = []; window.__phrases = ['the menu', 'covers the button'];
class LangSpeech { constructor() { this.lang = ''; }
  start() { window.__langs.push(this.lang); const said = window.__phrases.shift();
    if (said) setTimeout(() => { const a = [{ transcript: said }]; a.isFinal = true; this.onresult && this.onresult({ resultIndex: 0, results: [a] }); }, 30); }
  stop() { setTimeout(() => this.onend && this.onend(), 10); } }
window.SpeechRecognition = LangSpeech; window.webkitSpeechRecognition = LangSpeech;
"""


def lang_checks(browser, ctl, page_url, width):
    """DE or EN next to the microphone: the default, one tap, kept on the device, a switch while listening."""
    control(ctl, "/mode?m=ok")
    checked = lambda scope: scope.locator(".langs button[aria-checked='true']").get_attribute("data-lang")

    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script(LANG_SPEECH)
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    bar = host.locator(".fieldbar")
    check(f"{width}: language choice next to the microphone", bar.locator(".langs").is_visible() and bar.locator(".langs button").count() == 2)
    check(f"{width}: first speech language from the page", checked(bar) == "en", str(checked(bar)))
    host.locator("button.mic").click()
    page.wait_for_timeout(150)
    bar.locator(".langs button[data-lang='de']").click()
    page.wait_for_timeout(200)
    check(f"{width}: a switch while listening starts again in German", page.evaluate("window.__langs") == ["en", "de-DE"], str(page.evaluate("window.__langs")))
    check(f"{width}: the switch keeps listening", host.locator("button.mic").get_attribute("aria-pressed") == "true")
    check(f"{width}: the switch keeps the words", host.locator("textarea").input_value() == "the menu covers the button", host.locator("textarea").input_value())
    check(f"{width}: the choice shows at once", checked(bar) == "de", str(checked(bar)))
    host.locator("button.mic").click()
    page.wait_for_timeout(100)
    check(f"{width}: the choice stays on the device", page.evaluate("localStorage.getItem('papercuts-speech-lang-v1')") == "de")
    page.reload()
    ready(page)
    host.locator(".tab").click()
    check(f"{width}: the choice is kept after a reload", checked(host.locator(".fieldbar")) == "de")
    host.locator("button.mic").click()
    page.wait_for_timeout(100)
    check(f"{width}: speech starts in the kept language", page.evaluate("window.__langs") == ["de-DE"], str(page.evaluate("window.__langs")))
    check(f"{width}: no page errors in language checks", not errors, "; ".join(errors))
    ctx.close()

    ctx = browser.new_context(viewport={"width": width, "height": 860}, locale="en-US")
    page = ctx.new_page()
    page.goto(page_url + "?lang=de")
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    check(f"{width}: data-lang=de makes German the first choice", checked(host.locator(".fieldbar")) == "de", str(checked(host.locator(".fieldbar"))))
    check(f"{width}: the choice has a German name", host.locator(".fieldbar .langs").get_attribute("aria-label") == "Sprache der Spracheingabe")
    ctx.close()

    phone = browser.new_context(viewport={"width": width, "height": 860}, has_touch=True, is_mobile=width < 800)
    page = phone.new_page()
    page.add_init_script(LANG_SPEECH)
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    wrap = host.locator(".speakwrap")
    langs, speak = wrap.locator(".langs"), host.locator("button.speak")
    check(f"{width}: voice first: the choice sits beside the speak button", langs.is_visible() and host.locator(".fieldbar .langs").is_hidden())
    page.wait_for_timeout(400)  # the sheet slides up first
    lb, sb = langs.bounding_box(), speak.bounding_box()
    beside = lb["x"] >= sb["x"] + sb["width"] and lb["y"] < sb["y"] + sb["height"] and lb["y"] + lb["height"] > sb["y"]
    check(f"{width}: the choice is right of the speak button", beside, f"{lb} {sb}")
    check(f"{width}: the language buttons are large enough to tap", lb["height"] >= 32, str(lb))
    langs.locator("button[data-lang='de']").click()
    speak.click()
    page.wait_for_timeout(100)
    check(f"{width}: voice first speaks in the chosen language", page.evaluate("window.__langs") == ["de-DE"], str(page.evaluate("window.__langs")))
    langs.locator("button[data-lang='en']").click()
    page.wait_for_timeout(200)
    check(f"{width}: voice first switches while listening", page.evaluate("window.__langs") == ["de-DE", "en"] and speak.get_attribute("aria-pressed") == "true", str(page.evaluate("window.__langs")))
    check(f"{width}: no horizontal scroll with the choice", not page.evaluate("document.documentElement.scrollWidth > innerWidth"))
    phone.close()


def active_in_widget(page):
    return page.evaluate("(() => { const r = document.querySelector('papercuts-widget').shadowRoot; const a = r.activeElement; return a ? (a.className || a.localName) : null; })()")


def review_checks(browser, ctl, page_url, width):
    """Findings of the UX review: focus, Esc, success view, kinds, login state, voice errors, shortcuts."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    warns = []
    page.on("console", lambda m: warns.append(m.text) if m.type == "warning" else None)
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    tab = host.locator(".tab")
    check(f"{width}: tab says it is collapsed", tab.get_attribute("aria-expanded") == "false")
    check(f"{width}: tab names its shortcut", tab.get_attribute("aria-keyshortcuts") == "Alt+Shift+P")
    tab.click()
    check(f"{width}: tab says it is expanded", tab.get_attribute("aria-expanded") == "true")
    check(f"{width}: panel is a modal dialog", host.locator(".panel").get_attribute("aria-modal") == "true")
    check(f"{width}: hidden tab is out of the tab order", page.evaluate("document.querySelector('papercuts-widget').shadowRoot.querySelector('.tab').inert") is True)
    check(f"{width}: no element attached without a tap", host.locator(".marks").is_hidden())
    check(f"{width}: shortcuts are shown in the panel", host.locator(".shortcuts").is_visible() and "Alt+Shift+P" in host.locator(".shortcuts").inner_text())
    check(f"{width}: copy-link button exists", host.locator(".shortcuts button.copylink").count() == 1)
    host.locator("button.send").focus()
    for _ in range(30):
        page.keyboard.press("Tab")
        if active_in_widget(page) is None:
            break
    check(f"{width}: Tab stays inside the panel", active_in_widget(page) is not None, str(active_in_widget(page)))
    page.mouse.click(5, 5)
    page.keyboard.press("Escape")
    check(f"{width}: Esc closes the panel after a click on the page", host.locator(".panel").is_hidden())

    tab.click()
    host.locator("textarea").fill(f"review success view {width}")
    host.locator("button.send").click()
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')", timeout=10000)
    body = issues(ctl)[-1]
    check(f"{width}: no kind chosen files as other", any(l["name"] == "kind:other" for l in body["labels"]), str([l["name"] for l in body["labels"]]))
    check(f"{width}: success view hides the form and the send button", host.locator(".form-area").is_hidden() and host.locator("button.send").is_hidden() and host.locator("button.another").is_visible())
    host.locator("button.another").click()
    check(f"{width}: report another shows the form again", host.locator("textarea").is_visible() and host.locator("button.send").is_visible() and host.locator(".status").inner_text() == "")
    host.locator("button.close").click()
    page.locator("#buy").click()
    page.keyboard.press("Alt+Shift+P")
    check(f"{width}: the last tapped element attaches itself", host.locator(".marks").is_visible() and "buy" in host.locator(".marklist").inner_text().lower(), host.locator(".marklist").inner_text())
    host.locator("button.close").click()
    ctx.close()

    control(ctl, "/mode?m=loggedout")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    page.goto(page_url)
    page.wait_for_function(f"{SHADOW}?.querySelector('.tab')", timeout=5000)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    check(f"{width}: logged out shows a log-in hint", "log in" in host.locator(".status").inner_text().lower(), host.locator(".status").inner_text())
    ctx.close()

    control(ctl, "/mode?m=nostatus")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    warns = []
    page.on("console", lambda m: warns.append(m.text) if m.type == "warning" else None)
    page.goto(page_url)
    page.wait_for_timeout(1200)
    check(f"{width}: relay down logs a warning", any("papercuts" in w and "not reachable" in w for w in warns), str(warns))
    ctx.close()
    control(ctl, "/mode?m=ok")

    phone = browser.new_context(viewport={"width": width, "height": 860}, has_touch=True, is_mobile=width < 800)
    page = phone.new_page()
    page.add_init_script("class F{start(){setTimeout(()=>{this.onerror&&this.onerror({error:'not-allowed'});this.onend&&this.onend();},30)} stop(){}}; window.SpeechRecognition=F; window.webkitSpeechRecognition=F;")
    page.goto(page_url + "?lang=de")
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    check(f"{width}: touch open focuses no text field", active_in_widget(page) != "textarea" if active_in_widget(page) else True, str(active_in_widget(page)))
    host.locator("button.speak").click()
    page.wait_for_timeout(200)
    st = host.locator(".status").inner_text()
    check(f"{width}: a blocked microphone gives a plain message", "Mikrofon" in st and "not-allowed" not in st, st)
    sizes = page.evaluate("""(() => { const r = document.querySelector('papercuts-widget').shadowRoot;
        return [...r.querySelectorAll('.kinds button, button.pick, button.close, button.send')].map(b => Math.round(b.getBoundingClientRect().height)); })()""")
    check(f"{width}: touch targets are at least 44 px", min(sizes) >= 44, str(sizes))
    phone.close()


def frames(page):
    return page.evaluate("document.querySelector('papercuts-widget').shadowRoot.querySelectorAll('.marklayer .mframe').length")


def mark_checks(browser, ctl, page_url, width):
    """Mark mode: several elements, regions, notes, renumbering, the issue and replay data."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    host.locator(".tab").click()
    host.locator("button.pick").click()
    check(f"{width}: mark mode shows its toolbar and hides the panel", host.locator(".marktools").is_visible() and host.locator(".panel").is_hidden())
    page.locator("#buy").click()
    page.locator("#title").click()
    check(f"{width}: two taps make two numbered marks", frames(page) == 2 and host.locator(".marktools .done .bubble").inner_text() == "2")
    page.locator("#buy").click()
    check(f"{width}: a second tap removes a mark", frames(page) == 1)
    page.locator("#buy").click()
    host.locator(".marktools button.tool-box").click()
    page.mouse.move(300, 520); page.mouse.down(); page.mouse.move(420, 620, steps=5); page.mouse.up()
    check(f"{width}: a dragged box is a third mark", frames(page) == 3, str(frames(page)))
    host.locator(".marktools button.tool-draw").click()
    page.locator("#long").click()
    check(f"{width}: draw asks for a picture", "picture" in host.locator(".marktools .tip").inner_text().lower())
    host.locator(".marktools button.done").click()
    rows = host.locator(".marklist li")
    check(f"{width}: the panel lists three marks", rows.count() == 3, str(rows.count()))
    check(f"{width}: frames stay on the page while the panel is open", frames(page) == 3)
    check(f"{width}: note fields open on demand", rows.nth(1).locator("input").is_hidden())
    rows.nth(1).locator("button.addnote").click()
    rows.nth(1).locator("input").fill("this heading")
    rows.nth(0).locator("button.remove-mark").click()
    check(f"{width}: removing renumbers the marks", rows.count() == 2 and rows.nth(0).locator(".num").inner_text() == "1" and rows.nth(0).locator("input").input_value() == "this heading")
    host.locator("textarea").fill(f"marks check {width}")
    host.locator("button.send").click()
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')", timeout=10000)
    body = issues(ctl)[-1]["body"]
    check(f"{width}: the issue lists the marks with notes", "**Marked**" in body and "1. `button#buy` “Buy” — this heading" in body and "2. a region of 120×100 px" in body, json.dumps(body[:500]))
    marker = re.search(r"<!-- papercut-place: (\S+) -->", body)
    place = json.loads(urllib.parse.unquote(marker.group(1))) if marker else {}
    check(f"{width}: replay gets every mark", len(place.get("marks", [])) == 2 and place["marks"][1].get("box", {}).get("w") == 120, str(place.get("marks")))
    check(f"{width}: marks are cleared after sending", frames(page) == 0 and host.locator(".marklist li").count() == 0, f"{frames(page)} {host.locator('.marklist li').count()}")
    host.locator("button.another").click()
    host.locator("button.pick").click()
    page.keyboard.press("Escape")
    check(f"{width}: Esc leaves mark mode for the panel", host.locator(".panel").is_visible() and host.locator(".marktools").is_hidden())
    host.locator("button.close").click()
    page.evaluate("window.papercutsContext = (el) => ({ about: el ? el.id : 'none' })")
    page.evaluate("papercuts.open({ text: 'open with marks', marks: ['#buy', document.getElementById('title'), '#missing'] })")
    check(f"{width}: open() attaches marks by selector or element", host.locator(".marklist li").count() == 2, str(host.locator(".marklist li").count()))
    host.locator("button.send").click()
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')", timeout=10000)
    body = issues(ctl)[-1]["body"]
    check(f"{width}: papercutsContext gets the first marked element", "about: buy" in body, body[:600])
    # The keyboard alternative: Tab to a page element, Enter marks it instead of pressing it.
    host.locator("button.another").click()
    host.locator("button.pick").click()
    host.locator(".marktools button.tool-tap").click()
    page.evaluate("window.__buyClicks = 0; document.getElementById('buy').addEventListener('click', () => window.__buyClicks++)")
    check(f"{width}: mark mode tells keyboard users how to mark", "enter" in host.locator(".marktools .tip").inner_text().lower(), host.locator(".marktools .tip").inner_text())
    page.focus("#buy")
    page.keyboard.press("Enter")
    check(f"{width}: Enter marks the focused element and does not press it", frames(page) == 1 and page.evaluate("window.__buyClicks") == 0, f"{frames(page)} {page.evaluate('window.__buyClicks')}")
    page.keyboard.press(" ")
    check(f"{width}: Space on a marked element removes the mark", frames(page) == 0)
    page.keyboard.press("Enter")
    page.keyboard.press("Escape")
    check(f"{width}: the keyboard mark is in the panel", "buy" in host.locator(".marklist").inner_text().lower(), host.locator(".marklist").inner_text())
    check(f"{width}: no page errors in mark checks", not errors, "; ".join(errors))
    ctx.close()


def bg_send_checks(browser, ctl, page_url, width):
    """Send never holds the panel: it answers once the report is in the queue, the send runs in the background."""
    control(ctl, "/mode?m=ok")
    ctx = browser.new_context(viewport={"width": width, "height": 860})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(page_url)
    ready(page)
    host = page.locator("papercuts-widget")
    status = host.locator(".status")

    def send(text):
        host.locator("textarea").fill(text)
        t0 = time.monotonic()
        host.locator("button.send").click()
        try:
            host.locator("button.another").wait_for(state="visible", timeout=3000)
        except Exception:
            return float("inf")  # the panel still waits for the relay
        return time.monotonic() - t0

    # The relay takes the report and never answers (the lab, out of reach).
    before = len(issues(ctl))
    control(ctl, "/mode?m=hang")
    host.locator(".tab").click()
    took = send(f"hanging relay one {width}")
    check(f"{width}: hanging relay: the panel answers at once", took < 1.0, f"{took:.2f} s")
    if took == float("inf"):
        control(ctl, "/mode?m=ok")
        return ctx.close()
    check(f"{width}: hanging relay: it says the report is saved", "sent in the background" in status.inner_text(), status.inner_text())
    host.locator("button.another").click()
    took = send(f"hanging relay two {width}")
    check(f"{width}: hanging relay: the next report answers at once too", took < 1.0, f"{took:.2f} s")
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('2 waiting')", timeout=3000)
    check(f"{width}: the panel counts the waiting reports", "2 waiting" in status.inner_text(), status.inner_text())
    check(f"{width}: the tab counts the waiting reports", host.locator(".tab .count").inner_text().strip() == "2", host.locator(".tab .count").inner_text())
    # Later the relay is back: the queue goes out on the next start of the page, each report once.
    control(ctl, "/mode?m=ok")
    page.reload()
    ready(page)
    page.wait_for_function(f"{SHADOW}.querySelector('.tab .count').textContent === ''", timeout=10000)
    texts = [i["title"] + i["body"] for i in issues(ctl)[before:]]
    check(f"{width}: the queued reports are filed later, once each",
          len(texts) == 2 and any(f"hanging relay one {width}" in x for x in texts) and any(f"hanging relay two {width}" in x for x in texts), str(len(texts)))

    # A slow relay at home: the panel answers at once, and the issue link follows while it shows.
    control(ctl, "/mode?m=slow")
    host.locator(".tab").click()
    took = send(f"slow relay {width}")
    check(f"{width}: slow relay: the panel answers at once", took < 1.0, f"{took:.2f} s")
    page.wait_for_function(f"{SHADOW}.querySelector('.status').textContent.includes('#')", timeout=10000)
    check(f"{width}: slow relay: the issue link follows", status.locator("a, b").count() == 1 and "Thank you" in status.inner_text(), status.inner_text())

    # A refusal after the answer: the text comes back with the error, to change and send again.
    control(ctl, "/mode?m=refuse")
    if host.locator("button.another").is_visible():
        host.locator("button.another").click()
    else:
        host.locator(".tab").click()
    send(f"refused report {width}")
    page.wait_for_function(f"{SHADOW}.querySelector('.status').classList.contains('err')", timeout=5000)
    check(f"{width}: refused: the form comes back with the text",
          host.locator("textarea").is_visible() and host.locator("textarea").input_value() == f"refused report {width}", host.locator("textarea").input_value())
    check(f"{width}: refused: the panel says why", "kind is unknown" in status.inner_text(), status.inner_text())
    control(ctl, "/mode?m=ok")
    check(f"{width}: no page errors in background send checks", not errors, "; ".join(errors))
    ctx.close()


def hang_api_check(browser, ctl, page_url):
    """papercuts.report() gives up on a relay that never answers and queues the report."""
    ctx = browser.new_context(viewport={"width": 412, "height": 860})
    page = ctx.new_page()
    page.goto(page_url)
    ready(page)
    control(ctl, "/mode?m=hang")
    t0 = time.monotonic()
    r = page.evaluate("papercuts.report({kind: 'bug', text: 'api on a hanging relay', from: 'human'})")
    took = time.monotonic() - t0
    check("api: a hanging relay times out and the report is queued", r.get("queued") is True and took < 25, f"{took:.1f} s {r}")
    control(ctl, "/mode?m=ok")
    page.evaluate("papercuts.flush()")
    for _ in range(50):
        if page.evaluate("papercuts.status()").get("queued") == 0:
            break
        page.wait_for_timeout(200)
    ctx.close()


def main():
    harness = subprocess.Popen(["node", str(ROOT / "test/browser/harness.js")], stdout=subprocess.PIPE, text=True)
    try:
        urls = json.loads(harness.stdout.readline())
        page_url, ctl = urls["page"], urls["control"]
        with sync_playwright() as p:
            # the full Chromium of the dev shell (PLAYWRIGHT_BROWSERS_PATH), not the headless shell.
            # It brings its own libraries: an LD_LIBRARY_PATH of the host profile (for example an
            # alsa-lib built for a newer glibc) stops it at start, so the browser does not get one.
            env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
            browser = p.chromium.launch(channel="chromium", headless=True, env=env)
            only = [x for x in os.environ.get("CHECKS", "").split(",") if x]
            for width in (() if only else (412, 1440)):
                control(ctl, "/mode?m=ok")
                ctx = browser.new_context(viewport={"width": width, "height": 860})
                page = ctx.new_page()
                errors = []
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(page_url)
                host = page.locator("papercuts-widget")
                page.wait_for_function("window.papercuts && document.querySelector('papercuts-widget')?.shadowRoot?.querySelector('.tab')")
                check(f"{width}: tab visible", host.locator(".tab").is_visible())

                before = len(control(ctl, "/mode?m=ok")["issues"])
                host.locator(".tab").click()
                host.locator("button.pick").click()
                page.locator("#buy").click()
                host.locator(".marktools button.done").click()
                target = host.locator(".marklist li").first.inner_text()
                check(f"{width}: pick selects element", "buy" in target.lower(), target)
                host.locator("textarea").fill(f"Buy button is too small at {width}")
                host.locator("button.send").click()
                page.wait_for_function("document.querySelector('papercuts-widget').shadowRoot.querySelector('.status').textContent.includes('#')")
                issues = control(ctl, "/mode?m=ok")["issues"]
                check(f"{width}: pick and send creates issue", len(issues) == before + 1)
                body = issues[-1]["body"] if issues else ""
                check(f"{width}: context has element and commit", "#buy" in body and "abc1234" in body and "data-product" in body, body[:300])
                check(f"{width}: label from:human", issues and any(l["name"] == "from:human" for l in issues[-1]["labels"]))

                r = page.evaluate("papercuts.report({kind: 'tool', text: 'api check ' + innerWidth, where: 'test'})")
                check(f"{width}: api report returns issue", r.get("ok") and isinstance(r.get("issue"), int), str(r))
                r2 = page.evaluate("papercuts.report({kind: 'tool', text: 'API check ' + innerWidth, where: 'test'})")
                check(f"{width}: api report agent repeat deduped", r2.get("deduped") is True and r2.get("issue") == r.get("issue"), str(r2))
                check(f"{width}: no console errors in normal flow", not errors, "; ".join(errors))
                bad = page.evaluate("papercuts.report({kind: 'nope', text: 'x'})")
                check(f"{width}: api rejects bad kind without throw", bad.get("ok") is False and "help" in bad and not bad.get("queued"), str(bad))
                check(f"{width}: textarea takes 3000 chars", host.locator("textarea").get_attribute("maxlength") == "3000")
                long = page.evaluate("papercuts.report({kind: 'bug', from: 'human', where: 'test', text: 'long report ' + innerWidth + ' ' + 'x'.repeat(2970)})")
                body = (control(ctl, "/mode?m=ok")["issues"] or [{}])[-1].get("body", "")
                check(f"{width}: a 3000-char report arrives whole", long.get("ok") and "x" * 2970 in body, str(long))
                too = page.evaluate("papercuts.report({kind: 'bug', from: 'human', where: 'test', text: 'x'.repeat(3001)})")
                check(f"{width}: a 3001-char report is refused", too.get("ok") is False and not too.get("queued"), str(too))

                control(ctl, "/mode?m=redirect")
                q = page.evaluate("papercuts.report({kind: 'bug', text: 'queued while logged out ' + innerWidth, from: 'human'})")
                check(f"{width}: queues on redirect", q.get("queued") is True and q.get("ok") is False, str(q))
                st = page.evaluate("papercuts.status()")
                check(f"{width}: status counts queue", st.get("queued") == 1, str(st))
                control(ctl, "/mode?m=down")
                d = page.evaluate("papercuts.report({kind: 'bug', text: 'queued while relay down ' + innerWidth, from: 'human'})")
                check(f"{width}: queues when relay goes down", d.get("queued") is True, str(d))
                control(ctl, "/mode?m=ok")
                page.evaluate("papercuts.flush()")
                st = page.evaluate("papercuts.status()")
                texts = [i["body"] for i in control(ctl, "/mode?m=ok")["issues"]]
                check(f"{width}: queued reports sent later", st.get("queued") == 0 and any("queued while logged out" in t for t in texts) and any("queued while relay down" in t for t in texts), str(st))

                control(ctl, "/fail?code=404")
                perm = page.evaluate("papercuts.report({kind: 'bug', text: 'repo typo ' + innerWidth, from: 'human'})")
                st = page.evaluate("papercuts.status()")
                check(f"{width}: permanent github error is not queued", perm.get("queued") is False and perm.get("ok") is False and st.get("queued") == 0, f"{perm} {st}")
                control(ctl, "/fail?code=0")

                control(ctl, "/mode?m=down")
                lost = page.evaluate("(() => { indexedDB.open = () => { throw new Error('blocked'); }; return papercuts.report({kind: 'bug', text: 'no storage ' + innerWidth, from: 'human'}); })()")
                check(f"{width}: failed save is not reported as queued", lost.get("queued") is False and lost.get("ok") is False, str(lost))
                control(ctl, "/mode?m=ok")

                color = host.locator(".panel h2").evaluate("e => getComputedStyle(e).color")
                check(f"{width}: host css does not leak", color != "rgb(255, 0, 0)", color)
                sideways = page.evaluate("document.documentElement.scrollWidth > innerWidth")
                check(f"{width}: no horizontal scroll", not sideways)
                page.screenshot(path=str(ROOT / f".superpowers/widget-{width}.png"))
                ctx.close()

            for width in (412, 1440):
                for group in (v2_base_checks, small_tab_checks, sheet_checks, list_checks, parity_checks, v022_checks, v03_checks, speech_checks, lang_checks, review_checks, mark_checks, bg_send_checks):
                    if not only or group.__name__ in only:
                        group(browser, ctl, page_url, width)

            if not only or "hang_api_check" in only:
                hang_api_check(browser, ctl, page_url)

            control(ctl, "/mode?m=down")
            ctx = browser.new_context(viewport={"width": 412, "height": 860})
            page = ctx.new_page()
            page.goto(page_url)
            page.wait_for_timeout(1000)
            state = page.evaluate("({api: typeof window.papercuts, host: !!document.querySelector('papercuts-widget')})")
            check("no widget and no API when relay down at load", state == {"api": "undefined", "host": False}, str(state))
            check("page still renders", page.locator("#buy").is_visible())
            ctx.close()
            browser.close()
    finally:
        harness.terminate()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all checks passed'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
