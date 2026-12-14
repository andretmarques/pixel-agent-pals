# pixel-agent-pals

Shows Claude Code and Codex sessions in a pixel studio on any screen on the local network. What it does and how people use it is in [README.md](README.md); what it exposes is in [SECURITY.md](SECURITY.md).

## Where things live

- [pals.py](pals.py): the `pixel-agent-pals` command, the login service (launchd or systemd), uninstall, `statusline`, which saves plan limits, and `attach`, which receives local cross-tool launch reports. Reopening shows the running studio's link without checking the shell for tools. Start checks for tools and saves the current Codex folder for login. On Linux, it checks the final environment for ASCII control characters and invalid UTF-8 before stopping the service. The login service keeps the absolute `CODEX_HOME` path or preserves the configured value if its home directory cannot be expanded.
- [server.py](server.py): key check, pages, JSON, and one snapshot every 10 seconds shared by all viewers. Before the recap, the poller saves the history snapshot and a private copy of its trusted room folders. After the recap, a refresh publishes the rooms and a detail lookup for the Claude and Codex sessions the snapshot seated, including those that went home. Both use the same helper lists. Until the first snapshot is published, requests for real agent panels return 404. A failed refresh keeps the last published pair. A discovery timeout after Claude desks or attached Claude helpers were published uses that same path.
- [agents.py](agents.py): reads Claude Code's files into the snapshot, the detail, `follow`, `digest`, `tokens`, the plan, `first_request` and the recent projects and leads. On each refresh it seats each Codex session using the working folder from its newest log. A folder whose real path lies inside `$CODEX_HOME`, or reaches the home folder under a spelling other than `$HOME`'s, goes to No project. History and the day recap use the rooms from the snapshots. Before seating, it applies local reports to the roots accepted by both readers. A working child with no helpers moves to its parent, and only its helper fields reach that parent. `detail` keeps the Claude listing rows and helper lists from the published snapshot. It uses current Claude transcripts and session metadata for panel details. On a panel cache miss it reads the transcript without resolving project names. Codex panels use the published rows. It owns Claude Code's folders, the plan and the read limits, and re-exports every name other files read as `agents.X`. Code looks a name up in its own module, so a test or `_tools/pictures.py` replaces a name on each module where the code it means to reach looks it up: on `agents` for functions in agents.py and for `server.py` and `pals.py`, which read `agents.X`, and on any other module, such as `places` or `leads`, for its own functions. `project` and `repository` are replaced on `agents` only to count the calls `recent_projects` makes, and a change inside a shared object, such as `agents._labels.clear()` or replacing `agents.os.listdir`, reaches every module that imported that object.
- [codex.py](codex.py): reads Codex's session logs under $CODEX_HOME into agents in the shape agents.py's describe returns. The studio read attaches recorded helpers and retains the latest cleaned assistant update or completed reply for the detail panel. Only the full reader looks up projects from commands. The studio seats Codex sessions beside Claude Code's agents. Without Claude Code the snapshot shows Codex alone, and the start line names what it found.
- [helpers.py](helpers.py): validates and saves private, expiring launch reports and resolves pairs against the roots in a snapshot. It uses qualified IDs from the two readers and ignores conflicts before seating. The report writer and uninstaller lock the same data directory. An installed writer checks that the app entry point still exists after taking the lock.
- [common.py](common.py): what every reader shares: parse, a record's parts, numbers, plurals, the end of the history file, and where Codex keeps its files and whether it is installed (`codex_folder`, `codex_installed`). The lookup returns an absolute path without following symlinks. An unknown user in `CODEX_HOME` makes Codex unavailable. Bounded filesystem reads use daemon threads with one discovery slot and three metadata slots. A late read only frees a slot. The next poll can retry.
- [clean.py](clean.py): the one cleaning step for log text that reaches the page.
- [shell.py](shell.py): whether a shell command runs a test, build or linter.
- [turns.py](turns.py): what the newest records say: activity, progress, question, finished and context.
- [places.py](places.py): which project a folder is, its room name kept across restarts, and which room an agent sits in. A refresh spends up to two seconds on seating metadata and half a second on token attribution, with at most 0.4 seconds per read. An unresolved desk can use No project. A desk waiting to inherit its coordinator’s room retries on the next poll before saving its seat. If the history names are unavailable, provisional room names stay out of the caches and folder mappings.
- [history.py](history.py): the history file. `record` writes stretches of work with the folder registered for the room name in the previous snapshot. An unregistered name omits the folder. A fallback seat can share a registered folder when the names match. `recap` reads the day back.
- [leads.py](leads.py): Claude project coordinators and the threads that sit beside them.
- [demo.py](demo.py): the made-up studio. It returns the same shape as `agents.py`; a test checks that.
- [qr.py](qr.py): the QR code for the link.
- `web/`: the page. `studio.css` holds the color and size tokens, `studio.js` layout, movement and refresh. After a response with `claudePending: true`, the first returning Claude desks establish an alert baseline while Codex alerts continue. `art.js` all pixel art and canvas colors, `scan.html` the page that opens after installing.
- [install.sh](install.sh): install and update. `.gitattributes` keeps `docs/`, `tests/`, `_tools/` and `.github/` out of the download.
- `tests/`: `test_agents.py` holds the shared helpers and runs every `tests/test_*.py` beside it, including `test_readme.py`, which fails when the README or its pictures fall behind the code. Each other file covers one part: `test_turns`, `test_history`, `test_labels` (`modelMark` and `familyLabel` in `web/studio.js`), `test_follow` (`follow` in agents.py), `test_tokens` (`tokens` in agents.py), `test_shell`, `test_codex`, `test_codex_mtime` (Codex log ordering and cache precision), `test_codex_sessions` (Codex sessions in the snapshot, the detail and the recap), `test_leads`, `test_logins` (logins in names), `test_places`, `test_server`, `test_pals` (CLI, status line, readiness, serve and login), `test_startup_ports` (port selection, restart, demo and Wi-Fi links), `test_helpers` (local reports and cross-tool seating), and `test_names` (clean.py, room names, `snapshot` and `recent_projects`). `test_refresh_availability` holds filesystem reads and checks keyed publication, recovery and alerts. `test_refresh_budget` checks combined refresh deadlines and reader clock isolation. No packages.
- `_tools/`: `pictures.py` makes every picture in `docs/` and records what they were made from in `docs/pictures.json`; `stamp.py` computes that record. Never edit those by hand.

At login, a one-second Claude discovery timeout lets Codex publish by itself when the logs are readable. The timed fixtures require a keyed state and reply within five seconds of refresh start. The Claude command keeps its 20-second timeout, and log reads have their own limits.

## Run and check

- `python3 tests/test_agents.py` prints `ok`. It never reads the real `~/.claude` or `~/.codex`, and installs nothing.
- `python3 pals.py demo --local` opens the demo without installing.
- `uv run --no-project --with playwright python _tools/pictures.py` remakes the pictures. Run it when the look changes, and commit the pictures it changes with that change: it leaves unchanged pictures alone.
- `PIXEL_AGENT_PALS_HOME`, `PIXEL_AGENT_PALS_BIN` and `PIXEL_AGENT_PALS_SOURCE` point an install at other folders or a local archive, for testing.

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

Next: [the open issue labelled `next`](https://github.com/andretmarques/pixel-agent-pals/issues?q=is%3Aissue%20state%3Aopen%20label%3Anext). Exactly one open issue carries that label at a time, and the pull request that closes it moves the label to the issue that comes after it.
