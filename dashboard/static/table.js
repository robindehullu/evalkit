/* Sortable tables. A column is {key, label, tip, num, value(row)}; sort is {key, dir} with dir 1 (ascending) or -1.
   Headers are buttons, so the keyboard can sort; aria-sort says which column and which way. */
import {esc} from "./format.js";

export function header(cols, sort, name) {
  return cols.map(c => {
    const dir = sort.key === c.key ? (sort.dir > 0 ? "ascending" : "descending") : null;
    return `<th class="${c.right ?? c.num ? "n" : ""}"${dir ? ` aria-sort="${dir}"` : ""}><button class="sort" type="button" data-table="${name}"` +
      ` data-sort="${c.key}"${c.tip ? ` title="${esc(c.tip)}"` : ""}>${c.label}</button></th>`;
  }).join("");
}

/** rows ordered by the sort column; rows with no value go last whichever way it runs */
export function sortRows(rows, cols, sort) {
  const value = cols.find(c => c.key === sort.key).value;
  const missing = r => value(r) == null;
  return [...rows].sort((a, b) => missing(a) - missing(b) ||
    (missing(a) ? 0 : sort.dir * (typeof value(a) === "string" ? value(a).localeCompare(value(b)) : value(a) - value(b))));
}

/** the sort after a click on column key: the same column flips, a new one starts best-first (numbers) or A-Z (text) */
export const nextSort = (sort, key, cols) =>
  sort.key === key ? {key, dir: -sort.dir} : {key, dir: cols.find(c => c.key === key).num ? -1 : 1};

/** listen in root for clicks on the sort buttons of table `name` */
export function onSort(root, name, handler) {
  root.addEventListener("click", e => {
    const b = e.target.closest("button.sort");
    if (b && b.dataset.table === name) handler(b.dataset.sort);
  });
}
