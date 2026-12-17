"""A made-up studio on a 90-second loop, for trying the app without Claude Code and for the README pictures."""
import time

from agents import HOME_SECONDS, with_leads

clock = time.time
LOOP = 90
MODELS = {"fable": "Fable 5.2", "opus": "Opus 5.5", "sonnet": "Sonnet 5.5", "haiku": "Haiku 5.5",
          "codex-astra": "Codex Astra", "codex-sol": "Codex Sol", "codex-terra": "Codex Terra", "codex-luna": "Codex Luna", "codex": "Codex"}
HELPERS = [("Search the docs", "haiku", "low"), ("Review the change", "sonnet", "high")]
# project, name, model, effort, tasks done at the start, all tasks, minutes on it, and what happens from each second of the loop;
# a ninth value names the Claude project coordinator that started it. A state may end in " done" (finished its turn) or " trouble" (a test failed).
CAST = [
    ("moonbase-app", "Build the launch countdown", "opus", "high", 2, 6, 24,
     [(0, "Working", "Editing countdown.tsx"), (30, "Working", "Run the launch tests"), (60, "Working", "Check it on a small screen")]),
    ("moonbase-app", "Fix the landing page on phones", "sonnet", "medium", 1, 4, 9,
     [(0, "Working", "Compare the page at three widths"), (12, "Needs you", "Should the crater photo stay on phones, or make room for the sign-up button?"),
      (42, "Working", "Editing landing.css"), (75, "Working", "Take new screenshots")]),
    ("pocket-synth", "Design the new sound engine", "fable", "max", 4, 9, 71,
     [(0, "Working", "Plan how voices share memory"), (40, "Working", "Writing engine-plan.md")]),
    ("pocket-synth", "Rename the presets", "haiku", "low", 3, 3, 31,
     [(0, "Idle done", ""), (45, "Home", ""), (60, "Working", "Reading presets.json"), (80, "Idle done", "")]),
    ("moonbase-app", "Tidy the sound settings", "sonnet", "low", 3, 3, 52, [(0, "Home", "")]),
    ("recipe-box", "Import grandma's recipes", "sonnet", "high", 5, 8, 38,
     [(0, "Working", "Turn 214 scanned cards into text"), (40, "Waiting", "Waiting on 1 background command"), (70, "Working trouble", "Run the import tests")]),
    ("bike-route-finder", "Avoid steep hills", "codex-astra", "max", 3, 7, 52, [(0, "Working", "Compare three elevation maps")]),
    ("bike-route-finder", "Write the trail guide", "codex-sol", "medium", 1, 5, 6, [(0, "Working", "Writing trails.md")]),
    ("plant-diary", "Remind me to water", "codex-terra", "medium", 2, 4, 17, [(0, "Working trouble", "Run the reminder tests")]),
    ("plant-diary", "Sort the photo album", "codex-luna", "low", 4, 4, 3, [(0, "Idle", "")]),
    ("recipe-box", "Convert cups to grams", "codex", "medium", 2, 3, 5, [(0, "Working", "Editing units.py")]),
]
# Seconds worked so far today by project and agent; the totals are summed from these rows.
DAY = {"moonbase-app": [("Build the launch countdown", "opus", 8640), ("Fix the landing page on phones", "sonnet", 3240)],
       "pocket-synth": [("Design the new sound engine", "fable", 5760), ("Rename the presets", "haiku", 720)],
       "recipe-box": [("Import grandma's recipes", "sonnet", 3240)]}
CONTEXT = [0.42, 0.18, 0.86, 0.07, 0.3, 0.55]  # how full each agent's context window is
PULLS = {0: ["https://github.com/example/moonbase-app/pull/42"], 2: ["https://github.com/example/pocket-synth/pull/7", "https://github.com/example/pocket-synth/pull/5"]}
TOKENS = {"moonbase-app": 2_480_000, "pocket-synth": 1_960_000, "recipe-box": 640_000}


def _is_codex(family: str) -> bool:
    return family == "codex" or family.startswith("codex-")


def _agent(index, now):
    project, name, family, effort, done, total, minutes, story, *lead = CAST[index]
    into = now % LOOP
    began, state, activity = [step for step in story if step[0] <= into][-1]
    state, _, mark = state.rpartition(" ") if state.endswith((" done", " trouble")) else (state, "", "")
    working, home = state == "Working", state == "Home"
    helpers = [("Pip", "codex-luna", "low")] if index == 6 else []
    if index == 0 and into < 70:
        helpers = HELPERS
    transfer = {}
    if 20 <= into < 40:
        if index == 5:
            helpers = [("Tess", "codex-luna", "low")]
            transfer = {"crossHost": True}
        elif index == 10:
            helpers = [("Bea", "sonnet", "high")]
            transfer = {"crossHost": True}
    is_codex = _is_codex(family)
    context = None if is_codex else CONTEXT[index] if index < len(CONTEXT) else 0.25
    return {"id": f"demo-{index}", "name": name, "family": family, "model": MODELS[family], "effort": effort, "state": "Idle" if home else state, "activity": activity,
            "done": mark == "done", "context": context, "trouble": mark == "trouble", "pulls": PULLS.get(index, []),
            "progress": [min(total, done + (working and into >= 30)), total], "since": now - minutes * 60 - (into - began if home else 0) if working or home else now - into + began - 60,
            "link": None if is_codex else "https://claude.ai/code", "action": "codex" if is_codex else "claude",
            "subagents": [{"id": f"h{i}", "name": n, "family": f, "model": MODELS[f], "effort": e, "state": "Working", **transfer} for i, (n, f, e) in enumerate(helpers)],
            "lead": lead[0] if lead else None, "team": None}


def today(now):
    """The day's work, with each agent's stretches laid out so they end now: the newest first, an hour's break between them."""
    day = {project: rows.copy() for project, rows in DAY.items()}
    for project, name, family, _, _, _, minutes, *_ in CAST:
        if _is_codex(family):
            day.setdefault(project, []).append((name, family, minutes * 60))
    projects = []
    for project, rows in day.items():
        agents = []
        for k, (name, family, seconds) in enumerate(rows):
            end, first = now - 1200 * k, seconds // 2
            agents.append({"name": name, "family": family, "seconds": seconds,
                           "spans": [[int(end - 3 * 3600 - first), int(end - 3 * 3600)], [int(end - (seconds - first)), int(end)]]})
        projects.append({"project": project, "seconds": sum(a["seconds"] for a in agents), "agents": agents})
    projects.sort(key=lambda p: -p["seconds"])
    return {"projects": projects, "seconds": sum(p["seconds"] for p in projects)}


def snapshot():
    now, rooms, home = clock(), {}, []
    for i, row in enumerate(CAST):
        a = _agent(i, now)
        if a["state"] == "Idle" and now - a["since"] > HOME_SECONDS:  # the same rule as the real studio
            home.append({**a, "project": row[0]})
        else:
            rooms.setdefault(row[0], []).append(a)
    tokens = [{"project": p, "tokens": n} for p, n in sorted(TOKENS.items(), key=lambda r: -r[1])]
    plan = {"hours": {"used": 34, "resets": now - now % 3600 + 2 * 3600},
            "week": {"used": 58, "resets": now - now % 86400 + 3 * 86400}}
    return {"now": now, "today": today(now), "tokens": {"total": sum(TOKENS.values()), "projects": tokens},
            "plan": plan, "usage": [{"provider": "claude", "limits": plan},
                                    {"provider": "codex", "limits": {"week": {"used": 0, "resets": now + 86400}},
                                     "tokens": {"total": 30000, "projects": [
                                         {"project": "bike-route-finder", "tokens": 18000},
                                         {"project": "recipe-box", "tokens": 12000},
                                     ]}}],
            "home": sorted(home, key=lambda a: a["name"]),
            "rooms": [{"project": name, "agents": rows} for name, rows in with_leads(rooms).items()]}


RECIPE_TITLE = "Review recipe import before the community cookbook goes live"
RECIPE_REPLY = "The importer read all 12 recipe cards."
RECIPE_REQUESTS = {
    "claude": "Check the quantities on the twelve imported cards",
    "codex": "Compare cup and gram conversions before publishing",
}


def recipe_text(provider):
    return {"title": RECIPE_TITLE, "request": RECIPE_REQUESTS[provider], "message": RECIPE_REPLY}


def detail(agent_id):
    now = clock()
    for i, (_, _, _, _, _, _, _, story, *_) in enumerate(CAST):
        if agent_id == f"demo-{i}":
            agent = _agent(i, now)
            if agent["action"] == "codex":
                steps = ["Running checks", "Editing routes.py"] if i == 6 else []
                return {**agent, "steps": steps, "message": "The river route avoids the steepest hill." if i == 6 else None,
                        **(recipe_text("codex") if i == 10 else {})}
            steps = [agent["activity"] or "Commit the change"] + [text for _, state, text in story[::-1] if state == "Working" and text != agent["activity"]]
            return {**agent, "steps": steps + ["Run the tests", "Reading README.md", "Look at how the project is set up"],
                    "message": "The layout works at all three widths now. One thing is left to decide before I finish: on a phone the crater photo pushes the sign-up button below the first screen."
                    if i == 1 else "The first part is done and its tests pass. I'm moving on to the next task in the list.",
                    **(recipe_text("claude") if i == 5 else {})}
    return None
