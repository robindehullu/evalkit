/* The words, labels and units of the pages, in one table (the "Words" table of CLAUDE.md): a task is one thing asked, an
   answer is one model reply, a model variant is a config's label, a question a config cannot take is n/a, an answer made
   with an older task, config or answer format is out of date. */
export const UNIT = {gib: "GiB", watt: "W", celsius: "°C", tps: "tok/s", mhz: "MHz", seconds: "s", joule: "J"};

/** column key -> [heading, tooltip]. A heading names what is measured, with its unit when the unit is fixed; a duration has
    none, because each value carries its own (format.js, dur) */
export const COLUMN = {
  model: ["model variant", "A config's label. Several configs of one model variant share a row; open it to see them."],
  score: ["score", "Mean score of the answers that count."],
  score_within: ["score in", "The score when an answer only counts if it finished within the limit you set."],
  pass: ["pass", "Share of graded answers that passed."],
  task_duration_s: ["task duration", "Mean time to do a task once, from sending it to the finished answer. The reps of a task are combined by geometric mean, so one slow rep counts for less."],
  tps: [`generation speed (${UNIT.tps})`, "Mean speed at which the model writes."],
  tokens: ["tokens/answer", "Mean number of tokens the model generated per answer."],
  vram_gib: [`VRAM (${UNIT.gib})`, "Peak GPU memory of any answer."],
  energy_j: ["energy/task (J)", "Mean GPU energy to do a task once."],
  answers: ["answers", "Answers that count / answers this model can give in the suite (tasks × reps)."],
  last: ["last answer", "When the newest answer was finished."],
  engine: ["engine", "What serves the model."],
};

/** run and queue item states -> [text, icon, css class, tooltip]: a state is always shown as text */
export const STATE = {
  running: ["running", "loader-circle", "running", "Making answers now."],
  stalled: ["stalled", "circle-exclamation-point", "stalled", "Marked running, but no run process is making progress."],
  done: ["done", "circle-check", "done", "Finished."],
  failed: ["failed", "circle-x", "failed", "The run ended with an error; its log says why."],
  interrupted: ["interrupted", "circle-exclamation-point", "interrupted", "Stopped before it finished; it can be requeued."],
  cancelled: ["cancelled", "circle-x", "cancelled", "Taken out of the queue."],
  postponed: ["postponed", "calendar-clock", "postponed", "Set aside for later: skipped until you requeue it."],
  waiting: ["waiting", "clock", "waiting", "Waiting for its turn."],
};

export const WORD = {
  /** a switch of the leaderboards (support.CAPABILITIES) */
  capTip: c => c.fixed ? `Every task here is one of the ${c.text}, so this stays on.` : c.on ? `On: ${c.text} count (${c.questions}), and models that cannot take them are left out. Click to drop them and compare every model.`
    : `Off: ${c.text} (${c.questions}) are dropped. Click to count them and leave out the models that cannot take them.`,
  outdated: "out of date",
  outdatedTip: "Out of date: made with an older version of the config, before the current answer format was enforced, or held back (it or another rep) by a reply limit that is gone. A run makes it again; the old answer stays in the database as replaced.",
  outdatedCount: n => `${n} out of date`,
  outdatedCountTip: n => `${n} ${n === 1 ? "answer was" : "answers were"} made with an older version of this config. ${n === 1 ? "It still counts" : "They still count"} in this row's numbers until a run makes ${n === 1 ? "it" : "them"} again. An answer to an older version of a task never counts.`,
  syncDue: parts => `sync due: ${parts.join(", ")} changed since the last sync. These numbers are as of that sync; the queue syncs before the run starts.`,
  na: "n/a",
  curveAxis: "answered within (log scale)",
  tied: "tied for best",
  tiedTip: "The difference from the highest score is within the margin (about 95%): these tasks do not show which is better.",
  noVerdict: "Not final",
  noVerdictTip: "Answers are missing or have no duration, so it is not said whether it is tied.",
  noMarginTip: "Too few tasks, or answers missing, to say who is tied.",
  effortRule: "Thick line or large dot: the main entry of a variant, its highest score or a faster effort within 1 point of it. Stronger shade: higher effort. The shading is not a margin.",
  lengthOf: {short: n => `The ${n} that models finish fastest`, medium: n => `The ${n} in between`, long: n => `The ${n} that take models longest`},
  lengthTip: "How long a task takes models, from all tasks and all configs in use: ticking models or suites moves no task to another group, but a new config or task can move a few. Long is not the same as hard.",
  highest: "highest",
  use: gap => `fastest good enough, ${gap} below`,
  useTop: "highest, and fastest good enough",
  lengthRule: open => `${open ? "A row per effort of the selected variants, compared with each other only." : "Each cell is the variant's main entry on those tasks. Select variants to compare all their efforts."} Coloured: the fastest that is tied with the highest score of its column and at most 5 points below it. Pale: behind. Long says how long tasks take, not how hard they are.`,
  lengthNoLimit: "The limit “within” does not apply to this table.",
  leadTip: "Another takes the lead when it is more than 1 point ahead, and not just for a moment.",
  pinTip: "Click to keep this model in colour.",
  naTip: why => `n/a (${why}): this model cannot take this task, so it is not part of its score.`,
  noThinking: "no thinking",
  noThinkingTip: "No thinking: it answers at once, because its thinking is switched off or the model has none.",
  archived: "archived",
  archivedTip: "An archived config of this model variant, kept for reference.",
  retired: "retired",
  retiredTip: "Its config yaml is gone: these answers still count, but it cannot run again until the yaml is back.",
  incomplete: "incomplete",
  incompleteTip: "Not every answer of the selected suites is there and scored for this model variant.",
  pale: why => `Pale bar: ${why.join(", ")}.`,
  unscoredTip: u => [[u.judge, "wait for the judge"], [u.rejudge, "wait to be judged again by the current judge"], [u.grader, "wait for an automatic grader"]]
    .filter(([n]) => n).map(([n, what]) => `Answers that ${what}: ${n}.`).join(" "),
  toGrade: n => `${n} to grade`,
  gradedOf: (graded, all) => graded ? `${graded} of ${all} graded` : "none graded",
  imported: "imported",
  importedTip: n => n ? `${n} imported answers` : "Imported from another run: no speed or energy was measured.",
  builds: n => `${n} builds`,
  buildsTip: n => `Its answers come from ${n} builds of its engine, accepted as giving the same answers (evalkit builds list). Speed and energy are means over them.`,
};

/** the Results tab. RESULT: a row of a grade's reasons (evalkit/graders/explain.py); SHOWS: why a rep has no answer that
    counts (evalkit/results.py) -> [text, sentence]; ANSWER: what an answer's state and grading mean */
export const RESULT = {met: "✓ met", partial: "◐ partial", not_met: "✗ not met"};
export const SHOWS = {
  na: ["n/a", ""],
  failed: ["failed", "The newest try gave no answer; a run tries it again."],
  not_run: ["not run", "This model has not been asked this yet."],
};
export const ANSWER = {
  grading: {graded: "", awaiting_judge: "Waits for the judge.", awaiting_grader: "Waits for an automatic grader.", not_graded: "Not graded: this suite or task only measures."},
  pill: {graded: "graded", awaiting_judge: "waits for the judge", awaiting_grader: "to grade", not_graded: "not graded"},
  state: {error: "the request failed", superseded: "replaced by a later answer", invalid: "set aside"},
  ended: {model: "the model stopped by itself", context: "its context was full", token_cap: "it reached its token limit",
    loop: "evalkit cut it: it kept repeating itself", time_limit: "it reached the time limit", agent_limit: "the task ran out of turns or tokens"},
  oldTask: "answers an older version of the question",
  oldConfig: "made with an older version of the config, and a newer answer exists",
  oldLimit: "held back (it or another rep) by a reply limit that is gone, and a newer answer exists",
  newer: "a newer answer exists",
  oldJudge: "Judged with an older version of the judge: it still counts, but the rubric shown is today's.",
};

/** the x axes of the quality vs speed chart as dots; `lower`: a lower value is better. Against duration it is a line per model
    (curves.js), which is the option `curve` */
export const XMETRIC = {
  tokens: {label: "tokens per answer (log) ← shorter", log: true, lower: true, unit: "tokens"},
  tps: {label: `generation speed (${UNIT.tps}) → faster`, log: false, lower: false, unit: "tps"},
};
export const XMETRIC_OPTION = {curve: "score over duration", settings: "task duration", tokens: "tokens per answer", tps: "generation speed"};
export const PARETO_TIP = "Pareto frontier";

/** how an estimate of the time left was made (evalkit/estimate.py), by rule */
export const BASIS = {
  own: "this config's own earlier durations on these tasks",
  tokens: "other configs' answer lengths on these tasks, at this config's speed and verbosity",
  others: "other configs' durations (no speed known for this config yet)",
  config: "this config's mean duration over the tasks it has done (no one answered these tasks yet)",
  none: "no estimate",
};

export const RANGE = {10: "10 min", 60: "1 hour", 360: "6 hours", 1440: "24 hours", 10080: "7 days"};
