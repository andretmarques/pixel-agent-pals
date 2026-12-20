# pixel-agent-pals

Shows Claude Code and Codex sessions in a pixel studio on any screen on the local network. What it does and how people use it is in [README.md](README.md); what it exposes is in [SECURITY.md](SECURITY.md).

## Where things live

- [pals.py](pals.py) owns the CLI, launchd and systemd services, `statusline`, `attach` and uninstall. Reopen returns the running link. Start detects tools and saves the Codex folder for login. Linux rejects invalid UTF-8 and ASCII controls before stopping the service. Login preserves absolute `CODEX_HOME` and unexpandable values. Uninstall locks history, removes the app, rechecks and removes the owned command link and launcher. The command can retry failures before app removal.
- [server.py](server.py): key checks, pages, JSON and a shared 10-second snapshot. Before recap it saves history and trusted room folders privately. After recap it publishes rooms, shared helper lists, provider usage and details for seated or departed agents. Real panels return 404 before the first publication. A failed refresh keeps the prior snapshot and detail lookup. A Claude discovery timeout or blocked projects folder can keep sampled Claude desks beside fresh Codex desks and display a Claude warning. Today tracks desks observed by each reader on that poll.
- [agents.py](agents.py) uses one private Claude collector for seats, metadata and leads. The poller joins both providers, assembles details and expires stale rooms first. The collector then adds leads; fresh listings also prune caches and read limits. The server polls Claude tokens only for fresh listings, after recording history and recap. Today separates Claude counts from plan limits and publishes optional Codex totals and cleaned labels. Raw counts, response IDs and folders stay local. Snapshots resolve Codex's folder once with its symlink spelling. Standalone readers resolve it independently. Studio seats Codex by newest-log working folder, and the data root and its children use No project. History uses snapshot rooms. Both readers must resolve local launch reports. Only helper fields and `crossHost: true` follow a helperless child to its parent. Retaining links requires an eligible, conflict-free published pair and a report within 120 seconds of the last published stamp. Claude panels use live transcripts and metadata or retain sampled titles, requests, replies and steps during interruptions. Cache misses skip project resolution. Codex panels use published rows. Matching root details provide desktop links for canonical lowercase UUIDs with standard variant and versions 1–8. Owns Claude folders, plan and read limits and re-exports `agents.X`.

  Patch the reader's binding. Server, CLI and tests use qualified `agents.X` lookups. Patch direct imports in `demo.py`, `_tools/stamp.py` and `tests/test_readme.py` on those modules. Shared-object mutations reach all holders. Rebinding changes one lookup. Patch `agents.project` and `agents.repository` for calls from `recent_projects`, and `places` or `leads` for their internal lookups.

  `server.source` defaults to `agents` for detail. Live refresh calls `agents.build_snapshot()`. Substitutes supply `snapshot()` and `detail()`. The gallery uses temporary `agents.DATA` and `server.KEY_FILE` paths with demo snapshots. Helper reports read `agents.DATA` at runtime. `server.KEY_FILE` and `pals.DATA` keep import-time defaults. `places.HISTORY` uses `common.DATA`.
- [codex.py](codex.py) imports [codex_discovery.py](codex_discovery.py) for $CODEX_HOME walks and sweep timing. It builds desks, attaches helpers and keeps the latest cleaned assistant update or reply for panels. One 8 MiB scan yields Studio’s successful creation receipts (direct or literal shell) and the full reader’s loose matches and command-derived projects. Keyed detail copies null-linked `codex` root rows with desktop URLs, fitted titles and requests. For logs updated within 24 hours, the scan collects optional token measurements and caches up to eight distinct sanitized rate-limit readings per root log. Today picks the latest eligible reading. Windows expire at reset. Clock rollback can predate every retained reading. Forks can copy older reports. Local-day totals sum input minus cached input plus output from earliest native reports through snapshot time. Copies alone and conflicts add nothing. Missing or unusable turn folders use No project. Observation caps are 2,048 per cached version and 16,384 overall. Intake checks 8,192 candidates per log, 32,768 candidates and 16 MiB per collection. Optional intake and summation check a 250 ms deadline. Short reads retry next poll. Studio can recover one batch per poll.
- [codex_index.py](codex_index.py) scans the selected folder’s regular index from byte zero, skips records over 8 MiB and fits eligible roots’ last complete string names for desk and panel. Studio waits at most 0.4 seconds on its dedicated daemon slot. Late lookups finish privately. Reuse requires matching path, device, inode, size, mtime, ctime and eligible IDs.
- [helpers.py](helpers.py): validates and saves private, expiring launch reports and resolves pairs against the roots in a snapshot. It uses qualified IDs from the two readers and ignores conflicts before seating. The report writer and uninstaller lock the same data directory. An installed writer checks that the app entry point still exists after taking the lock.
- [common.py](common.py): what every reader shares: parse, a record's parts, numbers, plurals, the end of the history file, and where Codex keeps its files and whether it is installed (`codex_folder`, `codex_installed`). The lookup returns an absolute path without following symlinks. An unknown user in `CODEX_HOME` makes Codex unavailable. Bounded filesystem reads use daemon threads with one discovery slot and three metadata slots. A late read only frees a slot. The next poll can retry.
- [clean.py](clean.py): the one cleaning step for log text that reaches the page.
- [shell.py](shell.py): recognizes test, build and lint commands plus direct and literal shell pull request commands.
- [turns.py](turns.py): activity, progress, questions, finished state, context, panel request selection and step labels.
- [places.py](places.py) seats agents and preserves room names. HOME and its filesystem aliases use Home folder. Walks stop at HOME and skip its worktrees. Nested repositories and ordinary folders keep their labels. Seating allows two seconds, Claude attribution 0.5 seconds and reads at most 0.4 seconds each. Codex checks up to 256 folders including cached seats in a separate 100 ms slot inside seating. Unresolved desks may use No project. Desks awaiting a coordinator’s room or history retry registration next poll. Provisional labels stay out of folder maps and caches. A worker streams legacy history beyond the recap window and checkpoints the last valid name per path in journal order, with replay offsets per history inode. Late workers can save the checkpoint for the next refresh.
- [history.py](history.py) records work using the previous observed registered seat’s folder. Fallbacks omit folders. Registration changes split work even if the room name stays. Claude discovery failure ends confirmed work at the last observation. Claude work and affected helpers wait for a visible observation to restart. Recap groups named rows by host and session ID per project, reading 1,000,000 bytes plus a line-boundary byte. Appends crossing 2,000,000 bytes keep complete recap rows. The writer syncs names and both offsets before replacing history. Writers, migration commits and uninstall lock the data directory.
- [leads.py](leads.py): Complete listings prune unlisted requests. Lead caches also retain recent observations. Interruptions skip pruning. Panels never populate them.
- [demo.py](demo.py): the made-up studio. It returns the same shape as `agents.py`; a test checks that.
- [qr.py](qr.py): the QR code for the link.
- `web/`: the page. `studio.css` holds color and size tokens, `studio.js` layout, movement and refresh, `spotlight.js` TV close-ups and refocusing. Portrait keeps the first fit. Calls reserve coordinator space before visits. [bubbles.js](web/bubbles.js) fits room activity and question bubbles. [today.js](web/today.js) owns limit windows, their clock, the whiteboard and dials. The dialog uses one timeline for both tools, with token-only projects. `panel-action.js` renders the action in both panels and checks the URL against the action kind (`claude` or `codex`). If a current detail response has the wrong desk ID or action kind, the panel uses the published row and discards older responses. The warning uses the refresh error. `claude`-action desks stay silent from `claudePending` until the first fresh ones, across empty frames. `crossHost: true` helpers leave no desk of their own. Codex alerts continue throughout. `art.js` pixel art, dial and canvas colors, `scan.html` the post-install page.
- [install.sh](install.sh): install and update. `.gitattributes` keeps `docs/`, `tests/`, `_tools/` and `.github/` out of the download.
- `tests/`: `test_agents.py` shares fixtures and runs standard-library tests. `test_readme.py` checks coverage, links and picture freshness. `test_labels` checks browser labels. `test_codex_mtime` covers log order and cache precision. `test_refresh_*` covers keyed publication, recovery, deadlines and clock isolation. [test_studio_layout.py](tests/test_studio_layout.py) opts into [plate checks](tests/check_studio_layout.py). [studio_fit.py](tests/studio_fit.py) defines fit cases and [studio_gauges.py](tests/studio_gauges.py) dial cases.
- `_tools/`: `pictures.py` generates `docs/` pictures. `stamp.py` generates `docs/pictures.json` from their inputs. Regenerate both.
  - [check_macos_install.py](_tools/check_macos_install.py) covers `macos-install-claude` (scratch overrides), `macos-install-codex` (default Codex root) and `macos-install-both` (default roots and Claude stub). Mixed mode observes the browser’s scan request before checking assets, desks and replies, then checks upgrade and cleanup. `--self-test` uses mocks.
  - [check_linux_install.py](_tools/check_linux_install.py) covers `linux-install` (Codex), `linux-install-claude` (Claude), and `linux-install-both` (default roots) in one account from [check_linux_creator.py](_tools/check_linux_creator.py). [check_linux_workers.py](_tools/check_linux_workers.py) runs fixtures and [check_linux_upgrade.py](_tools/check_linux_upgrade.py). Codex checks clean-uninstall recovery. Installer exit allows 25 seconds for identity, publication, replies and MainPID listing; replacement, 15 for old PID departure. `--self-test` mocks them: [check_linux_install_selftest.py](_tools/check_linux_install_selftest.py), [check_linux_creator_selftest.py](_tools/check_linux_creator_selftest.py), [check_linux_upgrade_selftest.py](_tools/check_linux_upgrade_selftest.py).
  - Native checks use disposable GitHub runners. Shallow checkouts fetch pinned commits.

Require eight successful Tests jobs on the PR merge and main push SHAs. Linux ends with `pass retirement`. Codex prints `pass pointer` then `pass combined`. After clean uninstall, `linux-install-both` prints `pass upgrade first`, `pass upgrade replacement`, `pass upgrade teardown`, then `pass fixture`. Mac prints `pass cleanup` and `pass native`. Mixed Mac prints `pass browser scan` before `pass assets` and `pass upgrade` after teardown.

At login, the one-second Claude discovery deadline lets readable Codex logs publish alone. Timed fixtures require keyed state and reply within five seconds of refresh start. The Claude command keeps its 20-second timeout, and log reads have separate limits.

## Run and check

- `python3 tests/test_agents.py` prints `ok` without installs or reads from the real `~/.claude` or `~/.codex`.
- Set up browser checks from the repository root.

  ```sh
  layout_env=$(mktemp -d)
  python3 -m venv "$layout_env"
  . "$layout_env/bin/activate"
  python3 -m pip install 'playwright==1.65.3'
  python3 -m playwright install chromium firefox webkit
  PALS_STUDIO_LAYOUT=1 python3 tests/test_agents.py
  ```

- `python3 tests/check_studio_layout.py` defaults to `--plates-only` (16 cases plus the coordinator slot per engine). `--bubbles-only` checks 48 activity cases, 144 settled visits and 25 extra low-wall, cross-room and resize visits per engine.
- `python3 tests/check_studio_layout.py --fit-only` emulates the Home Screen app. Per engine it records 64 observations, 40 cases, 24 tab/standalone pairs, 24 boards and 2 calls. It checks coordinator rooms, panels, TV close-ups, limit dials and focus-return.
- Exit 0 passes. Exit 1 flags layout or coverage faults. Exit 2 flags setup, input or browser errors.
- Ubuntu [Studio layout](.github/workflows/studio-layout.yml) must pass on the PR merge and main push.
- `python3 pals.py demo --local` opens the demo without installing.
- Regenerate pictures with `uv run --no-project --with playwright python _tools/pictures.py` and commit visual updates.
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
