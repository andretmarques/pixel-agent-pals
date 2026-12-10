# pixel-agent-pals

Shows Claude Code agents as a pixel studio on any screen on the local network. What it does and how people use it is in [README.md](README.md); what it exposes is in [SECURITY.md](SECURITY.md).

## Where things live

- [pals.py](pals.py): the `pixel-agent-pals` command, the login service (launchd or systemd) and uninstall.
- [server.py](server.py): key check, pages, JSON, and one snapshot every 10 seconds shared by all viewers.
- [agents.py](agents.py): reads Claude Code's files. Every read tolerates missing or half-written data.
- [demo.py](demo.py): the made-up studio. It returns the same shape as `agents.py`; a test checks that.
- [qr.py](qr.py): the QR code for the link.
- `web/`: the page. `studio.css` holds the color and size tokens, `studio.js` layout, movement and refresh, `art.js` all pixel art and canvas colors, `scan.html` the page that opens after installing.
- [install.sh](install.sh): install and update. `.gitattributes` keeps `docs/`, `tests/`, `_tools/` and `.github/` out of the download.
- `tests/`: `test_agents.py` runs every check, including those of `test_names.py`. No packages.
- `_tools/`: makes every picture in `docs/`. Never edit those by hand.

## Run and check

- `python3 tests/test_agents.py` prints `ok`. It never reads the real `~/.claude`, and installs nothing.
- `python3 pals.py demo --local` opens the demo without installing.
- `uv run --no-project --with playwright python _tools/pictures.py` remakes the pictures. Run it when the look changes, and commit pictures rarely: every version stays in git history.
- `PIXEL_AGENT_PALS_HOME`, `PIXEL_AGENT_PALS_BIN` and `PIXEL_AGENT_PALS_SOURCE` point an install at other folders or a local archive, for testing.

## Rules

- Python standard library only, 3.9 or newer, and no build step. The install must stay one command with no questions.
- Read-only: never write to Claude Code's folders or settings.
- Everything except `/icon.png` needs the key. Never log or commit a real key.
- Sizes in rem, spacing in px, colors only from tokens in `studio.css` or palettes in `art.js`.
- Six rooms with 12 agents fit one screen at 1180x820. Agent names are at least 1.0625rem and text contrast at least 4.5:1, day and evening. With Reduce Motion on, mascots change place without walking.
- Demo data and pictures use invented projects only.

## Status

Open work lives in [GitHub issues](https://github.com/andretmarques/pixel-agent-pals/issues).
