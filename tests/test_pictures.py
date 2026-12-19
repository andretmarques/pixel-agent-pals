"""Offline checks for the contributor gallery command."""

from contextlib import contextmanager
from pathlib import Path
import runpy
import sys
import tempfile
import traceback
from types import SimpleNamespace
from unittest import TestCase, mock

import agents
import demo
import server


PICTURES = Path(__file__).resolve().parents[1] / "_tools" / "pictures.py"
DESKTOP = dict(viewport={"width": 1180, "height": 820}, device_scale_factor=2,
               reduced_motion="no-preference")
PHONE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=1.5,
             reduced_motion="reduce")


class PlaywrightError(Exception):
    pass


class Chromium:
    def __init__(self):
        self.events = []
        self.launches = []
        self.acquired = []
        self.closes = []
        self.pages = []
        self.shots = []
        self.driver = []
        self.one_page = False
        self.on_launch = self.on_page = self.on_close = self.on_shot = self.on_goto = lambda *_: None

    @contextmanager
    def connect(self):
        self.driver.append("enter")
        try:
            yield SimpleNamespace(chromium=self)
        finally:
            self.driver.append("exit")

    def launch(self, **options):
        self.events.append("launch")
        self.launches.append(options)
        self.on_launch(len(self.launches))
        browser = mock.Mock()
        count = 0

        def new_page(**settings):
            nonlocal count
            count += 1
            if self.one_page and count > 1:
                raise RuntimeError("fake browser rejected its second page")
            self.events.append("page")
            self.on_page(settings)
            page = mock.Mock()
            page.frames = [page.main_frame, mock.Mock(), mock.Mock()]
            page.goto.side_effect = lambda url: self.on_goto(page, url)
            page.request.get.return_value.json.return_value = {
                "rooms": [{"agents": [{"state": "Needs you"}] * 6}],
            }

            def screenshot(*, path, **_):
                self.events.append("shot")
                self.shots.append((page, path))
                self.on_shot(path)

            page.screenshot.side_effect = screenshot
            page.locator.return_value.screenshot.side_effect = screenshot
            high = mock.Mock(**{"count.return_value": 1})   # the question shot's one amber dial
            page.locator.side_effect = lambda selector, **_: high if selector == ".gauges .gauge.high:visible" else mock.DEFAULT
            self.pages.append((browser, page, settings))
            return page

        def close():
            self.events.append("close")
            self.closes.append(browser)
            self.on_close(browser)

        browser.new_page.side_effect = new_page
        browser.close.side_effect = close
        self.acquired.append(browser)
        return browser


@contextmanager
def gallery_script(chromium):
    api = SimpleNamespace(Error=PlaywrightError, sync_playwright=chromium.connect)
    with mock.patch.object(sys, "path", sys.path.copy()), mock.patch.dict(
        sys.modules, {"playwright.sync_api": api}
    ):
        yield


@contextmanager
def gallery(*selectors):
    chromium = Chromium()
    with gallery_script(chromium):
        main = runpy.run_path(str(PICTURES))["main"]
    g = main.__globals__
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        with mock.patch.dict(g, work=work, OUT=work / "staging", DOCS=work / "docs",
                             URL=f"http://localhost:7257/{g['DEMO_KEY']}/", at=mock.Mock(),
                             settle=mock.Mock()), mock.patch.object(
            sys, "argv", [str(PICTURES), *selectors]
        ), mock.patch.object(demo, "CAST", demo.CAST):
            yield main, g, chromium


def test_gallery_owners():
    class CapturedTwo(Exception):
        pass

    stop = CapturedTwo()
    with gallery("stills", "--single-process") as (main, g, chromium):
        chromium.one_page = True

        def stop_after_evening(path):
            if path.name == "shot-evening.png":
                raise stop

        chromium.on_shot = stop_after_evening
        try:
            main()
        except CapturedTwo as error:
            assert error is stop
        else:
            raise AssertionError("the two studio shots did not finish")
        assert chromium.events == ["launch", "page", "shot", "close", "launch", "page", "shot", "close"]
        assert [path for _, path in chromium.shots] == [
            g["work"] / "shot-day.png", g["work"] / "shot-evening.png",
        ]

    for single_process in (False, True):
        with gallery() as (_, g, chromium):
            chromium.one_page = single_process
            with g["page_factory"](chromium, single_process) as open_page:
                for options in (DESKTOP, PHONE):
                    page = g["new_page"](open_page, **options)
                    assert {call.args[0] for call in page.on.call_args_list} == {
                        "response", "requestfailed", "pageerror",
                    }
            assert [options for _, _, options in chromium.pages] == [DESKTOP, PHONE]
            expected = ["launch", "page", "close", "launch", "page", "close"] if single_process else [
                "launch", "page", "page", "close",
            ]
            assert chromium.events == expected


def test_gallery_modes():
    cases = (
        ((), False, (1, [True], 1)),
        (("stills",), False, (0, [False], 0)),
        (("hero",), False, (1, [], 0)),
        (("stills", "hero"), False, (1, [False], 0)),
        (("--single-processx",), False, (0, [], 0)),
        (("--single-processx", "stills"), False, (0, [False], 0)),
        (("--single-process",), True, (1, [True], 1)),
        (("--single-process", "--single-process"), True, (1, [True], 1)),
        (("--single-process", "stills"), True, (0, [False], 0)),
        (("hero", "--single-process"), True, (1, [], 0)),
        (("stills", "--single-process", "hero"), True, (1, [False], 0)),
        (("--single-processx", "stills", "--single-process"), True, (0, [False], 0)),
    )
    for selectors, single_process, expected in cases:
        with gallery(*selectors) as (main, g, chromium):
            animate_values = []

            def recipes(owner, animate):
                animate_values.append(animate)
                g["new_page"](owner)

            hero = mock.Mock(wraps=g["hero"])
            with mock.patch.dict(g, hero=hero, recipe_gallery=recipes), mock.patch.object(
                g["stamp"], "write"
            ) as stamp, mock.patch.object(g["subprocess"], "run") as encode:
                main()
            actual = (hero.call_count, animate_values, stamp.call_count)
            assert actual == expected, (selectors, actual, expected)
            assert encode.call_count == 3 * expected[0], selectors

            args = ["--disable-gpu", "--disable-lcd-text"]
            if single_process:
                args += ["--single-process", "--no-zygote"]
            launches = len(chromium.pages) if single_process else 1
            assert chromium.launches == [dict(channel="chromium", args=args)] * launches, selectors
            assert chromium.closes == chromium.acquired, selectors
            if expected[1]:
                phone_shots = [(page, path.name) for page, path in chromium.shots
                               if path.name in ("shot-front.png", "shot-room.png", "shot-panel.png")]
                phone, = [page for _, page, options in chromium.pages if options.get("viewport", {}).get("width") == 390]
                assert phone_shots == [(phone, f"shot-{name}.png") for name in ("front", "room", "panel")]
            if expected[0]:
                frames = [(page, path.name) for page, path in chromium.shots if path.parent.name == "hero"]
                hero_page, = [page for _, page, _ in chromium.pages if page.goto.call_args
                              and page.goto.call_args.args[0].endswith("pictures.html#hero")]
                assert frames == [(hero_page, f"{n:04}.png") for n in range(192)]


def test_gallery_failure():
    for single_process in (False, True):
        faults = ["launch", "page", "fixture", "resource", "screenshot", "encoder",
                  "interrupt", "final close", "late resource"]
        if single_process:
            faults += ["replacement launch", "rotation close", "rotation resource"]
        for fault in faults:
            selectors = ("--single-process",) if single_process else ()
            with gallery(*selectors) as (main, g, chromium):
                check_capture_failure(main, g, chromium, fault, single_process)
    check_script_failure()


def check_capture_failure(main, g, chromium, fault, single_process):
    error = {
        "fixture": AssertionError("invented fixture failed"),
        "encoder": g["subprocess"].CalledProcessError(1, ["ffmpeg"]),
        "interrupt": KeyboardInterrupt(),
    }.get(fault, RuntimeError(fault))
    launches_at_fault = None

    def record_fault():
        nonlocal launches_at_fault
        if launches_at_fault is None:
            launches_at_fault = len(chromium.launches)

    def fail(*_, **_options):
        record_fault()
        raise error

    docs = g["DOCS"]
    docs.mkdir()
    seed = {"crowd.png": b"previous image", "pictures.json": b"previous manifest"}
    for name, data in seed.items():
        (docs / name).write_bytes(data)

    @contextmanager
    def connect():
        with chromium.connect() as driver:
            (g["OUT"] / "crowd.png").write_bytes(b"staged image")
            yield driver

    def fire(page, event, payload):
        handlers = {call.args[0]: call.args[1] for call in page.on.call_args_list}
        handlers[event](payload)

    def rejected_stylesheet(page, url):
        record_fault()
        fire(page, "response", SimpleNamespace(url=url + "studio.css", status=503))

    final_page = None

    def recipes(owner, animate):
        nonlocal final_page
        final_page = g["new_page"](owner)

    def close(_):
        if fault == "rotation close":
            fail()
        if fault == "final close" and final_page is not None:
            fail()
        if fault == "rotation resource" or (fault == "late resource" and final_page is not None):
            page = chromium.pages[-1][1]
            record_fault()
            fire(page, "pageerror", PlaywrightError(f"{g['DEMO_KEY']} failed during close"))

    chromium.on_close = close
    if fault == "launch":
        chromium.on_launch = fail
    if fault == "replacement launch":
        def replacement_launch(_):
            if chromium.acquired:
                fail()
        chromium.on_launch = replacement_launch
    if fault == "page":
        chromium.on_page = fail
    if fault == "resource":
        chromium.on_goto = rejected_stylesheet
    if fault in ("screenshot", "interrupt"):
        chromium.on_shot = fail

    fixture = fail if fault == "fixture" else g["check_studio"]
    with mock.patch.dict(g, sync_playwright=connect, check_studio=fixture,
                         recipe_gallery=recipes), mock.patch.object(
        g["stamp"], "write"
    ) as stamp, mock.patch.object(g["subprocess"], "run", side_effect=fail if fault == "encoder" else None):
        with TestCase().assertRaises(type(error), msg=fault) as raised:
            main()
    if fault == "resource":
        assert str(raised.exception) == "Gallery resource failure: HTTP 503 for studio.css"
    elif fault in ("rotation resource", "late resource"):
        assert str(raised.exception) == "Gallery resource failure: [demo key] failed during close"
    else:
        assert raised.exception is error, fault

    launches = len(chromium.launches)
    assert launches == launches_at_fault, (fault, launches_at_fault, launches)
    assert [id(browser) for browser in chromium.closes] == [id(browser) for browser in chromium.acquired], fault
    assert chromium.driver == ["enter", "exit"], fault
    assert stamp.call_count == 0, fault
    assert {path.name: path.read_bytes() for path in docs.iterdir()} == seed, fault


def check_script_failure():
    chromium = Chromium()
    transport = mock.MagicMock()
    server_context = mock.Mock(return_value=transport)
    web = transport.__enter__.return_value
    thread = mock.Mock()
    main_globals = {}

    def refuse_page(_):
        main_globals.update(sys.modules["__main__"].__dict__)
        raise PlaywrightError(f"Failed at {server.key()}/studio.css")

    chromium.on_page = refuse_page
    state = (agents.DATA, agents.lead_names.copy(), demo.clock, demo.CAST,
             server.KEY_FILE, server.source, server.address, server.shared)
    with gallery_script(chromium), mock.patch.object(server, "make_server", server_context), mock.patch(
        "threading.Thread", return_value=thread
    ) as make_thread, mock.patch.object(sys, "argv", [str(PICTURES), "stills", "--single-process"]):
        try:
            runpy.run_path(str(PICTURES), run_name="__main__")
        except RuntimeError as error:
            assert str(error) == "Failed at [demo key]/studio.css"
            assert main_globals["DEMO_KEY"] not in "".join(traceback.format_exception(type(error), error, error.__traceback__))
        else:
            raise AssertionError("the script swallowed the Playwright error")

    server_context.assert_called_once_with("localhost", 7257)
    make_thread.assert_called_once_with(target=web.serve_forever)
    thread.start.assert_called_once_with()
    web.shutdown.assert_called_once_with()
    thread.join.assert_called_once_with()
    transport.__exit__.assert_called_once()
    assert chromium.closes == chromium.acquired
    assert chromium.driver == ["enter", "exit"]
    assert not main_globals["work"].exists()
    restored = main_globals["main"].__globals__
    assert all(restored[name] is None for name in ("work", "OUT", "URL", "BASE"))
    assert restored["resource_failures"] == []
    data, leads, clock, cast, key_file, source, address, shared = state
    assert agents.DATA is data and agents.lead_names == leads
    assert demo.clock is clock and demo.CAST is cast
    assert server.KEY_FILE is key_file and server.source is source
    assert server.address is address and server.shared is shared
