/* A queue item's whole log in a <pre> that stays in the page (index.html) while the tab around it is redrawn, so scroll
   position and selected text survive a refresh. Each load fetches only what was added to the log. */
import {get} from "./api.js";

/** load(file) brings `pre` up to date with that log. It follows the newest line unless you scrolled up. */
export function logView(pre) {
  let shown = null, end = 0;
  return async function load(file) {
    const r = await get(`/api/log?file=${encodeURIComponent(file)}&start=${file === shown ? end : 0}`);
    const other = file !== shown, follow = other || pre.scrollHeight - pre.scrollTop - pre.clientHeight < 8;
    if (other || r.start === 0) pre.textContent = r.text;
    else if (r.start !== end) return;   // an overlapping load already added this part
    else if (r.text) pre.append(r.text);
    shown = file;
    end = r.end;
    if (follow) pre.scrollTop = pre.scrollHeight;
  };
}
