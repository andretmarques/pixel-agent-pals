"""A made-up studio on a 90-second loop, for trying the app without Claude Code and for the README pictures."""
import time

clock = time.time
LOOP = 90
MODELS = {"fable": "Fable 5.2", "opus": "Opus 5.5", "sonnet": "Sonnet 5.5", "haiku": "Haiku 5.5"}
HELPERS = [("Search the docs", "haiku", "low"), ("Review the change", "sonnet", "high")]
# project, name, model, effort, tasks done at the start, all tasks, minutes on it, and what happens from each second of the loop
CAST = [
    ("moonbase-app", "Build the launch countdown", "opus", "high", 2, 6, 24,
     [(0, "Working", "Editing countdown.tsx"), (30, "Working", "Run the launch tests"), (60, "Working", "Check it on a small screen")]),
    ("moonbase-app", "Fix the landing page on phones", "sonnet", "medium", 1, 4, 9,
     [(0, "Working", "Compare the page at three widths"), (12, "Needs you", "Should the crater photo stay on phones, or make room for the sign-up button?"),
      (42, "Working", "Editing landing.css"), (75, "Working", "Take new screenshots")]),
    ("pocket-synth", "Design the new sound engine", "fable", "max", 4, 9, 71,
     [(0, "Working", "Plan how voices share memory"), (40, "Working", "Writing engine-plan.md")]),
    ("pocket-synth", "Rename the presets", "haiku", "low", 3, 3, 4, [(0, "Idle", ""), (50, "Working", "Reading presets.json"), (70, "Idle", "")]),
    ("recipe-box", "Import grandma's recipes", "sonnet", "high", 5, 8, 38,
     [(0, "Working", "Turn 214 scanned cards into text"), (45, "Working", "Check the odd measurements")]),
]
# Hours worked so far today, by agent; the projects and the total are summed from these.
DAY = [("Build the launch countdown", "moonbase-app", "opus", 2.4), ("Fix the landing page on phones", "moonbase-app", "sonnet", 0.9),
       ("Design the new sound engine", "pocket-synth", "fable", 1.6), ("Rename the presets", "pocket-synth", "haiku", 0.2),
       ("Import grandma's recipes", "recipe-box", "sonnet", 0.9)]
AGENTS = [{"name": n, "project": p, "family": f, "seconds": int(h * 3600)} for n, p, f, h in sorted(DAY, key=lambda r: -r[3])]
PROJECTS = {}
for _row in AGENTS:
    PROJECTS[_row["project"]] = PROJECTS.get(_row["project"], 0) + _row["seconds"]
TODAY = {"seconds": sum(PROJECTS.values()), "agents": AGENTS,
         "projects": [{"project": p, "seconds": s} for p, s in sorted(PROJECTS.items(), key=lambda r: -r[1])]}


def _agent(index, now):
    project, name, family, effort, done, total, minutes, story = CAST[index]
    into = now % LOOP
    began, state, activity = [step for step in story if step[0] <= into][-1]
    working = state == "Working"
    helpers = HELPERS if index == 0 and into < 70 else []
    return {"id": f"demo-{index}", "name": name, "family": family, "model": MODELS[family], "effort": effort, "state": state, "activity": activity,
            "progress": [min(total, done + (working and into >= 30)), total], "since": now - minutes * 60 if working else now - into + began - 60,
            "link": "https://claude.ai/code",
            "subagents": [{"id": f"h{i}", "name": n, "family": f, "model": MODELS[f], "effort": e, "state": "Working"} for i, (n, f, e) in enumerate(helpers)]}


def snapshot():
    now, rooms = clock(), {}
    for i, row in enumerate(CAST):
        rooms.setdefault(row[0], []).append(_agent(i, now))
    return {"now": now, "today": TODAY,
            "rooms": [{"project": name, "agents": rows} for name, rows in rooms.items()]}


def detail(agent_id):
    now = clock()
    for i, (_, _, _, _, _, _, _, story) in enumerate(CAST):
        if agent_id == f"demo-{i}":
            agent = _agent(i, now)
            steps = [agent["activity"] or "Commit the change"] + [text for _, state, text in story[::-1] if state == "Working" and text != agent["activity"]]
            return {**agent, "steps": steps + ["Run the tests", "Reading README.md", "Look at how the project is set up"],
                    "message": "The layout works at all three widths now. One thing is left to decide before I finish: on a phone the crater photo pushes the sign-up button below the first screen."
                    if i == 1 else "The first part is done and its tests pass. I'm moving on to the next task in the list."}
    return None
