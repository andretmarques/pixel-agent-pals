# pixel-agent-pals

Shows Claude Code and Codex sessions in a pixel studio on any screen on the local network. What it does and how people use it is in [README.md](README.md); what it exposes is in [SECURITY.md](SECURITY.md).

## Where things live

- [pals.py](pals.py): the CLI, launchd and systemd services, uninstall, `statusline` for plan limits and `attach` for cross-tool launch reports. Reopening shows the running link. Start detects tools and saves Codex's folder for login. Linux validates the final environment for ASCII control characters and invalid UTF-8 before stopping the service. Login keeps absolute `CODEX_HOME` or preserves the value when its home cannot be expanded.
- [server.py](server.py): key checks, pages, JSON and a shared 10-second snapshot. Before recap it saves history and trusted room folders privately. After recap it publishes rooms, shared helper lists, provider usage and details for seated or departed agents. Real panels return 404 before the first publication. A failed refresh keeps the prior snapshot and detail lookup. A Claude discovery timeout or blocked projects folder can keep sampled Claude desks beside fresh Codex desks and display a Claude warning. Today tracks desks observed by each reader on that poll.
- [agents.py](agents.py): a private collector uses one Claude listing per refresh to gather seats, session metadata and recent leads. The poller reads Codex, joins both readers' seats and helpers, assembles detail rows and expires stale rooms. After assembly, the collector prunes Claude caches for a complete listing and adds leads to rooms on every successful refresh. It then reads plan limits for a complete listing. The server polls fresh Claude tokens after recording history and building the recap. Today keeps Claude token totals and plan fields separate; keyed Codex usage adds optional totals and sanitized project labels beside limits. Raw counts, response IDs and folders stay local. Each snapshot selects Codex's folder once, preserving its symlink spelling; standalone readers resolve it independently. Studio seats Codex by newest-log working folder; the selected Codex data root and its children map to No project. History and day recap use snapshot rooms. Before seating, local reports must resolve in both readers. Helperless children move to their parent; only helper fields follow. `detail` keeps published Claude rows and helper lists. While discovery works, Claude panels use current transcripts and session metadata; during interruption, retained panels use sampled title, request, reply and steps without rereading. Cross-tool links must pass eligibility and conflict checks; retained links need the same published pair and a report stamp within 120 seconds of the last published stamp. Panel cache misses read transcripts without resolving project names; Codex panels use published rows. Only matching root detail supplies a desktop link, with a canonical lowercase UUID (standard variant, version 1–8). It owns Claude folders, plan and read limits, and re-exports the existing `agents.X` API.

  Patch the reader's binding. Server, CLI and tests use qualified `agents.X` lookups. Patch direct imports in `demo.py`, `_tools/stamp.py` and `tests/test_readme.py` on those modules. Shared-object mutations reach all holders. Rebinding changes one lookup. Patch `agents.project` and `agents.repository` for calls from `recent_projects`, and `places` or `leads` for their internal lookups.

  `server.source` defaults to `agents` for detail. Real refresh calls `agents.build_snapshot()`. Substitutes supply `snapshot()` and `detail()`. Pictures sets `agents.DATA` before importing server and sets `server.KEY_FILE` explicitly. A late `agents.DATA` change reaches live helper reports. Import-time paths stay fixed, including `server.KEY_FILE` and `pals.DATA`. `places.HISTORY` comes from `common.DATA`.
- [codex.py](codex.py) scans $CODEX_HOME session logs into agent rows. Studio seats Codex alone or with Claude Code, attaches recorded helpers and retains panels’ latest cleaned assistant update or completed reply. One 8 MiB scan yields Studio’s successful creation receipts (direct or literal shell) and the full reader’s loose matches and command-derived projects. Keyed detail copies null-linked `codex` root rows with desktop URLs, fitted titles and requests. For logs updated within 24 hours, the scan collects optional token measurements and caches up to eight distinct sanitized rate-limit readings per root log. Today picks the latest eligible reading. Windows expire at reset. Clock rollback can predate every retained reading. Forks can copy older reports. Local-day totals sum input minus cached input plus output from earliest native reports through snapshot time. Copies alone and conflicts add nothing. Missing or unusable turn folders use No project. Observation caps are 2,048 per cached version and 16,384 overall. Intake checks 8,192 candidates per log, 32,768 candidates and 16 MiB per collection. Optional intake and summation check a 250 ms deadline. Short reads retry next poll. Studio can recover one batch per poll.
- [codex_index.py](codex_index.py) scans the selected folder’s regular index from byte zero, skips records over 8 MiB and fits eligible roots’ last complete string names for desk and panel. Studio waits at most 0.4 seconds on its dedicated daemon slot. Late lookups finish privately. Reuse requires matching path, device, inode, size, mtime, ctime and eligible IDs.
- [helpers.py](helpers.py): validates and saves private, expiring launch reports and resolves pairs against the roots in a snapshot. It uses qualified IDs from the two readers and ignores conflicts before seating. The report writer and uninstaller lock the same data directory. An installed writer checks that the app entry point still exists after taking the lock.
- [common.py](common.py): what every reader shares: parse, a record's parts, numbers, plurals, the end of the history file, and where Codex keeps its files and whether it is installed (`codex_folder`, `codex_installed`). The lookup returns an absolute path without following symlinks. An unknown user in `CODEX_HOME` makes Codex unavailable. Bounded filesystem reads use daemon threads with one discovery slot and three metadata slots. A late read only frees a slot. The next poll can retry.
- [clean.py](clean.py): the one cleaning step for log text that reaches the page.
- [shell.py](shell.py): recognizes test, build and lint commands plus direct and literal shell pull request commands.
- [turns.py](turns.py): activity, progress, questions, finished state, context, panel request selection and step labels.
- [places.py](places.py): maps folders to projects and persistent room names, then seats agents. The literal HOME path and paths with the same filesystem identity use Home folder. Repository walks stop at HOME and skip worktrees it owns; nested repositories and ordinary folders keep their labels. Each refresh allows two seconds for seating metadata and half a second for Claude token attribution, with at most 0.4 seconds per read. Codex attribution checks up to 256 folders, including cached seat labels, in a separate slot with 100 ms inside the seating deadline. Unresolved desks can use No project. A desk awaiting its coordinator’s room retries next poll before saving its seat. Without history names, provisional room names stay out of caches and folder mappings.
- [history.py](history.py): the history file. `record` writes stretches of work with a folder only when the desk's seat in the previous observed sample had a registered folder. Fallback seats omit the folder even when they share a room name with a registered desk. A change in registration ends the stretch even when the room name stays the same. When Claude discovery fails, the recorder ends confirmed Claude work at the last observed sample. It starts again at the first new visible observation. Affected children that were attached wait for a visible observation too. `recap` groups named rows by host and session ID within each project.
- [leads.py](leads.py): Complete listings prune unlisted requests. Lead caches also retain recent observations. Interruptions skip pruning. Panels never populate them.
- [demo.py](demo.py): the made-up studio. It returns the same shape as `agents.py`; a test checks that.
- [qr.py](qr.py): the QR code for the link.
- `web/`: the page. `studio.css` holds the color and size tokens, `studio.js` layout, movement and refresh. [bubbles.js](web/bubbles.js) fits room activity and question bubbles. [today.js](web/today.js) shares provider labels and available counts between the whiteboard and dialog. The dialog uses one timeline for both tools and includes projects with reported tokens alone. `panel-action.js` renders the action in both panels and checks the URL against the explicit action kind (`claude` or `codex`). If a current detail response has the wrong desk ID or action kind, the panel uses the published row and discards older responses. The warning uses the refresh error. Claude desk updates are silent while `claudePending` is true. The first fresh Claude desks establish an alert baseline after any intervening empty frames. Codex alerts continue throughout. `art.js` all pixel art and canvas colors, `scan.html` the page that opens after installing.
- [install.sh](install.sh): install and update. `.gitattributes` keeps `docs/`, `tests/`, `_tools/` and `.github/` out of the download.
- `tests/`: `test_agents.py` shares fixtures and runs standard-library tests. `test_readme.py` checks coverage, links and picture freshness. `test_labels` checks browser labels. `test_codex_mtime` covers log order and cache precision. `test_refresh_*` covers keyed publication, recovery, deadlines and clock isolation. [test_studio_layout.py](tests/test_studio_layout.py) opts into [plate checks](tests/check_studio_layout.py). [studio_fit.py](tests/studio_fit.py) defines fit cases.
- `_tools/`: `pictures.py` generates `docs/` pictures. `stamp.py` generates `docs/pictures.json` from their inputs. Regenerate both.
  - [check_macos_install.py](_tools/check_macos_install.py) covers `macos-install-claude` (scratch overrides), `macos-install-codex` (default Codex root) and `macos-install-both` (default roots and Claude stub). Mixed mode upgrades after cleanup, verifies ownership and checks the first populated snapshot. `--self-test` uses mocks.
  - [check_linux_install.py](_tools/check_linux_install.py) covers `linux-install` (Codex), `linux-install-claude` (Claude), and `linux-install-both` (default roots). Codex checks clean-uninstall recovery. Mixed mode uses one account. Installer exit allows 25 seconds for identity, publication, replies and MainPID listing. Replacement exit allows 15 seconds to confirm old PID departure. Mock with `python3 -IB _tools/check_linux_install.py --self-test`.
  - Native checks use disposable GitHub runners. Shallow checkouts fetch pinned commits.

Require eight successful Tests jobs on the PR merge and main push SHAs. Linux ends with `pass retirement`. Codex prints `pass pointer` then `pass combined`. After clean uninstall, `linux-install-both` prints `pass upgrade first`, `pass upgrade replacement`, `pass upgrade teardown`, then `pass fixture`. Mac prints `pass cleanup` and `pass native`. Mixed Mac prints `pass upgrade` after upgrade teardown.

At login, the one-second Claude discovery deadline lets readable Codex logs publish alone. Timed fixtures require keyed state and reply within five seconds of refresh start. The Claude command keeps its 20-second timeout, and log reads have separate limits.

## Run and check

- `python3 tests/test_agents.py` prints `ok` without installs or reads from the real `~/.claude` or `~/.codex`.
- Set up the browser checks from the repository root.

  ```sh
  layout_env=$(mktemp -d)
  python3 -m venv "$layout_env"
  . "$layout_env/bin/activate"
  python3 -m pip install 'playwright==1.65.3'
  python3 -m playwright install chromium firefox webkit
  PALS_STUDIO_LAYOUT=1 python3 tests/test_agents.py
  ```

- `python3 tests/check_studio_layout.py` defaults to `--plates-only` (16 cases plus the coordinator slot per engine). `--bubbles-only` checks 48 activity cases, 144 settled visits and 25 extra low-wall, cross-room and resize visits per engine.
- `python3 tests/check_studio_layout.py --fit-only` emulates Home Screen standalone. Each engine measures 40 cases, 24 tab/standalone pairs, 24 boards and 2 call cases across 64 observations.
- Exit codes are 0 for success, 1 for layout or coverage faults and 2 for input, setup or browser errors.
- The separate Ubuntu [Studio layout](.github/workflows/studio-layout.yml) job must pass on the PR merge revision and main push.
- `python3 pals.py demo --local` opens the demo without installing.
- Regenerate pictures with `uv run --no-project --with playwright python _tools/pictures.py` and commit updates with visual changes.
- `PIXEL_AGENT_PALS_HOME`, `PIXEL_AGENT_PALS_BIN` and `PIXEL_AGENT_PALS_SOURCE` override install folders or the source archive.

## Rules

- Python standard library only, 3.9 or newer, and no build step. The install must stay one command with no questions.
- Read-only: never write to Claude Code's folders or settings.
- Everything except `/icon.png` needs the key. Never log or commit a real key.
- Sizes in rem, spacing in px, colors only from tokens in `studio.css` or palettes in `art.js`.
- Six rooms with 12 agents fit one screen at 1180x820. Agent names are at least 1.0625rem and text contrast at least 4.5:1, day and evening. With Reduce Motion on, mascots change place without walking.
- Demo data and pictures use invented projects only.
- A change people will notice updates the README in the same pull request. `tests/test_readme.py` fails when its pictures, commands, numbers or kinds of information fall behind; add a new kind of information to `COVERED` there.

## Status

Open work lives in [GitHub issues](https://github.com/andretmarques/pixel-agent-pals/issues).

Next: [the open issue labelled `next`](https://github.com/andretmarques/pixel-agent-pals/issues?q=is%3Aissue%20state%3Aopen%20label%3Anext). This file owns the contributor rule; `.github/workflows/check-next.yml` checks it with read-only `issues: read`, and only the authenticated `gh` step receives `GH_TOKEN`. Exactly one open issue carries that label at a time. After a pull request that closes the labelled issue merges, the label moves to the issue that comes next. If the backlog is empty, write `Next: none`. When work returns, label one open issue `next` and restore the link.
