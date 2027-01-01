/* Moving a row of the queue to another place: drag its handle (.qgrip), or type a number in its field (.qplace). Both
   call onMove(id, place), place counted from 1. While a row is dragged nothing moves in the page's structure, only by
   transform; whoever draws the list asks dragging() and leaves it alone until then. */
const EDGE = 70, SCROLL = 12;   // px: this close to the window's edge the page scrolls, this far per frame

let drag = null;
export const dragging = () => drag !== null;

/** where the dragged row would land: past each row whose middle its leading edge has crossed */
function target({rows, from, dy}) {
  const top = rows[from].top + dy, bottom = top + rows[from].height;
  const middle = r => r.top + r.height / 2;
  let to = from;
  while (to < rows.length - 1 && bottom > middle(rows[to + 1])) to++;
  while (to > 0 && top < middle(rows[to - 1])) to--;
  return to;
}

function draw() {
  const {rows, from} = drag, first = rows[0], last = rows.at(-1), me = rows[from];
  const dy = drag.y + window.scrollY - drag.start;
  drag.dy = Math.max(first.top - me.top, Math.min(last.top + last.height - me.top - me.height, dy));
  drag.to = target(drag);
  rows.forEach((r, i) => {
    const shift = i === from ? drag.dy : i > from && i <= drag.to ? -me.height : i < from && i >= drag.to ? me.height : 0;
    r.el.style.transform = shift ? `translateY(${shift}px)` : "";
  });
}

function autoScroll() {
  if (!drag) return;
  const by = drag.y < EDGE ? -SCROLL : drag.y > window.innerHeight - EDGE ? SCROLL : 0;
  if (by) window.scrollBy(0, by);   // the scroll event draws
  requestAnimationFrame(autoScroll);
}

/** end the drag; on a drop at another place the rows stay as dropped until the list is drawn again */
function end(root, drop, onMove) {
  const {rows, from, to, grip, pointer} = drag;
  drag = null;
  if (grip.hasPointerCapture(pointer)) grip.releasePointerCapture(pointer);
  root.classList.remove("reorder");
  rows[from].el.classList.remove("drag");
  if (drop && to !== from) return onMove(+rows[from].el.dataset.id, to + 1);
  for (const r of rows) r.el.style.transform = "";
}

export function initReorder(root, onMove) {
  root.addEventListener("pointerdown", e => {
    const grip = e.target.closest(".qgrip");
    if (!grip || e.button !== 0 || drag) return;
    e.preventDefault();
    document.activeElement.blur();   // a number typed but not entered yet counts first
    const row = grip.closest(".qrow");
    const rows = [...row.parentElement.querySelectorAll(".qrow")].map(el => {
      const b = el.getBoundingClientRect();
      return {el, top: b.top + window.scrollY, height: b.height};
    });
    const from = rows.findIndex(r => r.el === row);
    drag = {rows, from, to: from, dy: 0, y: e.clientY, start: e.clientY + window.scrollY, grip, pointer: e.pointerId};
    grip.setPointerCapture(e.pointerId);
    root.classList.add("reorder");
    row.classList.add("drag");
    requestAnimationFrame(autoScroll);
  });
  root.addEventListener("pointermove", e => {
    if (drag?.pointer === e.pointerId) { drag.y = e.clientY; draw(); }
  });
  root.addEventListener("pointerup", e => { if (drag?.pointer === e.pointerId) end(root, true, onMove); });
  root.addEventListener("pointercancel", e => { if (drag?.pointer === e.pointerId) end(root, false, onMove); });
  window.addEventListener("scroll", () => { if (drag) draw(); }, {passive: true});
  window.addEventListener("keydown", e => { if (drag && e.key === "Escape") end(root, false, onMove); });

  root.addEventListener("focusin", e => { if (e.target.matches(".qplace")) e.target.select(); });
  root.addEventListener("keydown", e => {
    if (!e.target.matches(".qplace")) return;
    if (e.key === "Escape") e.target.value = e.target.defaultValue;
    if (e.key === "Escape" || e.key === "Enter") e.target.blur();   // leaving a changed field fires change
  });
  root.addEventListener("change", e => {
    const f = e.target;
    if (!f.matches(".qplace")) return;
    const place = /^\d+$/.test(f.value.trim()) ? Math.max(1, +f.value) : null;
    if (place === null || place === +f.defaultValue) f.value = f.defaultValue;
    else onMove(+f.dataset.id, place);
  });
}
