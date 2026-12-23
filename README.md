<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/hero.png">
  <img src="docs/hero.gif" alt="Four Claude Code mascots and four Codex robots wave in front of a tablet and phone showing project rooms. An agent walks to the front desk to ask a question, then returns to work.">
</picture>

# pixel-agent-pals

Keep your Claude Code and Codex sessions in view while you work. Each project is a room, with a desk for each agent. When a session needs your attention, its pal heads to the front desk.

[Quick start](#quick-start) · [Take the tour](#what-its-for) · [Read the studio](#read-the-studio)

## Quick start

Start on the Mac or Linux computer where your sessions run. Check `python3 --version` for Python 3.9 or newer and `curl --version` for curl. Linux needs a working systemd user service manager. If you just installed Claude Code or Codex, open the tool once so it can create its local files.

1. **Install Pals.** The same command works with either tool or both. You can [read the installer](install.sh) first.

   ```sh
   curl -fsSL https://raw.githubusercontent.com/andretmarques/pixel-agent-pals/main/install.sh | sh
   ```

   The studio opens to devices on your trusted Wi-Fi by default. To keep it on this computer from the first start, choose loopback by changing the end of the command to `| sh -s -- --local`. To choose a port as well, use `| sh -s -- --local --port 7258`.

2. **Open the studio.** Use the link the installer prints. If the scan page opens, choose **Open it on this computer**. In Wi-Fi mode, scan the QR code on a phone or tablet connected to the same trusted network. The link gives viewers access to your project names and replies. The studio starts again when you log in. [What the studio shares](#privacy)
3. **Give a session a task.** Open a project folder and choose how you want to use Pals.

   | Your setup | What to do |
   | --- | --- |
   | Claude Code alone | Send a prompt in Claude Code. Tap its desk to read the reply. |
   | Codex alone | Send a prompt in Codex. Tap its desk to read the reply. |
   | Both tools | Open the same project folder in each tool and send both a prompt. Open either desk from the shared room. |

<img src="docs/scan.png" alt="Pals scan page with an example QR code and an Open it on this computer button" width="640">

*Scan the code from another device on the same Wi-Fi, or open the studio on this computer.*

The installer runs as your user and needs no sudo or extra packages. Run `pixel-agent-pals` for the saved link. If the installer prints a full path for the command, use that path. Run `pixel-agent-pals demo --local` to explore a sample studio before using your sessions.

## Integrations

Both tools show desks, a Today timeline, the last message and helpers when their local records contain them. Two sessions in the same project each get a desk. When one session launches the other, the launcher can [show the child as a helper](#show-a-helper-from-the-other-tool).

| What the studio reads | Claude Code | Codex |
| --- | --- | --- |
| Sessions | `claude agents --json` and local transcripts | Recent session logs and the local session index |
| Front desk | Questions and permission prompts reported as waiting | Supported command approval requests |
| Panel details | Full title and latest request, recent steps, context usage and pull request links when available | Full title and latest request, recent steps with fixed command labels and cleaned file names, latest usable assistant update or completed reply, context usage and reported pull request links when available |
| Work and plan usage | Work timeline, Claude tokens and optional plan limits | Work timeline, reported Codex tokens and recent rate-limit reports |
| Project coordinator and links | Local project threads. **Open in Claude** when Remote Control supplies a link | **Open in Codex** for eligible local threads |

Codex’s question form stays in the Codex session. See [optional setup](#optional-setup) for custom folders, Claude Code plan figures and Remote Control links.

## What it's for

### Catch a question or approval

Keep the studio on a second screen while you work. When a call appears, tap it to see the full question or the reason Codex gave for a command approval. Go back to the session that sent it to answer or approve. Use the [sound button](#read-the-studio) if you want to hear calls while looking elsewhere.

Calls appear oldest first. If the front desk fills up, the rest wait at their desks. When a coordinator follows a call, the studio keeps space beside the caller so the card stays in place during the visit.

![A pal at the front desk asks whether to keep the crater photo on phones or make room for the sign-up button, and the Claude 5-hour dial below Today reads 86% in amber](docs/question.png)

*Tap the yellow call card to read the whole question.*

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/mixed-room.png">
  <img src="docs/mixed-room.gif" alt="Four agents share recipe-box. Sol walks to the front desk. Its call reads Run the recipe conversion tests? Sol returns to its desk while the other three keep working.">
</picture>

*Sol asks to run the recipe conversion tests. Read the request here and approve it in Codex.*

### Read the latest reply and see who helped

Tap a desk to see its full title and read its last message when one is available. On narrow screens, the title and project name wrap when you enlarge the text. If you close a panel and immediately open the same desk or another one, the panel shows details for the desk you just opened. **Working on** shows the latest readable request when it differs from the heading. The title and request each fit up to 60 characters. Look under **Helpers** in the same panel to see who worked with it. Codex panels can also show up to eight recent command and file actions. Commands use fixed labels. File actions show one cleaned file name and use a generic label if the path is unsafe or missing. Pals also cleans and shows up to 600 characters of the latest usable assistant update or completed reply.

**Pull requests it opened** lists up to five recent distinct links reported in the session log, newest first. Claude Code uses the first pull request link in the matching result of an explicit creation tool, a literal `gh pr create`, or a `gh api` call to `repos/OWNER/REPO/pulls` with POST or valid fields. It skips examples, help and commands behind shell guards.

Codex can record `gh pr create` as direct arguments or as one literal shell command, such as `/bin/zsh -lc './gh pr create --fill'`. Both forms accept the fill, draft and no-maintainer-edit switches and the title, body, body-file, base and head options. The same completed command must report integer exit code `0` and one bare HTTPS GitHub pull request URL, optionally followed by one line ending.

Pals accepts `sh`, `bash`, `dash` and `zsh` with `-c` or `-lc` and one script argument. ASCII spaces and tabs separate words. Words can contain ASCII letters, digits and `_./:+-`. Single or double quotes around an entire option value also allow spaces in that value. Pals skips scripts with expansion, escapes, pipes, redirects or multiple commands.

![Sonnet’s panel shows the full recipe import title, the request to check quantities, its Haiku helper Pip and the reply The importer read all 12 recipe cards.](docs/claude-details.png)

*Sonnet is checking quantities on the twelve imported cards. Pip helped with the import.*

![Astra’s panel shows the full recipe import title, the request to compare cup and gram conversions, 25% context, Open in Codex, pull request recipe-box #42, its Luna helper Pip, the importer’s reply and the recent steps Running checks and Editing units.py.](docs/details.png)

*Astra is comparing cup and gram conversions before publishing. Open in Codex returns to the thread, and recipe-box #42 opens the pull request.*

**Open in Codex** asks the browser to open the existing thread in ChatGPT desktop on the device showing the studio. The browser may ask for permission. If the browser blocks the link or the device has no app registered to open it, nothing may happen. Another device or a different local profile may lack the thread. If the link cannot open it, open Codex on the original computer and find the thread by the title shown in the panel. Pals requires no web sign-in for this link and creates no share link or cloud fallback. [ChatGPT desktop deep links](https://learn.chatgpt.com/docs/app/commands#deep-links)

Native Codex helpers follow their recorded parent, including through another helper, while their logs are at most 120 seconds old. An active helper keeps an idle parent at its desk. A launcher can [report a helper from the other tool](#show-a-helper-from-the-other-tool).

Pals checks active Codex logs on every refresh. A resumed older session can take until the next full check to appear. Pals starts a full check on the first Codex poll that begins at least 30 seconds after the previous full check started. If Codex polls start no more than 10 seconds apart, discovery starts within 40 seconds. Pals waits 10 seconds after each refresh before starting another, so slow refreshes and interruptions can extend that wait. Processing the logs and updating the browser take additional time.

![In the recipe-box room, Sonnet Bea is under the Codex desk and Luna Tess is under the Claude Code desk](docs/mixed.png)

*Bea helps the Codex session convert cups to grams. Tess helps the Claude Code session import recipes. [Report a helper from a launcher](#show-a-helper-from-the-other-tool).*

### Scan several projects

Pick the project you want to check, then open a desk for details that may be hidden in a crowded room. If you switch among folders, Claude Code uses the project its recent tool calls touched and Codex uses the working folder in its newest log. Clones of the same Git repository share a room. If two projects have the same folder name, the second also shows its parent folder.

Claude Code and Codex use **Home folder** when the working folder is your home directory, even through a symbolic link. Pals skips any Git repository at your home directory. Nested repositories and ordinary folders under home can still have rooms of their own.

A session keeps the name you gave it, falling back to the tool’s session title or its first request. For example, Pals shortens `a Supercalifragilisticexpialidocious breaks` to `a Supercalifragilistice…` and `================ERROR: fix the login page` to `ERROR: fix the login…`. A web address in those names usually shows just the site. `Open example.com./guide now` becomes `Open example.com now`. In a desk name, `see [::1]/a/b/c` becomes `see [::1]/c`. [Which addresses can keep the path](SECURITY.md#what-is-exposed) In a custom title, `See **one.example/demo** now` becomes `See **one.example** now`. A first request gives `See one.example now`.

Codex desks use saved titles even when their entries are near the start of a large session index. If the index is slow or unavailable, the studio temporarily uses the first readable request when available. A later refresh can show the saved title.

If the session has no saved title and your first request is `Hi there. Can you fix the login?`, Pals names the desk `Fix the login`. The panel heading stays `Hi there.`

Pals can keep a full-width colon in a long request or title with no spaces, as in `修复：检查所有按钮和链接是否正…`, when the cleaned text is at most 8,000 characters.

If Claude Code’s projects folder is slow to open at login, you can still open Codex desks and read their replies. A desk can appear in No project until the studio can read its project name.

If Claude Code’s projects folder becomes slow or inaccessible after both tools have loaded, the studio shows a warning and keeps updating Codex desks. Claude Code desks stay visible, and their panels keep the last sampled title, request, reply and steps. Cross-tool helpers can still detach if a report expires, another launch conflicts or a session becomes ineligible. When discovery works again, Claude Code desks refresh and panels resume reading live replies. Claude Code chimes and TV close-ups resume after the first fresh desk update. Codex alerts continue throughout.

![Six project rooms with twelve agent desks and a compact Today button beside the front-desk calls](docs/crowd.png)

*The demo shows six projects with twelve agents on an iPad-sized screen.*

### Follow a project coordinator

A Claude project coordinator stands in the room with the most of its threads on your computer. Threads already in other rooms keep their desks. Tap the violet coordinator's project tag to see its local threads, including threads in other rooms. Work done in the cloud is visible in the Claude project chat.

When several coordinators share a room, they pace in separate spots beside the desks or below them. The room can grow taller to keep the desks wide enough. Scroll down if the rooms don’t fit on one screen.

![The Library project coordinator stands beside Scan book covers at the front desk while its open panel lists two local threads](docs/team.png)

*Open the coordinator's tag to see which local threads it is following.*

### Review the day and find an idle agent

Tap **Today** to see how long your agents worked today and on which projects. On larger screens, when calls crowd the front desk, look for the small **Today** button above sound. The Today button’s screen reader summary includes the available token totals, even when the button is compact. The panel labels each provider and keeps one timeline for both. Claude Code shows its token counts and gets its plan limits from the optional [status line](#claude-code-plan-figures). Codex can show five-hour and weekly percentages from recent local logs without extra setup. Today shows when each limit resets and clears the reading at that time. A fork can copy an older reading, so check Codex for your current limits.

Each limit that Claude Code or Codex reports also shows as a small dial in the front-desk corner, beneath **Today** and sound. A dial names the provider and window (`5h` or `7d`), gives the percent used and the day and time of the reset, and turns amber from 80%. A Claude dial dims once its reading is 60 minutes old. It disappears when its window resets and returns with the next reading. The dials step aside while calls crowd the desktop front desk. When the corner is short, as with mixed Claude Code and Codex readings at small pixel sizes, the board's token counts give way to the dials. The Today button’s screen reader summary and the Today panel still carry every count and limit.

Reported Codex tokens cover responses recorded for the studio host’s local day. Pals adds input and output tokens and subtracts the cached input recorded for each response. A report can record zero cached input, and some replies have no report. Pals skips copied or conflicting records when it can identify them. Counts can fall as logs leave the read window or disappear if reads hit a limit. The token total and rate-limit readings are available independently.

![The Today panel shows Claude Code token and plan figures, reported Codex tokens and limits, and one shared project timeline](docs/today.png)

*Use the timeline to see where time went earlier in the day.*

During a Claude Code discovery outage, Today stops counting Claude Code work at the last successful observation. It resumes counting when a fresh sample sees the desk working again. Readable Codex desks continue to count.

Today reads the latest 1,000,000 bytes of saved work, with one extra byte to find a complete line. Successful writes keep the local work file at or below 2,000,000 bytes. Pals saves the last registered room name for each folder path separately, so a room can keep its name after older work rolls off.

An agent that has been idle for 30 minutes goes home when its helpers have finished. It returns when it starts working again. An agent stays at its desk while a helper or background command runs. Tap **Gone home** to see who left and how long each agent has been idle.

![Gone home lists two sessions and how long each has been idle](docs/home.png)

*Open Gone home to find a session that left its desk.*

### Use a phone, tablet or spare screen

Use the same link on a phone or a tablet. Calls come first on a phone, with the rooms below. The dials sit in a gap below the front desk, reached by scrolling. If the full whiteboard extends below the first screen, **Today** moves to the top right. Connection warnings get a row above the front desk. Scroll to the rooms, or tap a call to open the full text. When you close an agent panel with Escape, focus returns to the control that opened it. If the call has left the queue and the same agent’s desk is still visible, focus moves to that desk. On larger screens the studio narrows desks and lowers walls to keep the rooms in view when they fit. For a shortcut, choose **Add to Home Screen** in the iPhone or iPad Share menu or in the Android browser menu. In the iPhone or iPad Home Screen app, a thin band leaves space below the system overlay when the studio fits with it, and sits above the front desk whenever the page scrolls. Warnings get their own row above the studio until it recovers.

![Three phone views show a front-desk call, project rooms and a question opened in its own panel](docs/phones.png)

*Tap a call at the top to open the full question on your phone.*

On a spare screen, the lamps come on at 19:00 and the rooms dim further at 21:00. Add `?tv` to the link for a TV across the room. When an agent asks a question or finishes, the view moves closer for eight seconds. With Reduce Motion on, pals change places without walking and TV close-ups switch instantly.

![The same desk layout in daylight, in evening light from 19:00 and at night from 21:00](docs/light.png)

*The rooms follow the clock on the screen showing the studio.*

## Read the studio

| What you see | What it means |
| --- | --- |
| Room sign | The project name. |
| Wall color, posters, curtains and shelf | A room's look comes from the project name. |
| Clock and window | The clock uses the time on your viewing screen. The window follows its day and evening light. |
| Lamps and string lights | The room lights change with the time of day. |
| Desk nameplate | The session name, model, effort, status and time on the task. On narrow desks, status stays visible while time on the task gives way before the step count, and either can disappear when the text does not fit. Tap to see the full details. |
| Numbered squares | Progress through the session's task list when reported by Claude Code. |
| Hat or robot topper | The model family. See [the cast](#whos-who). |
| Bars beside the model | Effort for this agent or helper, when recorded. |
| Speech bubble | What an agent is working on or waiting for at its desk. If the bubble would cross the top of the room or overlap the sign or its shadow, it shrinks to one line. If it still won't fit, Studio hides it from view and keeps the full text for screen readers. |
| Small pals or a helper count | The helpers at that desk. A count can stand in for helpers that do not fit. Open the panel for names and models. |
| Green flag | The agent finished its turn with a result. |
| Typing hands and bright laptop | The seated agent is working. |
| Smoke or a red laptop flash | The last test or build Pals recognized for this Claude Code or Codex agent failed. Lint failures count too. Pals uses the logged command to recognize checks and the reported result to set or clear the warning. Commands Pals doesn't recognize as checks leave the warning as it was. |
| Mug | The space left in the agent’s context window, when the session reports usage. It drains as the window fills and turns red near the limit. Open the desk panel to see the percentage used. The limit dials track plan usage across sessions. |
| Trophy or two cups | The agent reported one pull request or more than one. Cups appear when the desk has room and that spot is free of a helper. Open the panel for the links. |
| Sleeping Zs | The seated agent is idle. |
| Gone home sign | The number of idle agents away from their desks. Tap it for the list. |
| Front desk and bell | Agents go here when the studio can see they need you. The bell moves while an agent waits. |
| Call card | The waiting agent's question or approval text. Tap it to read the full text. |
| Today whiteboard | Time worked by project, with token rows where available. Tap it for the timeline. When space is tight, tap the small **Today** button. |
| Limit dials | One dial for each live 5-hour or weekly window: provider, window, percent used and reset time, amber from 80%, gone at the reset. A Claude dial dims once its reading is 60 minutes old. They step aside while calls crowd the desktop front desk. |
| Sound button | Turn question and completion chimes on or off on this screen. |
| Violet coordinator with a light slate headset and project tag | A Claude project coordinator. Tap the tag for its threads. |
| Coordinator clipboard | The coordinator is standing by or checking a thread that changed status. |
| Coordinator ticket | The coordinator is visiting a newly noticed thread. |
| Coordinator question mark | A coordinator can stand beside a thread waiting for you. The question stays above them when it fits. In a tight room, screen readers still announce which thread needs you. |

## Who's who

For Claude Code, the hat tells you the model. Fable wears a wizard hat, Opus a crown, Sonnet a beret and Haiku a sprout. An unknown Claude model appears grey without a hat. The violet coordinator wears a headset.

Codex sessions are robots. Astra carries a star, Sol a sun, Terra a mountain and Luna a crescent moon. Other Codex models use a plain robot with a square antenna tip.

![Top row shows Claude Code looks. Fable wears a wizard hat, Opus a crown, Sonnet a beret and Haiku a sprout. Unknown is grey with no hat. The violet coordinator wears a headset and has no desk. Bottom row shows Codex robots. Astra has a star, Sol a sun, Terra a mountain and Luna a crescent moon. The plain robot has a square antenna tip.](docs/cast.png)

*Use the hats and toppers to identify models at a glance.*

## Show a helper from the other tool

When a session starts a helper in the other tool, its launcher can tell Pals which desk the child belongs to. Have a trusted local launcher run `attach` on the computer running the studio. The first ID is the launching session, and the second is the direct child it started. Use two distinct lowercase UUIDs with the tool prefixes below.

For Claude Code launching Codex, take `claude_session_id` from the caller's trusted hook input or the UUID used to launch that caller. Run the child with `codex exec --json` and take `thread_id` from its `thread.started` event on the child's own JSON output stream.

```sh
pixel-agent-pals attach "claude:$claude_session_id" "codex:$thread_id"
```

For Codex launching Claude Code, take `codex_session_id` from the caller's trusted hook input or the exact thread your launcher started. Generate a fresh lowercase UUID for `child_uuid`, then pass it to the new Claude Code session with `claude --session-id "$child_uuid"`. After the child starts, report the same UUID.

```sh
pixel-agent-pals attach "codex:$codex_session_id" "claude:$child_uuid"
```

A successful command exits silently, even when the logs have yet to appear. Repeat it every 60 seconds while the child runs. Stop renewing when it exits. Use the same pair on resume and report a new pair for a new session ID. If you customize `PIXEL_AGENT_PALS_HOME`, export the same value in the launcher’s environment. Pals saves the two IDs and report time in the owner-only `helpers.txt` in its data folder.

When Pals sees both sessions and the child is working without helpers of its own, the child leaves its own desk and moves beside the parent, even if both mascots look alike. The parent’s panel lists the child as a helper. It keeps its name, mascot, model, effort and status. An open child panel tells you who the child is helping. Ordinary seating resumes after either session becomes ineligible, the report conflicts with another launch or the last report is more than 120 seconds old. Native Codex helper freshness comes from the time of the last log write. A session in the same folder without a launch report keeps its own desk.

## Commands

| Command | What it does |
| --- | --- |
| `pixel-agent-pals` | Shows the saved link and QR code. Starts the studio if it is stopped. |
| `pixel-agent-pals demo` | Opens the made-up studio. |
| `pixel-agent-pals start --local` | Opens the studio only to this computer. |
| `pixel-agent-pals start --wifi` | Opens the studio to your trusted local network again, its default mode. |
| `pixel-agent-pals start --port NUMBER` | Tries another port instead of 7257. Choose a number from 1024 to 65535. |
| `pixel-agent-pals statusline` | Displays Claude Code plan limits when used as a status line. |
| `pixel-agent-pals attach PARENT CHILD` | Reports a direct launch between Claude Code and Codex. |
| `pixel-agent-pals stop` | Stops the studio and takes it out of login. |
| `pixel-agent-pals uninstall` | Removes the installed app and its saved files. Lists entries left in the data folder if it can read them. If app removal fails before deleting any app files, you can rerun the command. If you started `pixel-agent-pals serve` in a terminal, press Ctrl+C there. If you added Pals to Claude Code’s `statusLine`, remove the Pals command or restore your previous command. |

Run the install command again to update. It keeps your key, network mode and port choice unless you pass new options or the port becomes unavailable. When the studio is running, `pixel-agent-pals` shows its link without checking for tools again. Run `pixel-agent-pals start` to apply a new session folder and check which tools it finds.

If another app takes the port while the demo starts, rerun the same command with a different `--port` number.

## Optional setup

### Claude Code plan figures

Add the Pals status line to `~/.claude/settings.json` to see how much of your Claude plan's 5-hour and weekly limits you have used. Codex limit reports come from recent local logs and need no status-line setup. Today and the front-desk dials keep the last valid reading for each Claude Code limit until that limit resets. The figures update only while Claude Code runs the status line in a terminal; the Claude desktop app does not run it. Today and the Today button's screen reader summary say when the status line read each figure, and a reading 60 minutes old or more dims its dial.

```json
"statusLine": { "type": "command", "command": "pixel-agent-pals statusline" }
```

If you already use a status line, put its command after Pals, for example `pixel-agent-pals statusline ~/.claude/statusline.sh`. If your command fails, Pals forwards its error output to local stderr unless the exit code is 126 or 127. The figures are available for Pro, Max and Ultra plans after the first reply. Turn on Claude Code Remote Control to get **Open in Claude** links when the session provides them.

### Custom session folders

Claude Code uses `~/.claude` or `CLAUDE_CONFIG_DIR`. Codex uses `~/.codex` or `CODEX_HOME`. Set the variable before installing or running `pixel-agent-pals start` so the login service can read the same folder. For `CODEX_HOME`, the service expands `~` and saves the absolute path. Relative paths start in the directory where you run the command. A path for an unknown user makes Pals skip Codex, even when `~/.codex` exists.

### Custom install paths

`PIXEL_AGENT_PALS_HOME` changes the Pals data folder, `PIXEL_AGENT_PALS_BIN` changes where the installer puts the command, and `PIXEL_AGENT_PALS_SOURCE` selects the installer’s source archive. For example, on a machine where `/home/reader` is your home directory, export the data folder before running the installer.

```sh
export PIXEL_AGENT_PALS_HOME=/home/reader/pals-data
curl -fsSL https://raw.githubusercontent.com/andretmarques/pixel-agent-pals/main/install.sh | sh -s -- --local --port 7258
```

Export the same `PIXEL_AGENT_PALS_HOME` in every fresh shell that reopens, updates, uninstalls or reports an attachment. The launcher points to the installed Python file. Pals looks up the data folder from the environment. If you set `PIXEL_AGENT_PALS_BIN`, keep its value on update and uninstall too.

## Privacy

Pals reads the tools' files on your computer and serves a local read-only page. Use Claude Code or Codex to reply to questions, approve commands or change files. The front desk and Today can show Claude Code token totals and plan figures, and the limit percentages and reset times reported by Codex logs. Pals uses Codex logs updated in the last 24 hours. For reported Codex tokens, the keyed page receives only aggregate counts and safe project labels. Codex details can show up to eight recent actions. Commands use fixed labels. A file action can reveal its cleaned file name. The action list appears only in the matching keyed detail. Raw response counts and response IDs stay on your computer.

The link contains a random key. Anyone who can reach your studio and has the link can see project names, agent activity, and the cleaned title, latest request and last message shown in a panel. Reported pull request links reveal the GitHub owner, repository and number, even for private repositories. Pals reads these links locally. Opening one contacts GitHub. The studio rejects requests with the wrong key. It uses plain HTTP, so someone on an untrusted network could read the traffic and the key. Use `pixel-agent-pals start --local` on those networks. Each running studio can still accept its old key. To reset the key, first press Ctrl+C in every terminal running `pixel-agent-pals serve`. Run `pixel-agent-pals uninstall`. If `app.new` remains in the data folder, inspect it and move anything you need out of it. The installer deletes `app.new` and everything inside it. Move any reported directory that uses a filename Pals needs, such as `key` or `settings.json`, out of the data folder. Then install again to get a new key. [Exactly what the studio reads and shares](SECURITY.md)

## Troubleshooting

- **An empty studio.** On the computer running Pals, start a Claude Code agent or a Codex session and send it a task. Check the install output to see what the CLI found. Pals refreshes every 10 seconds. For Claude Code, each transcript's `follow()` pass uses a 64 MiB target, checked after each complete piece. The usual piece is 4 MiB and can overshoot the target, so a read can reach about 68 MiB before the next check. An oversized line can continue in chunks up to 32 MiB and cross the checkpoint. A cold panel cache miss makes a separate read through `digest()` and `follow()`.
- **Claude Code is missing.** If the studio says it cannot find Claude Code, check that `claude` is available on the computer running Pals, then run `pixel-agent-pals start`. If Codex is available, the studio can show those sessions on their own.
- **A busy port at login.** The studio waits for you to start it again. On macOS, check `log.txt` in the Pals data directory (`~/.local/share/pixel-agent-pals/` by default). On Linux, run `journalctl --user -u pixel-agent-pals.service`. Run `pixel-agent-pals start` to find an available port. Use the new link it prints if the port changes.
- **A phone cannot reach the studio.** Check that both devices are on the same network and that it allows devices to talk to each other. On a Mac, try the numbered link if the `.local` name fails. The installer or reopen command prints both when the network address is available. A Wi-Fi link looks like `http://my-mac.local:7257/example-key/`. The Mac firewall may need to allow Python to accept incoming connections.
- **macOS reports blocked access.** Check `~/.local/share/pixel-agent-pals/log.txt` for the Python executable that was denied. Keeping `~/.claude` on the internal disk can avoid this. If you grant that interpreter Full Disk Access in System Settings, Privacy & Security, the permission applies to every script it runs. Then run `pixel-agent-pals start`.
- **Linux rejects a login setting.** The command names the variable when its value has an ASCII control character or invalid UTF-8. Fix that value and run `pixel-agent-pals start` again.

A Claude Code permission prompt can stay busy if the tool reports it as busy. A Claude Code background command stops counting after 12 hours. A Codex session closed mid-turn can show as working for up to 30 minutes because its log has no close record. A finished Codex session stays on the Gone home list for a day. Tap once on each screen to enable sound. On an iPhone or iPad, tap again after the device locks.

Both readers follow the tools' local records. Updates to either tool can affect what Pals can show. The Claude Code reader was built against version 2.1.

## Work on it

Clone the repo and run `python3 pals.py demo --local` to open the sample studio. Run `python3 tests/test_agents.py` before opening a pull request. [Project files and checks](CLAUDE.md)

The generator captures invented sessions with the studio renderer. It needs [uv](https://docs.astral.sh/uv/), ffmpeg and a free port 7257. Install Chromium once, then run the generator when the studio’s appearance changes.

```sh
uv run --no-project --with playwright playwright install chromium
uv run --no-project --with playwright python _tools/pictures.py
```

The gallery uses full Chromium. Compare captures on the same operating system when checking exact hashes, since fonts can render differently across systems.

A full run refreshes `docs/pictures.json`. To remake the still gallery, including all four recipe PNGs, run `uv run --no-project --with playwright python _tools/pictures.py stills`. The partial run skips animation encoding and leaves `docs/pictures.json` as it is. Use the full run to prepare images for a pull request.

If Chromium cannot start its helper processes, append `--single-process` to the generator command. You can also append it after `stills` or `hero`. Use this option only for the trusted local demo. Each page starts a new browser, so capture takes longer.

The tests check the picture inputs and hashes, the commands, the documented limits and the fields the page receives. The failure tells you which picture or README section needs updating.

## License

[MIT](LICENSE). Pixel Agent Pals is an independent project. Claude and Claude Code are trademarks of Anthropic.
