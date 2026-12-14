<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/hero.png">
  <img src="docs/hero.gif" alt="Four Claude Code mascots and four Codex robots wave in front of a tablet and phone showing project rooms. An agent walks to the front desk to ask a question, then returns to work.">
</picture>

# pixel-agent-pals

See every Claude Code agent and Codex session on your computer at a glance, on any screen on your local network: a tablet, a phone, a spare laptop or a second monitor. Each project is a room, each agent has a desk, and an agent that needs an answer gets up and walks to the front desk. It works with Claude Code, Codex or both.

## Install

Paste this in a terminal on the computer where Claude Code or Codex runs:

```sh
curl -fsSL https://raw.githubusercontent.com/andretmarques/pixel-agent-pals/main/install.sh | sh
```

A page opens with a QR code. Scan it with a tablet or phone on the same network and open the link. On another computer, open the link the terminal prints. The terminal also says whether it found Claude Code, Codex or both. Any device with an up-to-date browser works, and you can use several at once.

To keep the studio one tap away, add it to your Home Screen: Share, then Add to Home Screen on an iPad or iPhone, or the browser menu on Android. In the home-screen app on an iPad or iPhone, the studio keeps a thin band of wood above the first row whenever the rooms still fit one screen with it, so the room titles clear the system's top gradient. The studio starts by itself whenever you log in to your computer. If another program is using its port at login, the studio stays stopped and says so in one line. Run `pixel-agent-pals start` to start it.

<img src="docs/scan.png" alt="The page that opens after installing, with a QR code and two steps" width="640">

It works on macOS and Linux with Python 3.9 or newer, which you most likely have already. It needs no sudo and no other packages, and it doesn't change your Claude Code or Codex settings. You can [read the installer](install.sh) first.

## What it's for

### Answer the agent that's waiting for you

An agent with a question stops working until you notice. Here it walks to the front desk, plays a short chime once, and holds up the question so you can read it from your chair. When a Codex session needs you to approve a command, it walks to the front desk and holds up the reason Codex gave for asking. A long question shows its first three lines and ends in an ellipsis; tap it to read the rest.

![A mascot at the front desk with the question: Should the crater photo stay on phones, or make room for the sign-up button?](docs/question.png)

### Keep track of several projects at once

Every desk shows the agent's name, model, effort, status, time on the task and how far through its task list it is. On a narrow desk, the time and the word beside the effort bars give way when there's no room, and with large text the step count can too. Tap the agent to see all of it. The speech bubble says what it's doing right now. On a crowded screen it takes one line and disappears when there's no room above the mascot. Tap an agent for its last message and helpers. Tap a Claude Code agent for recent steps. Six projects with twelve agents fit on one screen the size of an iPad, whichever way you hold it. When the rooms run short of space, the desks get narrower and the walls lower, so the rooms never scroll and the front desk stays at the bottom. An agent sits in the room of the project its last tool calls touched, which may not be the folder it started in. A Codex session sits with the Claude Code agents in the room for the working folder in its newest log. An agent keeps the name you gave it. Without one it gets the title Claude Code wrote for the session, or its first request until a title arrives. A Codex session shows the name Codex gave its thread, or its first request. Links in those show only the site's name. For example, the desk shows `Open example.com now` for the request `Open example.com./guide now`. When two projects share a folder name, the second one to appear shows the folder above it too. Clones of the same repository, such as a temporary one, share a room. Each room picks its wall color, curtains, posters and shelf from the project's name, so you can tell rooms apart at a glance.

If Claude Code’s projects folder is slow to open at login, you can still open Codex desks and read their replies. A desk can appear in No project until the studio can read its project name.

The desks tell you how it's going without reading a word:

- An agent that finished its turn with a result raises a green flag, says Done and plays a lower chime than a question, so you know there's something to review.
- The mug on the desk empties as the agent's context window fills, and turns red when little room is left. Tap the agent for the exact share.
- A trophy stands on the desk of an agent that opened a pull request, and a second cup joins it for more. Tap the agent to open them.
- Smoke rises from the laptop when the last test or build command it ran failed, and stops once one passes.

A Claude project's coordinator runs in the cloud and starts threads, some of which run on your computer. Those threads sit together in the room where most of them work, and their coordinator stands at the right end of their first row of desks, in a spot a third of a desk wide, with its Claude project's name on a tag at its feet. Each Claude project gets one coordinator, even when its coordinator was replaced by a new session or a cloud thread started the work here. Only threads that run on your computer show up. Most project threads run in the cloud, so a room usually shows fewer pals than the project has threads. The coordinator has no desk and never sits. It paces in its spot, walks over with a ticket when a new thread starts, looks in with its clipboard when a thread's status changes, and stands next to a thread that's waiting for you, holding up a question mark, until you answer. In a room too narrow for both, it stays in its spot. While any of its threads work it shows as Waiting, and once they're all idle it stands still. The coordinator stays while one of its threads is in a room, and leaves at the next refresh after the last one goes home or ends. When a Claude project is deleted and a new one gets its name, the old coordinator and its threads leave at once. A thread that works in no project, such as one started at the top of a disk, sits in the room of the coordinator's last thread that did. Work the coordinator does in the cloud, including its own questions in the project chat, leaves nothing on your computer, so the studio can't show it. Tap its name tag to see what it waits on, list its threads, see who it's standing with, and open it in Claude. Its spot takes a third of a desk's width, so the room's desks stay with its threads.

![Six rooms with twelve agents, two of them waiting at the front desk](docs/crowd.png)

![The panel of a project coordinator standing with its thread that waits at the front desk, holding up a question mark, and listing the two threads it started](docs/team.png)

### Watch your plan and your tokens

The whiteboard shows how many tokens your Claude Code agents used today and, once you turn it on, how much of your Claude plan's 5-hour and weekly limits is used. Tap it for when each limit resets, the tokens of each project, and a timeline of when each agent worked today. The token count leaves out what Claude Code reread from its cache, which counts the same text again and again.

![The Today panel open beside the studio, with the plan's limits, the tokens of each project and a timeline for each agent](docs/today.png)

Claude Code only tells its status line how much of your plan is used, so the studio reads it there. To turn it on, add this to `~/.claude/settings.json` yourself:

```json
"statusLine": { "type": "command", "command": "pixel-agent-pals statusline" }
```

It prints the limits at the bottom of Claude Code. If you already have a status line, put your command after it, like `pixel-agent-pals statusline ~/.claude/statusline.sh`, and yours keeps printing. The plan's limits only exist for Pro, Max and Ultra plans, and show after a session's first reply.

### See what an agent has been up to

Tap an agent for its question, helpers and last message when available. For Codex, the last message is the latest assistant update or completed reply with text the panel can display. The studio cleans it and shows up to 600 characters. Recent steps, context usage and pull request links come from Claude Code. With Remote Control on, the Open in Claude button takes you to that session so you can reply.

![A Codex session's panel with its Luna helper Pip and its last message](docs/details.png)

### Let finished agents go home

An agent that has been idle for 30 minutes, with no helper at work, waves, walks out and frees its desk. It walks back in when it starts working again. The sign at the front desk counts who is home, and tapping it lists them and how long each has been idle. An agent that needs you never leaves. Neither does one that is waiting: its turn is over, but a background command or a helper it started is still running. It stays awake at its desk with a bubble saying what it waits on. A background command stops counting after 12 hours, in case Claude Code never noted that it finished. The board reads 64 MB of a log per refresh and refreshes every 10 seconds, so while it reads a longer log from its start, its agent can show as idle or gone home.

![The list of agents that went home, open beside the studio, with the sign 2 gone home at the front desk](docs/home.png)

### Check in from the sofa

The same link works on a phone. Agents that need you come first.

![Three phones showing the front desk, the rooms and the details panel](docs/phones.png)

### Leave it on all day

Put a tablet on a stand, or use a spare monitor, and set it to never sleep. The lamps come on at 19:00 and the rooms dim further at 21:00, so it isn't a bright screen in a dark room. The whiteboard shows how long your agents worked today and on which projects. Tap it for the full list.

On a TV across the room, add `?tv` to the end of the link. When an agent asks a question or finishes, the studio leans in to it for eight seconds, then steps back.

![The same studio by day, in the evening and at night](docs/light.png)

## Who's who

For Claude Code, the hat tells you the model. Fable wears a wizard hat, Opus a crown, Sonnet a beret and Haiku a sprout. The bars next to the model show the effort level. Subagents show up as small helpers in front of the desk they work for. A project coordinator is violet and wears a headset because your computer can't see which model a coordinator uses. It has no desk. It stands at the end of its threads' first row with its project's name on a tag at its feet.

Codex sessions are robots. Helpers with a recorded parent appear at that agent’s desk while their logs are at most 120 seconds old. A helper can belong to the desk through another helper. A standalone session keeps its own desk even when it works in the same folder. An active helper keeps an idle agent at its desk. Astra carries a star, Sol a sun, Terra a mountain and Luna a crescent moon. Other Codex models use a plain robot. An unknown model is grey and has no hat.

![Top row shows Claude Code looks. Fable wears a wizard hat, Opus a crown, Sonnet a beret and Haiku a sprout. Unknown is grey with no hat. The violet coordinator wears a headset and has no desk. Bottom row shows Codex robots. Astra has a star, Sol a sun, Terra a mountain and Luna a crescent moon. The plain robot has a square antenna tip.](docs/cast.png)

### Show a helper from the other tool

A launcher can opt in by reporting a direct launch to the same Pals data folder the studio uses. The first ID is the launcher's root session and the second is the new session it started. Use two different lowercase UUIDs with the tool prefixes shown below. The variables come from your launcher.

For Claude Code launching Codex, take `claude_session_id` from the caller's trusted hook input or the UUID used to launch that caller. Run the child with `codex exec --json` and take `thread_id` from its `thread.started` event on the child's own JSON output stream.

```sh
pixel-agent-pals attach "claude:$claude_session_id" "codex:$thread_id"
```

For Codex launching Claude Code, take `codex_session_id` from the caller's trusted hook input or the exact thread your launcher started. Generate a fresh lowercase UUID for `child_uuid`, then pass it to the new Claude Code session with `claude --session-id "$child_uuid"`. After the child starts, report the same UUID.

```sh
pixel-agent-pals attach "codex:$codex_session_id" "claude:$child_uuid"
```

A successful command exits silently, even if the logs have yet to appear. Repeat the command every 60 seconds while the child runs and stop renewing when it exits. Use the same pair on resume and report a new pair for a new session ID. Pals saves the two qualified IDs and the local report time in `helpers.txt` under its data folder. If you set `PIXEL_AGENT_PALS_HOME`, use the same value for the launcher and the studio.

Both sessions must be visible to the studio's readers, and the child must be working with no helpers of its own. The child moves from its own desk to the parent desk and panel. Its name, mascot, model, effort and status go with it. If the child's panel is open during the move, it shows who the child is helping. Ordinary seating resumes when either session becomes ineligible, the report conflicts with another launch, or the report is more than 120 seconds old. That age runs from the last local report. Native Codex helper freshness runs from the last write to its log.

![The recipe-box room with Luna helper Tess at a Claude Code desk and Sonnet helper Bea at a Codex desk](docs/mixed.png)

## Commands

| Command | What it does |
|---|---|
| `pixel-agent-pals` | Shows the link and QR code again, and starts the studio if it's stopped |
| `pixel-agent-pals demo` | Opens a made-up studio, with no agents needed |
| `pixel-agent-pals start --local` | Lets only this computer open the studio |
| `pixel-agent-pals start --wifi` | Opens it to your local network again (the default) |
| `pixel-agent-pals start --port NUMBER` | Uses another port instead of 7257 |
| `pixel-agent-pals statusline` | Saves your plan's limits for the studio when Claude Code runs it as its status line |
| `pixel-agent-pals attach PARENT CHILD` | Reports a direct launch between Claude Code and Codex to the local studio |
| `pixel-agent-pals stop` | Stops it and takes it out of login |
| `pixel-agent-pals uninstall` | Removes the app and everything it saved |

If another app takes the port while the demo starts, rerun the same command with a different `--port` number.

To update, run the install command again. Your link and settings stay the same.

When the studio is running, `pixel-agent-pals` shows its link without checking for tools again. Run `pixel-agent-pals start` to apply a new Codex folder and see which tools it finds.

Set `CODEX_HOME` before installing or running `pixel-agent-pals start` to use a custom Codex folder. The login service saves the absolute path, expanding `~` and interpreting relative paths from the directory where you run the command. If the path names an unknown user, the studio skips Codex even when `~/.codex` exists.

On Linux, if a login environment value contains an ASCII control character or invalid UTF-8, the command names the variable and exits. The running studio and its saved settings stay as they are.

## Privacy

The studio reads Claude Code's and Codex's own files on your computer and sends nothing to the internet. It is read-only: it can't reply to an agent, approve anything or edit a file. It never changes your Claude Code or Codex settings. You add the status line yourself.

Your link contains a random key. Anyone on your network who has the link can read your project names and what your agents write, so treat it like a password. The connection isn't encrypted. On a network you don't trust, use `--local`. [SECURITY.md](SECURITY.md) has the details.

## Good to know

- Claude Code and Codex don't document the files the studio reads. An update to either can break a label until the studio catches up. The studio was built against Claude Code 2.1.
- Codex sessions show up with or without Claude Code. Token counts, plan limits, coordinators and the Open in Claude button come from Claude Code.
- Codex writes no record when it closes. A session closed mid-turn can show as working for up to 30 minutes. A finished session stays on the gone-home list for a day.
- Some permission prompts don't show as "Needs you", because Claude Code still reports the agent as busy.
- Browsers only allow sound after you tap the page once. An iPad or iPhone needs another tap after it locks.
- macOS gets daily use. Linux only has the automatic tests so far, so please [report what breaks](https://github.com/andretmarques/pixel-agent-pals/issues).

### If a device can't open the link

1. Check that both devices are on the same network, and that it isn't a guest network, which often keeps devices apart.
2. Some devices can't find names that end in `.local`. On a Mac, run `pixel-agent-pals` and try the second link it prints, the one with numbers.
3. If your Mac's firewall is on, allow incoming connections for Python in System Settings, Network, Firewall.

### If the studio can't find Claude Code

If `~/.claude` exists but the studio can't find the `claude` command, it says "Can't find Claude Code on this computer." The rooms from the last successful refresh stay on screen until the next successful refresh. When Codex is installed, the studio shows your Codex sessions without that error.

### If it says your computer is blocking access

This can happen on a Mac when `~/.claude` is on an external disk, because macOS decides per program who may read it. The last line of `~/.local/share/pixel-agent-pals/log.txt` names the Python that was blocked. Add that program under System Settings, Privacy & Security, Full Disk Access, then run `pixel-agent-pals start`. Full Disk Access applies to everything that Python runs, so if you'd rather not grant it, keep `~/.claude` on the internal disk.

## Work on it

There's nothing to build. Clone the repo and run `python3 pals.py demo --local`, then `python3 tests/test_agents.py` before you open a pull request. [CLAUDE.md](CLAUDE.md) says where everything lives.

The pictures in this README are made from the made-up studio in `demo.py`, never by hand. When you change how the page looks, remake them and commit the ones that changed. You need [uv](https://docs.astral.sh/uv/), ffmpeg and port 7257, so stop the studio first if it uses that port. The first line installs the browser that draws them, once:

```sh
uv run --no-project --with playwright playwright install chromium
uv run --no-project --with playwright python _tools/pictures.py
```

The tests also keep this README up to date. They fail when the pictures are older than the files that shape them, when a picture is edited by hand or unused, when the commands table or a number here (the idle time, the lamp hours, the size of the studio, the Python version) no longer matches the code, and when the page starts showing a new kind of information that the README doesn't mention. The message says what to run or write. If you add something people will notice, describe it here in the same pull request.

## License

[MIT](LICENSE). This is an unofficial project. It is not made, endorsed or supported by Anthropic. Claude and Claude Code are trademarks of Anthropic.
