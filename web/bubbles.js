import * as art from './art.js';

const SIGN_RING = 3;
const SIGN_SHADOW_BOTTOM = SIGN_RING + 4;

function signBounds(x, y, width, height) {
  return { left: x - width / 2 - SIGN_RING, right: x + width / 2 + SIGN_RING, bottom: y + height + SIGN_SHADOW_BOTTOM };
}
const bubbleCeiling = (left, right, sign, top) => left < sign.right && right > sign.left ? sign.bottom : top;

export function fitActivityBubbles(room, top) {
  // A bubble that would reach above its room, or up to its room's sign with the sign's ring and shadow, keeps to one line, and is left out when that is not enough; its words stay for screen readers.
  // Offsets leave out the transforms: a bubble hangs above its point, a sign is centered on it.
  const sign = room.querySelector('.sign'), bounds = signBounds(sign.offsetLeft, sign.offsetTop, sign.offsetWidth, sign.offsetHeight);
  for (const bubble of room.querySelectorAll('.bubble:not(.ask)')) {
    const aboveCeiling = () => {
      const center = bubble.offsetLeft, half = bubble.offsetWidth / 2;
      const ceiling = bubbleCeiling(center - half, center + half, bounds, top);
      return bubble.offsetTop - bubble.offsetHeight < ceiling;
    };
    if (!aboveCeiling()) continue;
    if (!bubble.classList.contains('one')) {
      bubble.classList.add('one');
      if (!aboveCeiling()) continue;
    }
    bubble.className = 'hidden';
  }
}

function questionTail(bubble, sign, room, head) {
  const { left, right, tail, height } = bubble;
  const ceiling = bubbleCeiling(left, right, sign, room.top);
  const drop = Math.max(0, Math.ceil(ceiling - (tail - height)));
  if (left < room.left || right > room.right || tail + drop > head) return null;
  return tail + drop;
}

export function fitRoomQuestion(ask, sign, zone, where, scale) {
  const signSize = getComputedStyle(sign);
  const bounds = signBounds(parseFloat(sign.style.left), parseFloat(sign.style.top), parseFloat(signSize.width), parseFloat(signSize.height));
  const room = { left: zone.x * scale, right: (zone.x + zone.w) * scale, top: zone.y * scale };
  const x = parseFloat(ask.style.left), anchor = parseFloat(ask.style.top);
  // The standing sprite's outline starts at its painted height plus five art pixels above its feet.
  const head = (zone.y + Math.round(where.y) - art.height('lead') - 5) * scale;
  const measure = () => {
    const size = getComputedStyle(ask), half = parseFloat(size.width) / 2;
    return questionTail({ left: x - half, right: x + half, tail: anchor, height: parseFloat(size.height) }, bounds, room, head);
  };
  let tail = measure();
  if (tail === null) {
    ask.classList.add('one');
    tail = measure();
  }
  if (tail === null) {
    ask.classList.remove('bubble', 'one');
    ask.classList.add('hidden');
  } else if (tail !== anchor) {
    ask.style.top = `${tail}px`;
  }
}
