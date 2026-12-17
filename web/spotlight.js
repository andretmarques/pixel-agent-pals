/* Where the stage draws the eye and the keyboard back: TV close-ups, and focus after the panel closes. */

const CLOSE_UP = 1.8, HOLD = 8000;
let backOut = 0, waiting = null;   // waiting: the id of a call that gets focus once its mascot arrives

/** Leans the stage in on a node. The origin is in the stage's own pixels, so a close-up still zoomed or easing out does not shift it. */
export function closeUp(stage, node) {
  const box = node.getBoundingClientRect(), area = stage.getBoundingClientRect();
  const { a: scale } = new DOMMatrixReadOnly(getComputedStyle(stage).transform);
  stage.style.transformOrigin = `${(box.left + box.width / 2 - area.left) / scale}px ${(box.top + box.height / 2 - area.top) / scale}px`;
  stage.classList.add('close-up');
  stage.style.setProperty('--close-up', CLOSE_UP);
  clearTimeout(backOut);
  backOut = setTimeout(() => stage.classList.remove('close-up'), HOLD);
}

/** Focus back on the plate or call with the target's id. A walking call is hidden and cannot take focus, so it waits for focusArrivedCall. */
export function restoreStageFocus(stage, target, walking) {
  const id = target.dataset.open, selector = `[data-open="${CSS.escape(id)}"]`, origin = target.matches('.call') ? '.call' : ':not(.call)';
  const node = stage.querySelector(`${origin}${selector}`) ?? stage.querySelector(selector);
  waiting = node?.matches('.call') && walking(id) ? id : null;
  if (!waiting) node?.focus({ preventScroll: true });
}

/** The waiting call takes focus once it stops walking, unless it left, the panel opened again or focus moved on. */
export function focusArrivedCall(stage, panel, walking) {
  if (!waiting) return;
  const call = stage.querySelector(`.call[data-open="${CSS.escape(waiting)}"]`), active = document.activeElement;
  if (call && walking(waiting)) return;
  waiting = null;
  if (call && !panel.open && (active === document.body || panel.contains(active))) call.focus({ preventScroll: true });
}
