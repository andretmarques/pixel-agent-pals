import { AMBER, limitDial } from './art.js';

const COMMAS = /[,\u055D\u060C\u07F8\u1363\u1802\u1808\u2E32\u2E34\u2E41\u2E49\u2E4C\u3001\uA4FE\uA60D\uA6F5\uFE10\uFE11\uFE50\uFE51\uFF0C\uFF64\u{1144D}\u{1145A}\u{16E97}\u{1DA87}]/gu;   // every punctuation mark Unicode names a comma
const resetWords = new Intl.DateTimeFormat([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });   // the viewer's language, like every other time on the page
const seenWords = new Intl.DateTimeFormat([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const OLD_SECONDS = 3600;   // a Claude reading this many seconds old or more dims
const YEAR_9999 = 253402300799;   // the last second of 9999: format() throws beyond it, and codex.py caps Codex resets there
const SKEW_SECONDS = 300;   // a reading stamped this far past page time still counts as known
const PLAN = { hours: ['5-hour limit', '5h'], week: ['Weekly limit', '7d'] };

/** A Claude reading is old when its time is unknown, or 3600 seconds or more before page time. A time just after page time is fresh: the snapshot's clock is taken before the plan file is read. */
function reading(claude, seen, now) {
  if (!claude) return { old: false, asOf: '', turnsOld: Infinity };   // Infinity: this window never turns old, so it adds no refresh time
  const known = Number.isFinite(seen) && seen >= 0 && seen <= now + SKEW_SECONDS;   // a time further ahead is a bad stamp, and now + 300 stays under the year-9999 cap
  const old = !known || now - seen >= OLD_SECONDS;
  return { old, asOf: known ? `as of ${seenWords.format(seen * 1000).replace(COMMAS, '')}` : 'as of an unknown time', turnsOld: old ? Infinity : seen + OLD_SECONDS };
}

/** A window counts from its reported percent until its reset, so a malformed or past one drops alone, and 0% stays. */
export function usageRows(data, now = data.now ?? Date.now() / 1000) {
  return (data.usage ?? []).map(({ provider, limits, tokens }) => {
    const claude = provider === 'claude';
    const windows = Object.entries(PLAN).flatMap(([key, [label, short]]) => {
      const { used, resets, seen } = limits?.[key] ?? {};
      return Number.isFinite(used) && used >= 0 && used <= 100 && Number.isFinite(resets) && resets > now && resets <= YEAR_9999
        ? [{ key, label, short, used, resets, when: resetWords.format(resets * 1000).replace(COMMAS, ''), wording: claude ? 'used' : 'reported', ...reading(claude, seen, now) }] : [];
    });
    const announcesLimits = !claude && windows.length > 0;
    return {
      name: claude ? 'Claude' : 'Codex', windows, announcesLimits,
      label: claude ? 'Claude Code' : announcesLimits ? 'Codex log limits' : 'Codex',
      note: announcesLimits ? 'A fork can copy an older reading. Check Codex for current limits.' : claude && !windows.length
        ? 'No current reading of your Claude plan. If the status line is off, the README says how to turn it on.' : '',
      tokens: claude ? (data.tokens?.total > 0 ? data.tokens : null) : tokens,
      shortLabel: claude ? 'Claude' : 'Reported Codex',
      countLabel: claude ? 'Claude tokens' : 'Reported Codex tokens',
      projectLabel: claude ? 'Claude tokens' : 'reported Codex tokens',
      reportLabel: claude ? '' : 'Reported Codex tokens today',
    };
  });
}

/** Limit windows count from the snapshot's clock, aged by the browser since that snapshot arrived, so a retained snapshot still expires. Never runs backward within one snapshot. */
export function limitClock() {
  let stamp = null, arrived = 0, time = 0, next = Infinity;
  const now = (snapshot) => {
    const browser = Date.now() / 1000;
    if (snapshot !== stamp) { stamp = snapshot; arrived = browser; time = 0; }
    return time = Math.max(time, (stamp ?? browser) + browser - arrived);
  };
  return {
    rows: (data) => usageRows(data, now(data.now)),
    /** Only the render that draws the dials arms the expiry; a panel reading the rows must not move it. */
    arm(rows) {
      next = Math.min(...rows.flatMap((row) => row.windows.flatMap((w) => [w.resets, w.turnsOld])));
      return rows;
    },
    expired: (data) => now(data.now) >= next,
  };
}

export function todayParts(data, { el, count, worked, clockTime, familyLabel }, rows) {
  const t = data.today, parts = [];
  for (const { label, note, windows, tokens, reportLabel } of rows) {
    parts.push(el('section', '', el('h3', '', label),
      windows.length ? el('ul', '', ...windows.map((window) => el('li', 'line',
        el('span', 'to', `${window.label}, resets ${window.when}${window.asOf ? ` · ${window.asOf}` : ''}`), el('span', 'time', `${window.used}% ${window.wording}`)))) : '',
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

// scrollHeight rounds, so a fraction of a pixel needs the last row's box
const fits = (board) => !(board.scrollHeight > board.clientHeight
  || (board.lastElementChild && board.lastElementChild.getBoundingClientRect().bottom > board.getBoundingClientRect().bottom + 0.25));

/** The front-desk whiteboard. Limits live in its accessible name and in the dials, so only counts and projects fill it. */
export function renderBoard(board, rows, t, compact, { el, count, worked }) {
  const counts = rows.filter((row) => row.tokens);
  const elapsed = t?.seconds ? worked(t.seconds) : '';
  const said = [elapsed ? `${elapsed} worked` : counts.length ? 'no elapsed work yet' : 'no work yet',
    ...counts.map(({ tokens, countLabel, reportLabel }) => reportLabel ? `${reportLabel}: ${count(tokens.total)}` : `${count(tokens.total)} ${countLabel}`),
    ...rows.flatMap(({ label, windows }) => windows.map((w) => `${label}: ${w.label} ${w.used}% ${w.wording}${w.asOf ? ` ${w.asOf}` : ''}, resets ${w.when}`))].join(', ');
  board.setAttribute('aria-label', `Today, ${said}. Opens the list for the day.`);
  board.classList.toggle('with-counts', !compact && counts.length > 0);
  if (compact) return board.replaceChildren(el('b', '', 'Today'));
  const title = el('b', '', 'Today'), head = el('span', 'row head', title, elapsed ? el('b', 'time', elapsed) : '');
  const labels = counts.map(({ countLabel }) => el('span', 'to', countLabel));
  const countRows = counts.map(({ tokens }, i) => el('span', 'row count', labels[i], el('span', 'time', count(tokens.total))));
  const optional = elapsed ? t.projects.map((p) => {
    const row = el('span', 'row bar', el('span', 'to', p.project), el('span', 'time', worked(p.seconds)));
    row.style.setProperty('--fill', `${Math.max(4, Math.round((100 * p.seconds) / t.projects[0].seconds))}%`);
    return row;
  }) : [];
  if (!elapsed && !counts.length) optional.push(el('span', 'row', 'No work yet'));
  board.replaceChildren(head, ...countRows, ...optional);
  if ([...labels, ...countRows].some((node) => node.scrollWidth > node.clientWidth)) {
    title.textContent = 'Today · tokens';
    labels.forEach((label, i) => { label.textContent = counts[i].shortLabel; });
  }
  // Project bars give way first, then the count rows, last first. The head stays.
  const prune = [...countRows, ...optional];
  while (prune.length && !fits(board)) prune.pop().remove();
}

/** One strip row per provider that reports a live window: its name, then a dial with percent and reset for each window. */
export function gaugeRows(rows, { el }) {
  return rows.filter(({ windows }) => windows.length).map(({ name, windows }) => el('span', 'gauge-row', el('b', 'gauge-provider', name),
    ...windows.map(({ key, short, used, when, old }) => el('span', `gauge ${key}${used >= AMBER ? ' high' : ''}${old ? ' old' : ''}`,
      el('span', 'gauge-reading', limitDial(used, old), el('span', '', short), el('b', '', `${used}%`)),
      el('span', '', when)))));
}
