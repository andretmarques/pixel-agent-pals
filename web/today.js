const PLAN = { hours: '5-hour limit', week: 'Weekly limit' };

export function usageRows(data) {
  return (data.usage ?? []).map(({ provider, limits, tokens }) => {
    const claude = provider === 'claude';
    const windows = Object.keys(PLAN).filter((key) => limits?.[key]?.used != null).map((key) => ({
      ...limits[key], label: PLAN[key], wording: claude ? 'used' : 'reported',
      barLabel: claude ? (key === 'hours' ? 'Claude, 5 hours' : 'Claude, week') : '',
    }));
    const announcesLimits = !claude && windows.length > 0;
    return {
      windows, announcesLimits,
      label: claude ? 'Claude Code' : announcesLimits ? 'Codex log limits' : 'Codex',
      note: announcesLimits ? 'A fork can copy an older reading. Check Codex for current limits.' : claude && !windows.length
        ? 'To see how much of your Claude plan is used, turn on the status line. The README says how.' : '',
      tokens: claude ? (data.tokens?.total > 0 ? data.tokens : null) : tokens,
      shortLabel: claude ? 'Claude' : 'Reported Codex',
      countLabel: claude ? 'Claude tokens' : 'Reported Codex tokens',
      projectLabel: claude ? 'Claude tokens' : 'reported Codex tokens',
      reportLabel: claude ? '' : 'Reported Codex tokens today',
    };
  });
}

export function todayParts(data, { el, count, worked, resets, clockTime, familyLabel }) {
  const t = data.today, rows = usageRows(data), parts = [];
  for (const { label, note, windows, tokens, reportLabel } of rows) {
    parts.push(el('section', '', el('h3', '', label),
      windows.length ? el('ul', '', ...windows.map((window) => el('li', 'line',
        el('span', 'to', `${window.label}, ${resets(window.resets)}`), el('span', 'time', `${window.used}% ${window.wording}`)))) : '',
      note ? el('p', 'note', note) : '',
      tokens && reportLabel ? el('p', 'line', el('span', 'to', `${reportLabel}: ${count(tokens.total)}`)) : '',
      tokens ? el('p', 'note', reportLabel
        ? 'Some replies have no report. We subtract cached input as recorded. Older reports can drop out of the log window, so a replay can look new.'
        : `${count(tokens.total)} tokens sent and received today, not counting what was reread from the cache.`) : ''));
  }

  const elapsed = t?.seconds ? t.projects : [];
  const projects = new Map(elapsed.map((p) => [p.project, { elapsed: p, counts: [] }]));
  for (const { tokens, projectLabel } of rows) {
    for (const { project, tokens: amount } of tokens?.projects ?? []) {
      if (!projects.has(project)) projects.set(project, { counts: [] });
      projects.get(project).counts.push(`${count(amount)} ${projectLabel}`);
    }
  }

  const all = elapsed.flatMap((p) => p.agents.flatMap((a) => a.spans ?? [])), now = data.now ?? Date.now() / 1000;
  const from = Math.min(now - 3600, ...all.map(([start]) => start)), span = Math.max(1, now - from);
  const strip = (spans) => {
    const bar = el('span', 'strip');
    bar.setAttribute('aria-hidden', 'true');
    for (const [start, end] of spans ?? []) {
      const piece = el('i');
      piece.style.left = `${(100 * (start - from)) / span}%`; piece.style.width = `${Math.max(0.6, (100 * (end - start)) / span)}%`;
      bar.append(piece);
    }
    return bar;
  };

  if (t?.seconds) parts.push(el('p', 'total', worked(t.seconds)), el('p', 'note', 'All agents added together'),
    el('p', 'line note', el('span', '', `From ${clockTime(from)}`), el('span', '', 'to now')));
  else parts.push(el('p', 'note', rows.some(({ tokens }) => tokens) ? 'No elapsed work yet.' : 'No work yet.'));

  for (const [project, { elapsed: work, counts: [first, ...rest] }] of projects) {
    const value = [first, work && worked(work.seconds)].filter(Boolean).join(' · ');
    parts.push(el('section', '', el('h3', 'line today-project', el('span', 'to', project), value ? el('span', 'time', value) : ''),
      ...rest.map((label) => el('p', 'line', el('span', 'to', label))),
      work ? el('ul', '', ...work.agents.map((a) => el('li', 'day', el('span', 'line',
        el('span', 'to', `${a.name} · ${familyLabel(a.family)}`), el('span', 'time', worked(a.seconds))), strip(a.spans)))) : ''));
  }
  return parts;
}
