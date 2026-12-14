export function panelAction(el, a, note) {
  if (a.action === 'claude') {
    if (a.link === null && !a.team && !note) {
      return [el('p', 'note', 'Remote Control is off for this session, so it can only be opened on your computer.')];
    }
    const route = /^https:\/\/claude\.ai\/code(?:\/(?:session_[A-Za-z0-9_-]+|project\/chan_[A-Za-z0-9_-]+))?$/;
    if (typeof a.link !== 'string' || a.link !== a.link.trim() || !route.test(a.link)) return [];
    const open = el('a', 'open', 'Open in Claude');
    open.href = a.link;
    open.target = '_blank';
    open.rel = 'noopener';
    return [open];
  }
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  if (a.action !== 'codex' || typeof a.id !== 'string' || a.id.length !== 36 ||
      !uuid.test(a.id) || a.link !== `codex://threads/${a.id}`) return [];
  const open = el('a', 'open', 'Open in Codex');
  open.href = a.link;
  open.rel = 'noreferrer noopener';
  return [open, el('p', 'note', 'Opens in ChatGPT desktop on this device. If nothing opens, find this thread in Codex on the original computer.')];
}
