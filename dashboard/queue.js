/* evalkit dashboard: Queue tab (run management). Loaded by index.html with one script tag and kept in
   its own file so page edits elsewhere don't touch it. Needs the globals of index.html: $, api, card, esc,
   dur, dt, ago, pct, tab, show, LOAD. API: dashboard/queue_api.py; queue and worker: evalkit/runqueue.py. */
(()=>{
const css=document.createElement("style");css.textContent=`.waiting{background:var(--fill);color:var(--muted)}.cancelled{background:var(--fill);color:var(--muted)}.paused{background:color-mix(in srgb,var(--warn) 16%,transparent);color:var(--warn)}
.btn{background:var(--fill);border:0;border-radius:8px;padding:6px 13px;color:var(--text);font-family:inherit;font-size:13px;font-weight:500;cursor:pointer;
 transition:transform .1s ease-out,background-color .15s ease;white-space:nowrap}
.btn:hover{background:var(--fill2)}.btn:disabled{opacity:.4;cursor:default;transform:none}
.btn.primary{background:var(--accent);color:#fff}.btn.primary:hover{filter:brightness(1.1)}.btn.danger{color:var(--bad)}
.btn.icon{width:30px;height:30px;padding:0;display:inline-grid;place-items:center;font-size:14px}
input[type=text],input[type=number]{background:var(--fill);color:var(--text);border:0;border-radius:8px;padding:7px 11px;font-family:inherit;font-size:13px}
input:focus-visible{outline:3px solid color-mix(in srgb,var(--accent) 45%,transparent)}
.form{display:grid;grid-template-columns:auto 1fr;gap:10px 14px;align-items:center}.form label{color:var(--muted);font-size:13px}
.form select,.form input{width:100%}
.qrow{display:grid;grid-template-columns:28px 1fr auto;gap:12px;align-items:center;padding:10px 0;border-bottom:.5px solid var(--line)}
.qrow:last-child{border-bottom:0}.qrow .t{font-weight:600}.qrow .s{color:var(--muted);font-size:12px;margin-top:2px}
.qnum{color:var(--muted);display:grid;place-items:center end;font-variant-numeric:tabular-nums;font-size:13px;text-align:right}
.qacts{display:flex;gap:6px}.empty{color:var(--muted);padding:6px 0}
.qlog{margin-top:12px}.qlog summary{cursor:pointer;color:var(--accent);font-size:13px}
.meta{color:var(--muted);font-size:12px;margin-top:14px;display:flex;gap:6px 14px;flex-wrap:wrap;align-items:baseline}
.meta details{display:inline}.meta summary{cursor:pointer;color:var(--accent);list-style:none}.meta summary::-webkit-details-marker{display:none}
.meta details[open]{display:block;flex-basis:100%}.meta details[open] pre{margin-top:6px}
.toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:var(--panel2);color:var(--text);padding:10px 18px;border-radius:12px;
 box-shadow:0 8px 30px rgba(0,0,0,.25);font-size:13px;z-index:5;animation:fade .2s ease}
`;document.head.appendChild(css);
/* tab button after "Live", section, loader */
/* One "Runs" tab: queue, what is running, and the run history. It replaces index.html's "Run history" tab, whose
   button is hidden; links to #runs land here. */
const live=document.querySelector('#tabs button[data-k="live"]'),b=document.createElement("button");b.dataset.k="queue";b.textContent="Runs";
const oldRuns=document.querySelector('#tabs button[data-k="runs"]');if(oldRuns)oldRuns.style.display="none";
if(location.hash=="#runs")location.hash="#queue";
live.after(b);const sec=document.createElement("section");sec.id="queue";document.querySelector("main").appendChild(sec);

/* ---- queue: run management ----
 Runs wait in data/run-queue.json and a worker (tmux session evalkit-queue) runs them one at a time.
 The form is built once so typing is not lost on the 5 s refresh; the other parts are redrawn. */
const post=(a,b={})=>fetch("/api/queue/"+a,{method:"POST",headers:{"Content-Type":"application/json","X-Evalkit":"1"},body:JSON.stringify(b)}).then(r=>r.json());
function toast(t){const e=document.createElement("div");e.className="toast";e.textContent=t;document.body.appendChild(e);setTimeout(()=>e.remove(),3200)}
async function act(a,b,msg){const r=await post(a,b);if(r.error)toast(r.error.replace(/^\w+Error: /,""));else if(msg)toast(msg);loadQueue()}
let QO=null,prevKey="";
const SI={waiting:["clock","var(--muted)"],running:["loader-circle spin","var(--good)"],done:["circle-check","var(--good)"],failed:["circle-x","var(--bad)"],
 cancelled:["circle-x","var(--muted)"],interrupted:["circle-exclamation-point","var(--warn)"],paused:["pause","var(--warn)"]};
const stateIcon=new Proxy({},{get:(_,k)=>{const[n,c]=SI[k]||["clock",""],[name,cls]=n.split(" ");return `<span style="color:${c}">${icon(name,cls||"")}</span>`}});
const what=x=>`${esc(x.suite)} <span class="muted">·</span> ${esc(x.config)}`;
function qForm(q){if(QO)return;QO=q;
 $("#qform").innerHTML=card(icon("plus")+"Add a run",`<div class="form">
 <label for="qsuite">Suite</label><select id="qsuite"><option value="">Choose a suite…</option>${q.suites.map(s=>`<option>${esc(s)}</option>`).join("")}</select>
 <label for="qconfig">Config</label><select id="qconfig"><option value="">Choose a config…</option>${q.configs.filter(c=>!c.startsWith("stub")).map(c=>`<option>${esc(c)}</option>`).join("")}</select>
 <label for="qreps">Reps</label><input id="qreps" type="number" min="1" max="20" placeholder="suite default">
 <label for="qnotes">Note</label><input id="qnotes" type="text" maxlength="200" placeholder="optional, saved with the run">
 <span></span><div id="qprev" class="tag">Pick a suite and a config to see how many answers it adds.</div>
 <span></span><div class="qacts"><button class="btn primary" id="qadd" disabled>${icon("plus")}Add to queue</button><button class="btn" id="qfront" disabled>${icon("list-plus")}Run next</button></div></div>`);
 const upd=async()=>{const s=$("#qsuite").value,c=$("#qconfig").value,ok=s&&c;$("#qadd").disabled=$("#qfront").disabled=!ok;
  if(!ok){$("#qprev").textContent="Pick a suite and a config to see how many answers it adds.";return}
  const key=s+"|"+c;prevKey=key;$("#qprev").textContent="Checking which answers already exist…";
  const p=await api(`/api/queue/preview?suite=${encodeURIComponent(s)}&config=${encodeURIComponent(c)}`);if(prevKey!=key)return;
  $("#qprev").innerHTML=p.error?`<span class="err">${esc(p.error)}</span>`:p.to_run==0?`Nothing new to run: all ${p.reused} answers already exist.`:
   `<b style="color:var(--text)">${p.to_run} new answer${p.to_run==1?"":"s"}</b>, ${p.reused} reused${p.eta_s?` · roughly ${dur(p.eta_s)} at this config's average pace`:""}`};
 $("#qsuite").onchange=upd;$("#qconfig").onchange=upd;
 const add=front=>{const b={suite:$("#qsuite").value,config:$("#qconfig").value,reps:+$("#qreps").value||null,notes:$("#qnotes").value,front};
  act("add",b,front?"Added at the front of the queue":"Added to the queue");$("#qnotes").value=""};
 $("#qadd").onclick=()=>add(false);$("#qfront").onclick=()=>add(true)}
/* The running run, condensed from the Live tab's run card: progress, pace and the last few answers.
   The log stays one click away (Run log) for when something goes wrong. a = one entry of /api/live "active". */
let logOpen=false;
function runBody(a){if(!a)return `<div class="empty">Starting: no answers yet.</div>`;
 const p=a.progress,f=p.total?Math.min(1,p.done/p.total):0,own=a.recent.filter(x=>x.run_id==a.run_id&&x.status=="ok"),
  avg=k=>{const v=own.map(x=>x[k]).filter(v=>v!=null);return v.length?v.reduce((s,x)=>s+x,0)/v.length:null},
  w=avg("wall_s"),left=Math.max(0,p.total-p.done),pw=avg("gpu_power_avg_w"),
  sc=x=>x.status!="ok"?"var(--bad)":x.score==null?"var(--muted)":x.score>=1?"var(--good)":x.score>0?"var(--warn)":"var(--bad)";
 const part=a.collection&&a.collection!=a.suite?` (block of ${esc(a.collection)})`:"";
 return `<div class="bar" style="height:10px"><i style="width:${100*f}%;background:var(--good)"></i></div>
 <div class="tag" style="margin-top:6px">${p.done} of ${p.total} answers for ${esc(a.suite)}${part}${p.reused?` (${p.reused} from earlier runs)`:""} · run #${a.run_id} · last answer ${ago(p.last)}</div>
 <div class="dst">${[["score so far",pct(p.score)],["tok/s",fmt(avg("gen_tps"),1)],["per answer",dur(w)],["GPU power",pw?fmt(pw)+" W":"–"],["suite left",!left?"done":w!=null?"~"+dur(left*w):"–"]]
  .map(([l,v])=>`<div><i>${l}</i><b>${v}</b></div>`).join("")}</div>
 <table style="margin-top:12px;table-layout:fixed"><tr><th style="width:auto">last answers</th><th class="n" style="width:58px">tok/s</th><th class="n" style="width:52px">time</th><th class="n" style="width:56px">score</th><th class="n" style="width:68px">when</th></tr>
 ${a.recent.slice(0,5).map(x=>`<tr${x.run_id!=a.run_id?` style="opacity:.6" title="Answered by run #${x.run_id}; this run reuses it"`:""}><td style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(x.task_id)} · rep ${x.rep} · ${fmt(x.gen_tokens)} tokens">${esc(x.task_id)}${x.rep>1?` <span class="muted">rep ${x.rep}</span>`:""}</td><td class="n">${fmt(x.gen_tps,1)}</td><td class="n">${dur(x.wall_s)}</td>
  <td class="n" style="color:${sc(x)}">${x.status!="ok"?"error":pct(x.score)}</td><td class="n muted">${ago(x.started_at)}</td></tr>`).join("")}</table>
 ${a.recent.length>5||p.done>5?`<div class="tag" style="margin-top:8px"><a href="#live">All recent answers and machine stats on Live →</a></div>`:""}`}
async function loadQueue(){if(!$("#qform")){$("#queue").innerHTML=`<div id="qstatus"></div><div class="grid g2" style="margin-top:16px"><div id="qform"></div><div id="qnow"></div></div><div id="qnext"></div><div id="qpaused"></div><div id="qdone"></div><div id="qhist"></div>`}
 const [q,lv]=await Promise.all([api("/api/queue"),api("/api/live").catch(()=>({active:[]}))]);
 if(q.error){$("#qstatus").innerHTML=`<p class="err">${esc(q.error)}</p>`;return}
 qForm(q);
 const items=q.items,run=items.find(x=>x.state=="running"),wait=items.filter(x=>x.state=="waiting"),
  held=items.filter(x=>x.state=="paused"),fin=items.filter(x=>["failed","interrupted"].includes(x.state)).reverse();
 const ws=q.worker||{},wtxt=!q.worker_alive?"Worker not running: queued runs will not start.":q.paused?"Queue on hold: the current run finishes, nothing new starts.":
  (ws.status||"").startsWith("waiting")?"Waiting: a run started outside the queue is using the GPU.":run?"Working through the queue.":wait.length?"Starting the next run…":"Idle: add a run to start it.";
 const wcls=!q.worker_alive?"failed":q.paused?"waiting":"running";
 $("#qstatus").innerHTML=`<div class="card" style="display:flex;gap:14px;align-items:center;flex-wrap:wrap"><span class="pill ${wcls}">${!q.worker_alive?"stopped":q.paused?"on hold":"on"}</span>
  <span>${wtxt}</span><span class="muted" style="font-size:12px" title="${esc(ws.status||"")}">${(ws.status||"").startsWith("waiting")?esc(ws.status.replace(/^.*?: /,"").slice(0,90)):""}</span>
  <span style="margin-left:auto" class="qacts">${!q.worker_alive?`<button class="btn primary" id="qstart">${icon("play")}Start worker</button>`:q.paused?`<button class="btn primary" id="qresume">${icon("play")}Release queue</button>`:`<button class="btn" id="qpause" title="The current run finishes, nothing new starts. To stop the current run, pause it instead.">${icon("pause")}Hold queue</button>`}</span></div>`;
 const act_=lv.active||[],a=run&&(act_.find(r=>r.config==run.config&&(r.suite==run.suite||r.collection==run.suite))||act_.find(r=>r.config==run.config)),ext=!run&&act_[0];
 const keepLog=$("#qnow .qlog pre");const logBottom=!keepLog||keepLog.scrollHeight-keepLog.scrollTop-keepLog.clientHeight<8,logTop=keepLog?.scrollTop;
 $("#qnow").innerHTML=card(run||ext?icon("loader-circle","spin run")+`Now running<span class="livepill"><i></i>In progress</span>`:icon("play")+"Now running",run?`<div class="t" style="font-weight:600;font-size:16px">${what(run)}</div>
  <div class="tag" style="margin:4px 0 12px">queue #${run.id} · started ${dt(run.started)} · running ${dur(q.now-run.started)}${run.starts>1?` · resumed (part ${run.starts}, ${dur(run.ran_s||0)} before)`:""}${run.notes?` · ${esc(run.notes)}`:""}${run.pause?` · <b style="color:var(--warn)">pausing…</b>`:run.cancel?` · <b style="color:var(--bad)">stopping…</b>`:""}</div>
  ${runBody(a)}
  <details class="qlog" ${logOpen?"open":""}><summary>Run log</summary><pre style="margin-top:6px;max-height:160px">${esc((run.tail||[]).join("\n"))}</pre></details>
  <div class="qacts" style="margin-top:12px"><button class="btn" id="qpauserun" ${run.pause||run.cancel?"disabled":""} title="Stop now and keep its answers; Resume continues where it stopped">${icon("pause")}Pause</button><button class="btn danger" id="qcancel" ${run.pause||run.cancel?"disabled":""}>${icon("square")}Stop for good</button></div>`
  :ext?`<div class="t" style="font-weight:600;font-size:16px">${what(ext)}</div><div class="tag" style="margin:4px 0 12px">run #${ext.run_id} · started outside the queue ${ago(ext.started_at)}</div>${runBody(ext)}`
  :`<div class="empty">${!wait.length?"Nothing is running from the queue.":!q.worker_alive?"Start the worker to run the queue.":"The next run starts as soon as the GPU is free."}</div>`);
 {const d=$("#qnow .qlog");if(d){d.ontoggle=()=>logOpen=d.open;const pe=d.querySelector("pre");pe.scrollTop=logBottom?pe.scrollHeight:logTop}}
 $("#qnext").innerHTML=card(`${icon("list-ordered")}Up next <span class="muted" style="font-weight:400">${wait.length||""}</span>`,wait.length?wait.map((x,i)=>{const e=x.estimate||{};
  return `<div class="qrow"><span class="qnum">${i+1}</span><div><div class="t">${what(x)}</div><div class="s">${e.to_run!=null?`${e.to_run} new answers${e.reused?`, ${e.reused} reused`:""}${e.eta_s?` · ~${dur(e.eta_s)}`:""} · `:""}added ${ago(x.added)}${x.reps?` · ${x.reps} reps`:""}${x.notes?` · ${esc(x.notes)}`:""}</div></div>
  <div class="qacts"><button class="btn icon" data-ps="${x.id}" title="Pause: keep it in the queue but skip it until resumed">${icon("pause")}</button><button class="btn icon" data-mv="${x.id}" data-st="-1" title="Move up" ${i==0?"disabled":""}>${icon("arrow-up")}</button><button class="btn icon" data-mv="${x.id}" data-st="1" title="Move down" ${i==wait.length-1?"disabled":""}>${icon("arrow-down")}</button><button class="btn icon danger" data-rm="${x.id}" title="Remove from queue">${icon("x")}</button></div></div>`}).join("")
  :`<div class="empty">The queue is empty.</div>`,"margin-top:16px");
 $("#qpaused").innerHTML=held.length?card(`${icon("pause")}Paused <span class="muted" style="font-weight:400">${held.length} · kept in the queue, skipped until resumed; a resumed run continues from the answers it has</span>`,held.map(x=>{const e=x.estimate||{};
  return `<div class="qrow"><span class="qnum">${stateIcon.paused}</span><div><div class="t">${what(x)}</div><div class="s">queue #${x.id} · paused ${ago(x.paused_at)}${x.ran_s?` after ${dur(x.ran_s)} of running`:" before it started"}${e.to_run!=null&&!x.ran_s?` · ${e.to_run} new answers`:""}${x.reps?` · ${x.reps} reps`:""}${x.notes?` · ${esc(x.notes)}`:""}</div></div>
  <div class="qacts"><button class="btn primary" data-rs="${x.id}">${icon("play")}Resume</button><button class="btn icon danger" data-cn="${x.id}" title="Cancel: take it out of the queue (its answers stay in the database)">${icon("x")}</button></div></div>`}).join(""),"margin-top:16px"):"";
 $("#qdone").innerHTML=fin.length?card(`${icon("circle-exclamation-point")}Queue problems <span class="muted" style="font-weight:400">runs the queue could not finish; their logs say why</span><button class="btn" id="qclear" style="float:right;margin-top:-6px">${icon("trash")}Clear</button>`,fin.slice(0,20).map(x=>`<div class="qrow"><span class="qnum">${stateIcon[x.state]}</span>
  <div><div class="t">${what(x)}</div><div class="s">${dt(x.started||x.added)}${x.started&&x.finished?` · took ${dur(x.finished-x.started)}`:""}${x.rc?` · exit ${x.rc}`:""}${x.log?` · ${esc(x.log)}`:""}</div></div>
  <div class="qacts"><span class="pill ${x.state}">${x.state}</span>${x.state=="interrupted"?`<button class="btn" data-rs="${x.id}">${icon("play")}Resume</button>`:x.state!="done"?`<button class="btn" data-rt="${x.id}">${icon("rotate-ccw")}Run again</button>`:""}</div></div>`).join(""),"margin-top:16px"):"";
 const on=(sel,f)=>{const e=$(sel);if(e)e.onclick=f};
 on("#qstart",()=>act("start",{},"Worker started"));on("#qpause",()=>act("pause"));on("#qresume",()=>act("resume"));on("#qclear",()=>act("clear"));
 on("#qpauserun",()=>act("pause",{id:run.id},"Pausing: the answer in progress is dropped, the rest are kept"));
 on("#qcancel",()=>{if(confirm(`Stop ${run.suite} · ${run.config} for good?\n\nIt leaves the queue. The answers it already has are kept; to continue later, use Pause instead.`))act("cancel",{id:run.id},"Stopping the run…")});
 document.querySelectorAll("[data-mv]").forEach(b=>b.onclick=()=>act("move",{id:+b.dataset.mv,step:+b.dataset.st}));
 document.querySelectorAll("[data-ps]").forEach(b=>b.onclick=()=>act("pause",{id:+b.dataset.ps},"Paused"));
 document.querySelectorAll("[data-rs]").forEach(b=>b.onclick=()=>act("resume",{id:+b.dataset.rs},"Back in the queue"));
 document.querySelectorAll("[data-cn]").forEach(b=>b.onclick=()=>act("cancel",{id:+b.dataset.cn},"Cancelled"));
 document.querySelectorAll("[data-rm]").forEach(b=>b.onclick=()=>act("remove",{id:+b.dataset.rm}));
 document.querySelectorAll("[data-rt]").forEach(b=>b.onclick=()=>act("retry",{id:+b.dataset.rt},"Added to the queue again"));
 loadHistory()}

/* ---- history: every run in the database (from /api/runs), newest first ---- */
let histMode="desktop",histN=30;
async function loadHistory(){const r=await api("/api/runs");if(r.error){$("#qhist").innerHTML=`<p class="err">${esc(r.error)}</p>`;return}
 const imp=x=>!!x.imported,rs=r.filter(x=>histMode=="all"||(histMode=="imported")==imp(x));
 const n=k=>r.filter(x=>x.state==k).length,ans=r.reduce((a,x)=>a+(x.samples||0),0);
 const sel=`<select id="hmode">${[["desktop","Run on this desktop"],["imported","Imported"],["all","All runs"]].map(([k,l])=>`<option value="${k}" ${k==histMode?"selected":""}>${l}</option>`).join("")}</select>`;
 $("#qhist").innerHTML=card(`${icon("rotate-ccw-clock")}History <span class="muted" style="font-weight:400">${r.length} runs (${r.filter(x=>!imp(x)).length} here, ${r.filter(imp).length} imported) · ${fmt(ans)} answers${n("running")?` · ${n("running")} running`:""}${n("stalled")?` · <span style="color:var(--bad)">${n("stalled")} stalled</span>`:""}</span><span style="float:right;margin-top:-6px">${sel}</span>`,
 `<div style="overflow:auto"><table><tr><th></th><th class="n">#</th><th>state</th><th>suite</th><th>config</th><th class="n">answers</th><th class="n">score</th><th class="n">tokens</th><th class="n">duration</th><th>started</th><th>notes</th></tr>
 ${rs.slice(0,histN).map(x=>`<tr><td>${imp(x)||x.state=="running"?"":`<button class="btn icon" data-rq="${esc(x.suite)}|${esc(x.config)}" title="Queue ${esc(x.suite)} · ${esc(x.config)} again (reuses its answers)">${icon("rotate-ccw")}</button>`}</td><td class="n">${x.run_id}</td><td><span class="pill ${x.state}">${x.state}</span></td><td>${esc(x.suite)}</td><td>${esc(x.config)}</td><td class="n">${x.samples_ok}/${x.samples}</td>
 <td class="n">${pct(x.score)}</td><td class="n">${fmt(x.gen_tokens)}</td><td class="n">${dur(x.finished_at?x.duration_s:(x.last_sample||x.started_at)-x.started_at)}</td>
 <td class="muted">${dt(x.started_at)}</td><td class="muted" style="max-width:260px;overflow:hidden;text-overflow:ellipsis" title="${esc(x.notes||"")}">${esc(x.notes||"")}</td>
 </tr>`).join("")}</table></div>
 ${rs.length>histN?`<div style="margin-top:12px"><button class="btn" id="hmore">Show ${Math.min(50,rs.length-histN)} more of ${rs.length-histN}</button></div>`:""}`,"margin-top:16px");
 $("#hmode").onchange=e=>{histMode=e.target.value;histN=30;loadHistory()};const m=$("#hmore");if(m)m.onclick=()=>{histN+=50;loadHistory()};
 document.querySelectorAll("[data-rq]").forEach(b=>b.onclick=()=>{const[s,c]=b.dataset.rq.split("|");act("add",{suite:s,config:c},`Queued ${s} · ${c}`)})}

LOAD.queue=loadQueue;
setInterval(()=>{if(tab=="queue")loadQueue()},5000);
if(location.hash=="#queue"){tab="queue";show()}
})();
