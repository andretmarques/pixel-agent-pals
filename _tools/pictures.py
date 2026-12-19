"""Remakes every picture in docs/ from the demo studio. Needs uv and ffmpeg:

uv run --no-project --with playwright python _tools/pictures.py

Pictures are made in a work folder and copied to docs/ only when their bytes differ. After a full run
docs/pictures.json records what they were made from. Run the same command with `stills` to remake
the still gallery, including all four recipe PNGs, without changing the GIFs, opening still,
social image or manifest. The `hero` argument remakes only the three opening assets.

If Chromium cannot start its helper processes, append `--single-process`, also after `stills` or
`hero`. Use this option only for the trusted local demo. Each page starts a new browser, so
capture takes longer.
"""
import shutil, subprocess, sys, tempfile, threading
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "_tools"))
import agents, codex, demo, server, stamp
from playwright.sync_api import Error, sync_playwright

DOCS = ROOT / "docs"
DEMO_KEY = "not-a-real-key-just-a-demo"
work = OUT = URL = BASE = None
resource_failures = []

# Two more agents for the picture of a full studio.
CROWD = [
    ("tiny-library", "Scan book covers", "opus", "high", 1, 3, 28, [(0, "Needs you", "Two editions share this cover. Keep both?")]),
    ("tiny-library", "Speed up the search", "fable", "xhigh", 5, 6, 64, [(0, "Working", "Measure the slowest searches")]),
]

# Two threads a Claude project's coordinator started, for the picture of a team: it stands with the one that waits for you.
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


@contextmanager
def demo_server():
    global work, OUT, URL, BASE, resource_failures
    with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
        cleanup.callback(globals().update, work=work, OUT=OUT, URL=URL, BASE=BASE,
                         resource_failures=resource_failures)
        work = Path(directory)
        OUT = work / "docs"
        BASE = 1_790_000_000 // demo.LOOP * demo.LOOP
        resource_failures = []
        cleanup.enter_context(mock.patch.object(agents, "DATA", work))
        cleanup.enter_context(mock.patch.dict(agents.lead_names, {"chan_01DemoLibrary": "Library app"}))
        cleanup.enter_context(mock.patch.multiple(demo, clock=demo.clock, CAST=demo.CAST))
        shared = {"state": {"now": None, "rooms": [], "home": [], "today": None, "tokens": None, "plan": None},
                  "previous": None}
        cleanup.enter_context(mock.patch.multiple(server, KEY_FILE=work / "key", source=demo,
                                                  address=lambda wifi: "my-mac.local", shared=shared))
        server.KEY_FILE.write_text(DEMO_KEY)
        # Loopback only, with the Wi-Fi version of the demo scan page.
        with server.make_server("localhost", 7257) as web:
            web.daemon_threads = False
            web.RequestHandlerClass.timeout = 1
            URL = f"http://localhost:7257/{server.key()}/"
            thread = threading.Thread(target=web.serve_forever)
            thread.start()
            try:
                yield
            finally:
                web.shutdown()
                thread.join()


@contextmanager
def page_factory(chromium, single_process):
    args = ["--disable-gpu", "--disable-lcd-text"]
    if single_process:
        args += ["--single-process", "--no-zygote"]
    with ExitStack() as browsers:
        def launch():
            return browsers.enter_context(closing(chromium.launch(channel="chromium", args=args)))

        if single_process:
            def open_page(**options):
                browsers.close()
                check_resources()
                return launch().new_page(**options)

            yield open_page
        else:
            yield launch().new_page


def new_page(open_page, **options):
    page = open_page(**options)
    origin = urlsplit(URL).netloc

    def resource_name(url):
        return urlsplit(url).path.removeprefix(f"/{DEMO_KEY}/").replace(DEMO_KEY, "[demo key]") or "studio"

    def response(received):
        if received.status >= 400 and urlsplit(received.url).netloc == origin:
            resource_failures.append(f"HTTP {received.status} for {resource_name(received.url)}")

    page.on("response", response)
    page.on("requestfailed", lambda request: resource_failures.append(f"Request failed for {resource_name(request.url)}"))
    page.on("pageerror", lambda error: resource_failures.append(str(error).replace(DEMO_KEY, "[demo key]")))
    return page


def check_resources():
    if resource_failures:
        raise RuntimeError(f"Gallery resource failure: {resource_failures[0]}")


def check_stylesheet(frame):
    check_resources()
    if not frame.evaluate("""() => Array.from(document.styleSheets).some(sheet => sheet.href &&
        new URL(sheet.href).pathname === new URL('studio.css', location.href).pathname && sheet.cssRules.length)"""):
        raise RuntimeError("Gallery studio.css has no parsed rules")


def check_studio(frame):
    check_stylesheet(frame)
    if not frame.evaluate("""() => document.querySelector('.rooms .plate[data-open]') &&
        document.querySelector('.lost')?.textContent.trim() === ''"""):
        raise RuntimeError("Gallery studio has no desks or reports stale state")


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


def studio(open_page, width, height, second, hour=10, scale=2, **options):
    """A studio where everyone already is where they belong at that second."""
    page = new_page(open_page, viewport={"width": width, "height": height}, device_scale_factor=scale, **options)
    page.add_init_script(FROZEN)
    at(second)
    page.goto(URL)
    settle(page, 14, hour)
    check_studio(page.main_frame)
    return page


def scene(open_page, name, scale=1.5):
    page = new_page(open_page, viewport={"width": 1280, "height": 900}, device_scale_factor=scale)
    page.add_init_script(FROZEN)
    page.route("**/pictures.html", lambda r: r.fulfill(path=ROOT / "_tools/pictures.html", content_type="text/html"))
    page.route("**/shot-*.png", lambda r: r.fulfill(path=work / r.request.url.rsplit("/", 1)[1]))
    page.goto(f"{URL}pictures.html#{name}")
    page.wait_for_timeout(400)
    check_stylesheet(page.main_frame)
    if name in ("light", "phones") and not page.evaluate("""async () => {
        const images = Array.from(document.images);
        if (images.length !== 3) return false;
        try {
            await Promise.all(images.map(image => image.decode()));
            return images.every(image => image.complete && image.naturalWidth);
        } catch { return false; }
    }"""):
        raise RuntimeError(f"Gallery {name} has missing or broken shot images")
    return page


def hero(open_page):
    at(8)
    page = scene(open_page, "hero")
    settle(page, 12)
    if len(page.frames) != 3:
        raise RuntimeError("Gallery hero needs both studio frames")
    for frame in page.frames[1:]:
        check_studio(frame)
    frames, fps = work / "hero", 12
    frames.mkdir()
    for n in range(16 * fps):
        second = n / fps
        if n in (1 * fps, 10 * fps):  # it walks to the front desk, then back to work
            at(13 if n == fps else 43)
            settle(page)
            for frame in page.frames[1:]:
                check_studio(frame)
        for f in page.frames:
            f.evaluate("ms => window.step(ms)", 1000 / fps)
        page.evaluate("t => paint(t)", second)
        page.locator("#hero").screenshot(path=frames / f"{n:04}.png")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", frames / "%04d.png", "-filter_complex",
                    "split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle", OUT / "hero.gif"], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", frames / "0084.png", "-vf", "scale=1280:-1", OUT / "hero.png"], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", frames / "0084.png", "-vf", "crop=iw:iw/2:0:0,scale=1280:-1", OUT / "social.png"], check=True)


RECIPE_THREAD = "019abcd0-1234-7123-89ab-0123456789ab"
RECIPE_TITLE = "Review recipe import"
RECIPE_PULL = "https://github.com/orchard/recipe-box/pull/42"
APPROVAL = "Run the recipe conversion tests?"


class RecipeGallery:
    """Invented inputs for the existing snapshot and detail endpoints."""

    def __init__(self, scene):
        if scene not in ("claude", "codex", "mixed", "approval"):
            raise ValueError(f"Unknown recipe gallery scene: {scene}")
        self.scene = scene
        self.asking = False

    def snapshot(self):
        state = demo.snapshot()
        recipe = next(room for room in state["rooms"] if room["project"] == "recipe-box")
        by_id = {row["id"]: row for row in recipe["agents"]}
        codex, claude = by_id["demo-10"], by_id["demo-5"]
        context = 0.25 if self.scene in ("mixed", "codex") else None
        codex.update(progress=None, context=context, link=None, trouble=False, pulls=[])
        if self.scene == "mixed":
            rows = [(codex, codex), (claude, claude)]
        elif self.scene == "approval":
            sol = {**codex, "family": "codex-sol", "model": demo.MODELS["codex-sol"], "subagents": [],
                   "state": "Needs you" if self.asking else "Working",
                   "activity": APPROVAL if self.asking else "Editing units.py"}
            cards = {**claude, "activity": "Check the recipe cards", "subagents": []}
            helper = {**codex["subagents"][0], "name": "Pip", "family": "haiku", "model": demo.MODELS["haiku"]}
            helper.pop("crossHost", None)
            labels = {**claude, "id": "recipe-labels", "name": "Label recipe cards", "activity": "Check the labels",
                      "subagents": [helper]}
            units = {**codex, "id": "recipe-units", "name": "Check oven settings", "activity": "Compare temperatures",
                     "family": "codex-terra", "model": demo.MODELS["codex-terra"], "subagents": []}
            rows = [(sol, codex), (cards, claude), (labels, claude), (units, codex)]
        else:
            parent, family = (claude, "haiku") if self.scene == "claude" else (codex, "codex-luna")
            panel = parent.copy()
            if parent is codex:
                panel.update(id=RECIPE_THREAD, family="codex-astra", model=demo.MODELS["codex-astra"], pulls=[RECIPE_PULL])
            helper, = parent["subagents"]
            pip = {**helper, "name": "Pip", "family": family, "model": demo.MODELS[family], "effort": "low"}
            pip.pop("crossHost", None)
            panel.update(name=RECIPE_TITLE, activity="Check the recipe cards", subagents=[pip])
            rows = [(panel, parent)]
        day = next(p for p in state["today"]["projects"] if p["project"] == "recipe-box")
        by_identity = {(row["name"], row["family"]): row for row in day["agents"]}
        worked = [{**by_identity[(original["name"], original["family"])],
                   "name": row["name"], "family": row["family"]} for row, original in rows]
        seconds = sum(a["seconds"] for a in worked)
        return {**state, "rooms": [{**recipe, "agents": [row for row, _ in rows]}], "home": [],
                "plan": None, "tokens": None, "usage": [],
                "today": {"seconds": seconds, "projects": [{"project": "recipe-box", "seconds": seconds, "agents": worked}]}}

    def detail(self, agent_id):
        rows = self.snapshot()["rooms"][0]["agents"]
        for row in rows:
            if row["id"] == agent_id:
                steps = ["Check the recipe cards"] if self.scene == "claude" else []
                fields = demo.recipe_text(self.scene) if self.scene in ("claude", "codex") else {"message": None}
                if self.scene == "codex":
                    steps = ["Running checks", "Editing units.py"]
                    detail = codex.detail(agent_id, {agent_id: (row, None, [], steps, fields["message"])})
                    return {**detail, "title": fields["title"], "request": fields["request"]}
                return {**row, "steps": steps, **fields}
        return None


def recipe_page(open_page, width, height, ids, **options):
    page = studio(open_page, width, height, 25, reduced_motion="no-preference", **options)
    response = page.request.get(URL + "state.json")
    assert response.ok, response.status
    state = response.json()
    assert not state.get("error"), state
    assert [(room["project"], [a["id"] for a in room["agents"]]) for room in state["rooms"]] == [("recipe-box", ids)]
    expected = {
        "claude": {"demo-5": ("Pip", "Haiku 5.5", "low", False)},
        "codex": {RECIPE_THREAD: ("Pip", "Codex Luna", "low", False)},
        "mixed": {"demo-5": ("Tess", "Codex Luna", "low", True), "demo-10": ("Bea", "Sonnet 5.5", "high", True)},
        "approval": {"recipe-labels": ("Pip", "Haiku 5.5", "high", False)},
    }[server.source.scene]
    for row in state["rooms"][0]["agents"]:
        helpers = row["subagents"]
        if row["id"] in expected:
            name, model, effort, transferred = expected[row["id"]]
            helper, = helpers
            keys = {"id", "name", "family", "model", "effort", "state"}
            if transferred:
                keys.add("crossHost")
                assert helper.get("crossHost") is True, helper
            assert set(helper) == keys, helper
            assert (helper["id"], helper["name"], helper["model"], helper["effort"], helper["state"]) == (
                "h0", name, model, effort, "Working"), helper
        else:
            assert not helpers, row
        detail = page.request.get(URL + f"agent/{row['id']}.json")
        assert detail.ok, detail.status
        assert detail.json()["subagents"] == helpers, row["id"]
    return page


def recipe_panel(open_page, scene, agent_id, model, helper_model, name):
    server.source = RecipeGallery(scene)
    height = 960 if scene == "codex" else 720
    page = recipe_page(open_page, 944, height + 56, [agent_id])
    page.locator(f'.plate[data-open="{agent_id}"]').click()
    panel = page.get_by_role("dialog")
    panel.get_by_role("heading", name=demo.RECIPE_TITLE, exact=True).wait_for()
    helpers = panel.locator("section").filter(has=page.get_by_role("heading", name="Helpers", exact=True))
    helpers.get_by_text("Pip", exact=True).wait_for()
    assert helpers.locator("li div").all_text_contents() == ["Pip"]
    assert helpers.locator("li .line").inner_text().startswith(helper_model)
    assert panel.locator(".facts").get_by_text(model, exact=True).is_visible()
    if scene == "codex":
        steps = panel.locator("section").filter(has=page.get_by_role("heading", name="Recent steps", exact=True))
        steps.get_by_role("heading", name="Recent steps", exact=True).wait_for(timeout=3000)
        assert steps.locator("ol li").all_text_contents() == ["Running checks", "Editing units.py"]
        assert panel.get_by_text("Context 25% full", exact=True).is_visible()
        pulls = panel.locator("section").filter(has=page.get_by_role("heading", name="Pull requests it opened", exact=True))
        pull = pulls.get_by_role("link", name="recipe-box #42", exact=True)
        pull.wait_for(timeout=3000)
        assert pulls.get_by_role("link").count() == 1 and pull.get_attribute("href") == RECIPE_PULL
        link = panel.get_by_role("link", name="Open in Codex", exact=True)
        link.wait_for(timeout=3000)
        assert link.get_attribute("href") == "codex://threads/" + agent_id
        assert panel.get_by_text("Opens in ChatGPT desktop on this device. If nothing opens, "
                                 "find this thread in Codex on the original computer.", exact=True).is_visible()
    for heading, value in (("Working on", demo.RECIPE_REQUESTS[scene]), ("Last message", demo.RECIPE_REPLY)):
        section = panel.locator("section").filter(has=page.get_by_role("heading", name=heading, exact=True))
        assert section.locator(".said").inner_text() == value
    panel.evaluate("""async node => {
        await Promise.all(node.getAnimations().map(animation => animation.finished));
    }""")
    box = panel.bounding_box()
    inside = panel.locator(".inside").bounding_box()
    assert box["x"] <= inside["x"] and inside["x"] + inside["width"] <= box["x"] + box["width"]
    assert box["y"] <= inside["y"] and inside["y"] + inside["height"] <= box["y"] + height
    page.screenshot(path=OUT / name, clip={"x": box["x"], "y": box["y"], "width": box["width"], "height": height})
    page.close()


def reciprocal_room(open_page):
    server.source = RecipeGallery("mixed")
    page = recipe_page(open_page, 550, 630, ["demo-10", "demo-5"])
    room = page.locator(".rooms section").filter(has=page.get_by_role("heading", name="recipe-box", exact=True))
    bottoms = []
    for agent_id, name, model in (("demo-5", "Tess", "Luna"), ("demo-10", "Bea", "Sonnet")):
        desk = room.locator("li").filter(has=page.locator(f'.plate[data-open="{agent_id}"]'))
        helper = desk.locator(".helper").filter(has_text=name)
        helper.get_by_text(name, exact=True).wait_for()
        assert helper.locator(".line").evaluate("line => line.firstChild.textContent") == model
        box = helper.bounding_box()
        bottoms.append(box["y"] + box["height"])
    # The room's artwork is on the stage canvas and its labels are absolutely positioned.
    page.screenshot(path=OUT / "mixed.png",
                    clip={"x": 0, "y": 0, "width": 550, "height": round(max(bottoms)) + 30})
    page.close()


def approval_clip(open_page, animate):
    source = server.source = RecipeGallery("approval")
    sol = "demo-10"
    # Use a narrower viewport to keep call text readable when the README scales the image.
    page = recipe_page(open_page, 708, 492, [sol, "demo-5", "recipe-labels", "recipe-units"], scale=4 / 3)
    seat = page.locator(f'.bubble[data-for="{sol}"]')
    call = page.locator(f'.call[data-for="{sol}"]')
    frames, fps = work / "approval", 8
    if animate:
        frames.mkdir()
    n = 0

    def capture():
        nonlocal n
        page.screenshot(path=frames / f"{n:04}.png")
        n += 1

    def step():
        page.evaluate("ms => window.step(ms)", 1000 / fps)

    def arrive(label):
        for _ in range(8 * fps):
            step()
            if animate:
                capture()
            if label.is_visible():
                return
        raise AssertionError(f"Sol never arrived at {label}")

    def refresh(asking):
        source.asking = asking
        at(25)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        if asking:
            call.wait_for(state="attached")
        else:
            call.wait_for(state="detached")
            seat.wait_for(state="attached")

    assert page.locator(".bubble:visible").count() == 4
    for _ in range(fps):
        step()
        if animate:
            capture()
    refresh(True)
    arrive(call)
    reason = call.locator(".clip")
    assert reason.inner_text() == APPROVAL
    assert reason.evaluate("(text) => text.scrollHeight <= text.clientHeight && text.scrollWidth <= text.clientWidth")
    assert page.locator(".bubble:visible").count() == 3
    if animate:
        held = n - 1
        shutil.copyfile(frames / f"{held:04}.png", OUT / "mixed-room.png")
        for _ in range(3 * fps):
            step()
            capture()
        refresh(False)
        arrive(seat)
        seated = n - 1
        for _ in range(fps):
            step()
            capture()
        assert page.locator(".bubble:visible").count() == 4 and call.count() == 0
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", frames / "%04d.png",
                        "-filter_complex", "split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];"
                        "[b][p]paletteuse=dither=none:diff_mode=rectangle", OUT / "mixed-room.gif"], check=True)
        print(f"mixed-room: {n} frames at {fps} fps, still from frame {held}, Sol seated from frame {seated}")
    else:
        page.screenshot(path=OUT / "mixed-room.png")
    page.close()


def recipe_gallery(open_page, animate):
    clock, source = demo.clock, server.source
    try:
        recipe_panel(open_page, "claude", "demo-5", demo.MODELS["sonnet"], demo.MODELS["haiku"], "claude-details.png")
        recipe_panel(open_page, "codex", RECIPE_THREAD, "Astra", "Luna", "details.png")
        reciprocal_room(open_page)
        approval_clip(open_page, animate)
    finally:
        demo.clock, server.source = clock, source
        server.refresh()


def main():
    OUT.mkdir()
    single_process = "--single-process" in sys.argv[1:]
    only = [arg for arg in sys.argv[1:] if arg != "--single-process"]
    with sync_playwright() as p, page_factory(p.chromium, single_process) as open_page:
        save = lambda page, name, **k: page.screenshot(path=OUT / f"{name}.png", **k)
        if not only or "stills" in only:
            for name, hour in (("day", 10), ("evening", 20), ("night", 23)):
                studio(open_page, 1180, 820, 6, hour).screenshot(path=work / f"shot-{name}.png")
            page = studio(open_page, 1180, 820, 25)
            assert page.locator(".gauges .gauge.high:visible").count() == 1, "the question shot shows no amber dial"
            save(page, "question")
            few = demo.CAST
            demo.CAST = few + CROWD
            questions = {
                0: "Run the launch countdown tests?",
                2: "Keep the old sound format?",
                3: "Replace the preset names in saved projects?",
                5: "Keep both versions of this recipe?",
            }
            for i, question in questions.items():
                demo.CAST[i] = (*few[i][:7], [(0, "Needs you", question)])
            crowd = studio(open_page, 1180, 820, 25)
            state = crowd.request.get(URL + "state.json").json()
            assert sum(a["state"] == "Needs you" for room in state["rooms"] for a in room["agents"]) == 6
            assert crowd.locator(".corner.compact .board").is_visible()
            save(crowd, "crowd")
            demo.CAST = few + TEAM
            team = studio(open_page, 1180, 820, 6)
            team.click('[data-open="chan_01DemoLibrary"]')
            team.wait_for_timeout(500)
            save(team, "team")
            demo.CAST = few
            page = studio(open_page, 1180, 820, 50)  # two have gone home; the sign at the front desk opens the list
            page.click(".gone")
            page.wait_for_timeout(500)
            save(page, "home")
            page = studio(open_page, 1180, 820, 50)
            page.click(".board")
            page.wait_for_timeout(500)
            save(page, "today")
            phone = studio(open_page, 390, 844, 25)
            phone.screenshot(path=work / "shot-front.png")
            phone.evaluate("scrollTo(0, document.querySelector('.rooms section').getBoundingClientRect().top + scrollY + 660)")
            phone.screenshot(path=work / "shot-room.png")
            phone.evaluate("scrollTo(0, 0)")
            phone.click(".call")
            phone.wait_for_timeout(500)
            phone.screenshot(path=work / "shot-panel.png")
            for name in ("light", "cast", "phones"):
                page = scene(open_page, name)
                page.locator(f"#{name}").screenshot(path=OUT / f"{name}.png")
            page = new_page(open_page, viewport={"width": 1180, "height": 820}, device_scale_factor=1.5)
            page.add_init_script(FROZEN)
            page.goto(URL + "scan")
            check_stylesheet(page.main_frame)
            page.wait_for_timeout(500)
            page.evaluate("for (let i = 0; i < 20; i++) step(100)")
            save(page, "scan")
        if not only or "hero" in only:
            hero(open_page)
        if not only or "stills" in only:
            recipe_gallery(open_page, animate=not only)
        check_resources()
    check_resources()
    DOCS.mkdir(exist_ok=True)
    for made in sorted(OUT.iterdir()):
        if not (DOCS / made.name).exists() or (DOCS / made.name).read_bytes() != made.read_bytes():
            shutil.copy(made, DOCS / made.name)
            print("changed", made.name)
    if not only:
        stamp.write(ROOT, OUT)


if __name__ == "__main__":
    try:
        with demo_server():
            main()
    except Error as error:
        if DEMO_KEY in str(error):
            raise RuntimeError(str(error).replace(DEMO_KEY, "[demo key]")) from None
        raise
