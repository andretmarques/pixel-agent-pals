"""Desk header wrapping and focus at normal and enlarged text sizes."""

from studio_bubbles import bubble_fixture
from studio_fit import PANEL_ACCESSOR, panel_response


SIZES = ((390, 844, 200), (390, 844, 100), (820, 900, 100),
         (820, 900, 200), (1180, 820, 100), (1180, 820, 200))
CASES = [(*size, "ordinary") for size in SIZES] + [(*SIZES[0], "unbroken")]

SETTLE = """async dialog => {
    let timer;
    try {
        await Promise.race([
            (async () => {
                await window.panelFixture.shows[0];
                await document.fonts.ready;
                await Promise.all(dialog.getAnimations().map(animation => animation.finished));
                let before;
                for (;;) {
                    await new Promise(resolve => window.layoutFrame(resolve));
                    const after = JSON.stringify([dialog.getBoundingClientRect(),
                        dialog.querySelector('.who').getBoundingClientRect(), dialog.scrollTop]);
                    if (after === before) return;
                    before = after;
                }
            })(),
            new Promise((_, reject) => {
                timer = setTimeout(() => reject(new Error('Panel header did not settle')), 10000);
            })
        ]);
    } finally {
        clearTimeout(timer);
    }
}"""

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


def check_bounds(require, rule, field, rect, bounds, edges):
    low, high = edges
    first = max(bound[low] for bound in bounds)
    last = min(bound[high] for bound in bounds)
    require(rect[low] >= first - 1 and rect[high] <= last + 1, rule,
            f"{field} {low}={rect[low]:.2f} {high}={rect[high]:.2f}; allowed [{first:.2f}, {last:.2f}]")


def check_header(record, title, project, percent, mode, require):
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
                check_bounds(require, f"panel-header-{axis}", name, line,
                             (field_box, record["header"], record["client"]), edges)
    require(max(record["overflow"]) <= 1, "panel-header-horizontal",
            f"header and dialog scroll overflow={record['overflow']}")
    if mode == "unbroken":
        for name, _, _ in fields:
            lines = {round(line["top"]) for line in record[name]["lines"]}
            require(len(lines) > 1, "panel-header-wrap", f"{name}: expected multiple lines, saw {len(lines)}")


def check_panel_header(browser, url, base, scene, require, measure, coverage):
    measured = []
    for width, height, percent, mode in CASES:
        case = dict(width=width, height=height, percent=percent, accessor=PANEL_ACCESSOR)
        state, detail = header_fixture(base, mode)
        project = state["rooms"][0]["project"]
        with measure(f"panel-header-{width}x{height}-{percent}-{mode}"), scene(browser, url, case, state) as (page, _, _errors):
            plate = page.locator('.plate[data-open="0-0"]')
            panel_response(page, url, detail, plate.click, require)
            dialog = page.locator("dialog.panel")
            close = dialog.get_by_role("button", name="Close", exact=True)
            try:
                dialog.evaluate(SETTLE)
                record = dialog.evaluate(HEADER)
                check_header(record, detail["title"], project, percent, mode, require)
                avatar, column = record["avatar"], record["column"]
                side = 7.875 * record["root"]
                require(record["painted"] and avatar["width"] == avatar["height"] == side,
                        "panel-header-avatar", f"expected painted {side}px square, saw {avatar}")
                for edges in (("left", "right"), ("top", "bottom")):
                    check_bounds(require, "panel-header-avatar", "avatar", avatar, (record["client"],), edges)
                    check_bounds(require, "panel-header-close", "Close", record["close"], (record["viewport"],), edges)
                if (width, height, percent) != SIZES[0]:
                    gap, bottom = column["left"] - avatar["right"], column["bottom"] - avatar["bottom"]
                    require(abs(gap - 16) <= 1 and abs(bottom) <= 1, "panel-header-row",
                            f"gap={gap:.2f}, bottom difference={bottom:.2f}")
                else:
                    require(column["top"] >= avatar["bottom"] - 1, "panel-header-wrap",
                            f"text starts at {column['top']:.2f} above avatar bottom {avatar['bottom']:.2f}")
                require(record["focused"] and record["hitsClose"], "panel-header-close",
                        f"focused={record['focused']}, corners hit Close={record['hitsClose']}")
            finally:
                close.click()
                page.wait_for_function("() => panelFixture.closes.length === 1", polling=25)
                require(page.evaluate("""() => panelFixture.closes[0][0] &&
                    !document.querySelector('dialog.panel').open &&
                    document.activeElement === panelFixture.plate('0-0')"""),
                        "panel-header-focus", "trusted Close did not restore focus to the plate")
        measured.append((width, height, percent, mode))
    coverage(measured, CASES, "panel header cases")
