"""Remakes every picture in docs/ from the demo studio. Needs uv and ffmpeg:

uv run --no-project --with playwright python _tools/pictures.py

Pictures are made in a work folder and copied to docs/ only when their bytes differ. After a full run
docs/pictures.json records what they were made from; tests/test_readme.py checks it. Name one or more
parts (stills, hero) to remake only those; that leaves the record as it was.
"""
import shutil, subprocess, sys, tempfile, threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "_tools"))
import stamp
work = Path(tempfile.mkdtemp())
import agents
agents.DATA = work
import demo, server
from playwright.sync_api import sync_playwright

server.KEY_FILE, server.source = work / "key", demo
server.KEY_FILE.write_text("not-a-real-key-just-a-demo")
server.address = lambda wifi: "my-mac.local"
BASE, DOCS, OUT = 1_790_000_000 // demo.LOOP * demo.LOOP, ROOT / "docs", work / "docs"
web = server.make_server("localhost", 7257)  # still this computer only, but the scan page shows its Wi-Fi version
threading.Thread(target=web.serve_forever, daemon=True).start()
URL = f"http://localhost:7257/{server.key()}/"

# Seven more agents for the picture of a full studio.
CROWD = [
    ("bike-route-finder", "Avoid steep hills", "opus", "max", 3, 7, 52, [(0, "Working", "Compare three elevation maps")]),
    ("bike-route-finder", "Write the trail guide", "haiku", "medium", 1, 5, 6, [(0, "Working", "Writing trails.md")]),
    ("plant-diary", "Remind me to water", "sonnet", "medium", 2, 4, 17, [(0, "Working trouble", "Run the reminder tests")]),
    ("plant-diary", "Sort the photo album", "haiku", "low", 4, 4, 3, [(0, "Idle", "")]),
    ("tiny-library", "Scan book covers", "opus", "high", 1, 3, 28, [(0, "Needs you", "Two editions share this cover. Keep both?")]),
    ("tiny-library", "Speed up the search", "fable", "xhigh", 5, 6, 64, [(0, "Working", "Measure the slowest searches")]),
    ("recipe-box", "Convert cups to grams", "haiku", "medium", 2, 3, 5, [(0, "Working", "Editing units.py")]),
]

# Two threads a Claude project's coordinator started, for the picture of a team: it stands with the one that waits for you.
agents.lead_names["chan_01DemoLibrary"] = "Library app"
TEAM = [
    ("tiny-library", "Scan book covers", "opus", "high", 1, 3, 28, [(0, "Needs you", "Two editions share this cover. Keep both?")], "chan_01DemoLibrary"),
    ("tiny-library", "Speed up the search", "fable", "xhigh", 5, 6, 64, [(0, "Working", "Measure the slowest searches")], "chan_01DemoLibrary"),
]

# Drawing and clocks move only when step() says so, so every run gives the same pictures.
FROZEN = """
(() => {
  const waiting = []; let now = 0;
  window.requestAnimationFrame = (f) => waiting.push(f);
  window.step = (ms) => { now += ms; for (const f of waiting.splice(0)) f(now); };
  window.hour = 10;
  Date.prototype.getHours = () => window.hour; Date.prototype.getMinutes = () => 10;
  Date.now = () => 1_790_000_000_000;  // the page's own clock stays where the demo's is
  window.setInterval = () => 0;  // the page fetches only when settle() says so
})()"""


def at(second):
    demo.clock = lambda: BASE + second
    server.refresh()


def settle(page, seconds=0.0, hour=10):
    """Fetches the newest state in every frame, then lets the mascots walk for a while."""
    for f in page.frames:
        f.evaluate("h => { window.hour = h; document.dispatchEvent(new Event('visibilitychange')); }", hour)
    page.wait_for_timeout(250)
    for f in page.frames:
        f.evaluate("n => { for (let i = 0; i < n; i++) step(100); }", int(seconds * 10) + 2)


def studio(browser, width, height, second, hour=10, **options):
    """A studio where everyone already is where they belong at that second."""
    page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=2, **options)
    page.add_init_script(FROZEN)
    at(second)
    page.goto(URL)
    settle(page, 14, hour)
    return page


def scene(browser, name, scale=1.5):
    page = browser.new_page(viewport={"width": 1280, "height": 900}, device_scale_factor=scale)
    page.add_init_script(FROZEN)
    page.route("**/pictures.html", lambda r: r.fulfill(path=ROOT / "_tools/pictures.html", content_type="text/html"))
    page.route("**/shot-*.png", lambda r: r.fulfill(path=work / r.request.url.rsplit("/", 1)[1]))
    page.goto(f"{URL}pictures.html#{name}")
    page.wait_for_timeout(400)
    return page


def hero(browser):
    at(8)
    page = scene(browser, "hero")
    settle(page, 12)
    frames, fps = work / "hero", 12
    frames.mkdir()
    for n in range(16 * fps):
        second = n / fps
        if n in (1 * fps, 10 * fps):  # it walks to the front desk, then back to work
            at(13 if n == fps else 43)
            settle(page)
        for f in page.frames:
            f.evaluate("ms => window.step(ms)", 1000 / fps)
        page.evaluate("t => paint(t)", second)
        page.locator("#hero").screenshot(path=frames / f"{n:04}.png")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", frames / "%04d.png", "-filter_complex",
                    "split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle", OUT / "hero.gif"], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", frames / "0084.png", "-vf", "crop=iw:iw/2:0:0,scale=1280:-1", OUT / "social.png"], check=True)


def main():
    OUT.mkdir()
    only = sys.argv[1:]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        save = lambda page, name, **k: page.screenshot(path=OUT / f"{name}.png", **k)
        if not only or "stills" in only:
            for name, hour in (("day", 10), ("evening", 20), ("night", 23)):
                studio(browser, 1180, 820, 6, hour).screenshot(path=work / f"shot-{name}.png")
            page = studio(browser, 1180, 820, 25)
            save(page, "question")
            few = demo.CAST
            demo.CAST = sorted(few + CROWD, key=lambda row: row[0])
            save(studio(browser, 1180, 820, 25), "crowd")
            demo.CAST = sorted(few + TEAM, key=lambda row: row[0])
            team = studio(browser, 1180, 820, 6)
            team.click('[data-open="chan_01DemoLibrary"]')
            team.wait_for_timeout(500)
            save(team, "team")
            demo.CAST = few
            at(25)
            page.click(".call")
            page.wait_for_timeout(500)
            save(page, "details")
            page = studio(browser, 1180, 820, 50)  # two have gone home; the sign at the front desk opens the list
            page.click(".gone")
            page.wait_for_timeout(500)
            save(page, "home")
            page = studio(browser, 1180, 820, 50)
            page.click(".board")
            page.wait_for_timeout(500)
            save(page, "today")
            phone = studio(browser, 390, 844, 25)
            phone.screenshot(path=work / "shot-front.png")
            phone.evaluate("scrollTo(0, document.querySelector('.rooms section').getBoundingClientRect().top + scrollY + 660)")
            phone.screenshot(path=work / "shot-room.png")
            phone.evaluate("scrollTo(0, 0)")
            phone.click(".call")
            phone.wait_for_timeout(500)
            phone.screenshot(path=work / "shot-panel.png")
            for name in ("light", "cast", "phones"):
                page = scene(browser, name)
                page.locator(f"#{name}").screenshot(path=OUT / f"{name}.png")
            page = browser.new_page(viewport={"width": 1180, "height": 820}, device_scale_factor=1.5)
            page.add_init_script(FROZEN)
            page.goto(URL + "scan")
            page.wait_for_timeout(500)
            page.evaluate("for (let i = 0; i < 20; i++) step(100)")
            save(page, "scan")
        if not only or "hero" in only:
            hero(browser)
        browser.close()
    DOCS.mkdir(exist_ok=True)
    for made in sorted(OUT.iterdir()):
        if not (DOCS / made.name).exists() or (DOCS / made.name).read_bytes() != made.read_bytes():
            shutil.copy(made, DOCS / made.name)
            print("changed", made.name)
    if not only:
        stamp.write(ROOT, OUT)
    shutil.rmtree(work, ignore_errors=True)


main()
