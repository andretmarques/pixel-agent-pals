"""Remakes every picture in docs/ from the demo studio. Needs uv and ffmpeg:

uv run --no-project --with playwright python _tools/pictures.py

Pictures are made in a work folder and copied to docs/ only when their bytes differ. After a full run
docs/pictures.json records what they were made from. Run the same command with `stills` to remake
the still gallery, including all four recipe PNGs, without changing the GIFs, opening still,
social image or manifest. The `hero` argument remakes only the three opening assets.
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
import codex, demo, server
from playwright.sync_api import sync_playwright

server.KEY_FILE, server.source = work / "key", demo
server.KEY_FILE.write_text("not-a-real-key-just-a-demo")
server.address = lambda wifi: "my-mac.local"
BASE, DOCS, OUT = 1_790_000_000 // demo.LOOP * demo.LOOP, ROOT / "docs", work / "docs"
web = server.make_server("localhost", 7257)  # still this computer only, but the scan page shows its Wi-Fi version
threading.Thread(target=web.serve_forever, daemon=True).start()
URL = f"http://localhost:7257/{server.key()}/"

# Two more agents for the picture of a full studio.
CROWD = [
    ("tiny-library", "Scan book covers", "opus", "high", 1, 3, 28, [(0, "Needs you", "Two editions share this cover. Keep both?")]),
    ("tiny-library", "Speed up the search", "fable", "xhigh", 5, 6, 64, [(0, "Working", "Measure the slowest searches")]),
]

agents.lead_names["chan_01DemoLibrary"] = "Library app"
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


def studio(browser, width, height, second, hour=10, scale=2, **options):
    """A studio where everyone already is where they belong at that second."""
    page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale, **options)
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
            panel.update(name=RECIPE_TITLE, activity="Check the recipe cards",
                         subagents=[{**helper, "name": "Pip", "family": family,
                                     "model": demo.MODELS[family], "effort": "low"}])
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


def recipe_page(browser, width, height, ids, **options):
    page = studio(browser, width, height, 25, reduced_motion="no-preference", **options)
    response = page.request.get(URL + "state.json")
    assert response.ok, response.status
    state = response.json()
    assert not state.get("error"), state
    assert [(room["project"], [a["id"] for a in room["agents"]]) for room in state["rooms"]] == [("recipe-box", ids)]
    return page


def recipe_panel(browser, scene, agent_id, model, helper_model, name):
    server.source = RecipeGallery(scene)
    height = 960 if scene == "codex" else 720
    page = recipe_page(browser, 944, height + 56, [agent_id])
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


def reciprocal_room(browser):
    server.source = RecipeGallery("mixed")
    page = recipe_page(browser, 550, 630, ["demo-10", "demo-5"])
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


def approval_clip(browser, animate):
    source = server.source = RecipeGallery("approval")
    sol = "demo-10"
    # Use a narrower viewport to keep call text readable when the README scales the image.
    page = recipe_page(browser, 708, 492, [sol, "demo-5", "recipe-labels", "recipe-units"], scale=4 / 3)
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


def recipe_gallery(browser, animate):
    clock, source = demo.clock, server.source
    try:
        recipe_panel(browser, "claude", "demo-5", demo.MODELS["sonnet"], demo.MODELS["haiku"], "claude-details.png")
        recipe_panel(browser, "codex", RECIPE_THREAD, "Astra", "Luna", "details.png")
        reciprocal_room(browser)
        approval_clip(browser, animate)
    finally:
        demo.clock, server.source = clock, source
        server.refresh()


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
            demo.CAST = few + CROWD
            questions = {
                0: "Run the launch countdown tests?",
                2: "Keep the old sound format?",
                3: "Replace the preset names in saved projects?",
                5: "Keep both versions of this recipe?",
            }
            for i, question in questions.items():
                demo.CAST[i] = (*few[i][:7], [(0, "Needs you", question)])
            crowd = studio(browser, 1180, 820, 25)
            state = crowd.request.get(URL + "state.json").json()
            assert sum(a["state"] == "Needs you" for room in state["rooms"] for a in room["agents"]) == 6
            assert crowd.locator(".corner.compact .board").is_visible()
            save(crowd, "crowd")
            demo.CAST = few + TEAM
            team = studio(browser, 1180, 820, 6)
            team.click('[data-open="chan_01DemoLibrary"]')
            team.wait_for_timeout(500)
            save(team, "team")
            demo.CAST = few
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
        if not only or "stills" in only:
            recipe_gallery(browser, animate=not only)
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
