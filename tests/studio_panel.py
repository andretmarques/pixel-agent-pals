"""The desk panel: header wrapping and focus at normal and enlarged text sizes, and reopen and refresh races."""

from itertools import product

from studio_bubbles import bubble_fixture
from studio_scene import STABILIZE, coverage, require, scene


SIZES = ((390, 844, 200), (390, 844, 100), (820, 900, 100),
         (820, 900, 200), (1180, 820, 100), (1180, 820, 200))
CASES = [(*size, "ordinary") for size in SIZES] + [(*SIZES[0], "unbroken")]

HEADER = """dialog => {
    const header = dialog.querySelector('.who'), portrait = header.querySelector('canvas');
    const close = dialog.querySelector('.close'), control = close.getBoundingClientRect();
    const box = node => node.getBoundingClientRect().toJSON();
    const frame = box(dialog), left = frame.left + dialog.clientLeft, top = frame.top + dialog.clientTop;
    const client = {
        left: Math.max(0, left), right: Math.min(innerWidth, left + dialog.clientWidth),
        top: Math.max(0, top), bottom: Math.min(innerHeight, top + dialog.clientHeight)
    };
    const field = selector => {
        const node = header.querySelector(selector);
        if (!node) return null;
        const range = document.createRange();
        range.selectNodeContents(node);
        const style = getComputedStyle(node);
        return {
            text: node.textContent, size: parseFloat(style.fontSize), box: box(node), overflowY: style.overflowY,
            lines: [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0).map(r => r.toJSON())
        };
    };
    const hitsClose = [control.left + 2, control.right - 2].every(x =>
        [control.top + 2, control.bottom - 2].every(y => close.contains(document.elementFromPoint(x, y))));
    const pixels = portrait.getContext('2d').getImageData(0, 0, portrait.width, portrait.height).data;
    return {
        root: parseFloat(getComputedStyle(document.documentElement).fontSize),
        title: field('#panel-name'), project: field('p'), client, header: box(header),
        avatar: box(portrait), column: box(header.querySelector('div')), painted: pixels.some((value, i) => i % 4 === 3 && value > 0),
        close: control.toJSON(), hitsClose, focused: close === document.activeElement,
        viewport: {left: 0, right: innerWidth, top: 0, bottom: innerHeight},
        scrollTop: dialog.scrollTop, scrollLeft: dialog.scrollLeft,
        overflow: [header.scrollWidth - header.clientWidth, dialog.scrollWidth - dialog.clientWidth]
    };
}"""


def header_fixture(base, mode):
    state = bubble_fixture(dict(rooms=1, desks=2, activity="short", mode="questions"), base)
    room = state["rooms"][0]
    title = "Review the field guide"
    if mode == "unbroken":
        title = "FieldGuideRelease"
        room["project"] = "MoonbaseApplicationBuild"
    detail = dict(room["agents"][0], title=title, request="Check the release draft.",
                  message="The new draft is ready.", steps=["Checked the links", "Saved the draft"])
    return state, detail


def check_bounds(rule, field, rect, bounds, edges):
    low, high = edges
    first = max(bound[low] for bound in bounds)
    last = min(bound[high] for bound in bounds)
    require(rect[low] >= first - 1 and rect[high] <= last + 1, rule,
            f"{field} {low}={rect[low]:.2f} {high}={rect[high]:.2f}; allowed [{first:.2f}, {last:.2f}]")


def check_header(record, title, project, percent, mode):
    root = 16 * percent / 100
    require(record["root"] == root, "panel-header-font", f"root={record['root']}, expected {root}")
    require(record["scrollTop"] == record["scrollLeft"] == 0, "panel-header-origin",
            f"scrollTop={record['scrollTop']}, scrollLeft={record['scrollLeft']}")
    fields = (("project", project, root), ("title", title, 1.5 * root))
    for name, text, size in fields:
        field = record[name]
        require(field and field["text"] == text and field["size"] == size, "panel-header-text",
                f"{name}: expected {text!r} at {size}px, saw {field and (field['text'], field['size'])}")
        require(field["lines"], "panel-header-text", f"{name}: no visible text fragments")
    for edges, axis in ((("left", "right"), "horizontal"), (("top", "bottom"), "vertical")):
        for name, _, _ in fields:
            field = record[name]
            field_box = field["box"]
            if axis == "vertical" and name == "title" and field["overflowY"] == "visible":
                # Firefox's Range font metrics extend up to 1.4px beyond the visible title's line-height box.
                field_box = {"top": field_box["top"] - 1, "bottom": field_box["bottom"] + 1}
            for line in field["lines"]:
                check_bounds(f"panel-header-{axis}", name, line,
                             (field_box, record["header"], record["client"]), edges)
    require(max(record["overflow"]) <= 1, "panel-header-horizontal",
            f"header and dialog scroll overflow={record['overflow']}")
    if mode == "unbroken":
        for name, _, _ in fields:
            lines = {round(line["top"]) for line in record[name]["lines"]}
            require(len(lines) > 1, "panel-header-wrap", f"{name}: expected multiple lines, saw {len(lines)}")


def check_panel_header(browser, url, base, measure):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    settle = f"""dialog => ({STABILIZE})(() => [dialog.getBoundingClientRect(),
        dialog.querySelector('.who').getBoundingClientRect(), dialog.scrollTop], {{
        beforeFonts: () => window.panelFixture.shows[0],
        afterFonts: () => Promise.all(dialog.getAnimations().map(animation => animation.finished)),
        message: 'Panel header did not settle'
    }})"""
    measured = []
    for width, height, percent, mode in CASES:
        case = dict(width=width, height=height, percent=percent, accessor=PANEL_ACCESSOR)
        state, detail = header_fixture(base, mode)
        project = state["rooms"][0]["project"]
        tag = f"panel-header-{width}x{height}-{percent}-{mode}"
        with measure(tag), scene(browser, url, case, state) as (page, _, _errors):
            plate = page.locator('.plate[data-open="0-0"]')
            panel_response(page, url, detail, plate.click)
            dialog = page.locator("dialog.panel")
            close = dialog.get_by_role("button", name="Close", exact=True)
            geometry_error = None
            try:
                with measure(tag):
                    dialog.evaluate(settle)
                    record = dialog.evaluate(HEADER)
                    check_header(record, detail["title"], project, percent, mode)
                    avatar, column = record["avatar"], record["column"]
                    side = 7.875 * record["root"]
                    require(record["painted"] and avatar["width"] == avatar["height"] == side,
                            "panel-header-avatar", f"expected painted {side}px square, saw {avatar}")
                    for edges in (("left", "right"), ("top", "bottom")):
                        check_bounds("panel-header-avatar", "avatar", avatar, (record["client"],), edges)
                    if (width, height, percent) != SIZES[0]:
                        gap, bottom = column["left"] - avatar["right"], column["bottom"] - avatar["bottom"]
                        require(abs(gap - 16) <= 1 and abs(bottom) <= 1, "panel-header-row",
                                f"gap={gap:.2f}, bottom difference={bottom:.2f}")
                    else:
                        require(column["top"] >= avatar["bottom"] - 1, "panel-header-wrap",
                                f"text starts at {column['top']:.2f} above avatar bottom {avatar['bottom']:.2f}")
                with measure(tag):
                    for edges in (("left", "right"), ("top", "bottom")):
                        check_bounds("panel-header-close", "Close", record["close"], (record["viewport"],), edges)
                    require(record["focused"] and record["hitsClose"], "panel-header-close",
                            f"focused={record['focused']}, corners hit Close={record['hitsClose']}")
            except Exception as error:
                geometry_error = error
            try:
                with measure(tag):
                    try:
                        close.click()
                        page.wait_for_function("() => panelFixture.closes.length === 1", polling=25)
                    except PlaywrightTimeout as error:
                        require(False, "panel-header-focus", f"trusted Close timed out: {error}")
                    require(page.evaluate("""() => panelFixture.closes[0][0] &&
                        !document.querySelector('dialog.panel').open &&
                        document.activeElement === panelFixture.plate('0-0')"""),
                            "panel-header-focus", "trusted Close did not restore focus to the plate")
            except Exception as error:
                if geometry_error is None:
                    raise
                raise RuntimeError(f"{geometry_error} | Close: {error}") from geometry_error
            if geometry_error is not None:
                raise geometry_error
        measured.append((width, height, percent, mode))
    coverage(measured, CASES, "panel header cases")


PANEL_ACCESSOR = """
const panels = window.panelFixture = {
    closes: [], shows: [],
    plate: id => document.querySelector(`.plate[data-open="${id}"]`),
    state: () => [openId, panelRequest, panelFloor, panel.open, opener && opener === panels.plate(openId)],
    view: () => [panels.detail(), document.activeElement === panel.querySelector('.close')],
    detail() {
        const section = name => [...panel.querySelectorAll('section')].find(s => s.firstChild.textContent === name);
        const said = name => section(name)?.querySelector('.said')?.textContent ?? null;
        return [panel.querySelector('#panel-name')?.textContent ?? null, said('Working on'), said('Last message'),
            [...(section('Recent steps')?.querySelectorAll('ol li') ?? [])].map(li => li.textContent)];
    },
    reopen(id) {
        panel.querySelector('.close').click();
        const closed = !panel.open, target = panels.plate(id);
        target.focus();
        target.click();
        return [closed, panels.closes.length, panels.state(), panels.detail()];
    },
    hook(path, handle) {
        const original = get;
        get = async url => {
            if (url !== path) return original(url);
            get = original;
            const response = await original(url), json = response.json.bind(response);
            response.json = async () => handle(await json());
            return response;
        };
    }
};
const showDesk = showPanel;
showPanel = id => {
    const pending = showDesk(id);
    panels.shows.push(pending);
    return pending;
};
panel.addEventListener('close', event => panels.closes.push([event.isTrusted, panels.state()]));
"""


def panel_response(page, url, detail, action, *, parked=False):
    address = f"{url}agent/{detail['id']}.json"
    def deliver(route):
        try:
            if parked:
                page.wait_for_function("() => panelFixture.closes.length === 1", polling=25)
        finally:
            route.fulfill(json=detail)

    page.route(address, deliver, times=1)
    with page.expect_response(address) as receipt:
        result = action()
    response = receipt.value
    require(response.url == address and response.request.method == "GET"
            and response.request.resource_type == "fetch" and response.status == 200 and response.json() == detail,
            "panel-receipt", f"{detail['id']}: {detail['title']} receipt mismatch")
    return result


def check_panel_refresh(page):
    before, during, count = page.evaluate("""async () => {
        let closed;
        panelFixture.hook('state.json', body => {
            document.querySelector('.panel .close').click();
            closed = panelFixture.state();
            return body;
        });
        await studioLayout.refresh();
        const refreshed = panelFixture.state();
        await Promise.all(panelFixture.shows);
        return [closed, refreshed, panelFixture.shows.length];
    }""")
    page.wait_for_function("() => panelFixture.closes.length === 1", polling=25)
    after = page.evaluate("() => panelFixture.closes[0]")
    require(before == during == ["0-0", 2, 2, False, True]
            and after == [True, [None, 3, 3, False, None]] and count == 2,
            "panel-refresh", f"0-0 dismissed refresh: closed={before}, refreshed={during}, close={after}, details={count}")


def check_panel_reopen(browser, url, base, measure):
    modes = ("same", "different", "same-stale", "different-stale", "dismissed-refresh")
    cases, measured = list(product(((820, 900), (390, 844)), modes)), []
    state = bubble_fixture(dict(rooms=1, desks=2, activity="short", mode="questions"), base)
    first, second = state["rooms"][0]["agents"]
    for (width, height), mode in cases:
        case = dict(width=width, height=height, percent=200, accessor=PANEL_ACCESSOR)
        with measure(f"panel-{mode}-{width}x{height}"), scene(browser, url, case, state) as (page, _, _errors):
            target = second if mode.startswith("different") else first
            aid, stale, refresh = target["id"], mode.endswith("-stale"), mode == "dismissed-refresh"
            old, new = (dict(row, title=f"Title {label}", request=f"Request {label}", message=f"Reply {label}",
                             steps=[f"First {label}", f"Second {label}"])
                        for row, label in ((first, "0-0 old"), (target, f"{aid} new")))
            fields = ("title", "request", "message", "steps")
            requests = []
            page.on("request", lambda request: requests.append(request.url) if "/agent/" in request.url else None)
            try:
                if stale:
                    page.evaluate("""() => {
                        const gate = new Promise(resolve => { panelFixture.release = resolve; });
                        panelFixture.hook('agent/0-0.json', body => {
                            panelFixture.parked = true;
                            return gate.then(() => body);
                        });
                    }""")
                panel_response(page, url, old, page.locator('.plate[data-open="0-0"]').click)
                if stale:
                    page.wait_for_function("() => panelFixture.parked", polling=25)
                else:
                    require(page.evaluate("async () => { await panelFixture.shows[0]; return panelFixture.detail(); }")
                            == [old[field] for field in fields], "panel-initial", "0-0 first detail did not paint")
                action = "() => studioLayout.refresh()" if refresh else "id => panelFixture.reopen(id)"
                summary = panel_response(page, url, new, lambda: page.evaluate(action, aid), parked=not refresh)
                detail = page.evaluate("async () => { await panelFixture.shows[1]; return panelFixture.view(); }")
            finally:
                page.evaluate("async () => { panelFixture.release?.(); await panelFixture.shows[0]; }")
            expected = [new[field] for field in fields]
            if refresh:
                require(detail[0] == expected, "panel-refresh-open", "0-0 open refresh did not paint")
                page.route(f"{url}agent/0-0.json", lambda route: route.fulfill(json=new))
                check_panel_refresh(page)
            else:
                active, after = [aid, 2, 2, True, True], page.evaluate("() => panelFixture.closes[0]")
                require(summary == [True, 0, active, [target["name"], None, None, []]] and after == [True, active],
                        "panel-reopen", f"{aid}: summary state={summary[:3]}, native close={after}")
                require(detail == [expected, True] == page.evaluate("() => panelFixture.view()"),
                        "panel-detail", f"{aid}: current detail or focus changed")
                page.locator(".panel .close").press("Escape" if aid == "0-1" else "Enter")
                page.wait_for_function("() => panelFixture.closes.length === 2", polling=25)
                require(page.evaluate("id => panelFixture.closes[1][0] && document.activeElement === panelFixture.plate(id)", aid),
                        "panel-focus", f"{aid}: dismissal did not focus the plate")
            require(requests == [f"{url}agent/0-0.json", f"{url}agent/{aid}.json"],
                    "panel-requests", f"{aid}: expected two detail GETs, saw {len(requests)}")
        measured.append(((width, height), mode))
    coverage(measured, cases, "panel race cases")
