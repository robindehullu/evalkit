/* The words, labels and units of the pages, in one table (the "Words" table of CLAUDE.md): a task is one thing asked, an
   answer is one model reply, a model variant is a config's label, a question a config cannot take is n/a, an answer made
   with an older task, config or answer format is out of date. */
export const UNIT = {gib: "GiB", watt: "W", celsius: "°C", tps: "tok/s", mhz: "MHz", seconds: "s", joule: "J"};

/** column key -> [heading, tooltip] */
export const COLUMN = {
  model: ["model variant", "A config's label. Several configs of one model variant share a row; open it to see them."],
  score: ["score", "Mean score of the answers that count."],
  pass: ["pass", "Share of graded answers that passed."],
  wall: ["s/answer", "Mean time to make one answer."],
  tps: [UNIT.tps, "Mean generation speed."],
  tokens: ["tokens/answer", "Mean number of tokens the model generated per answer."],
  vram_gib: [`VRAM (${UNIT.gib})`, "Peak GPU memory of any answer."],
  energy_j: ["J/answer", "Mean GPU energy per answer."],
  answers: ["answers", "Answers that count / answers this model can give in the suite (tasks × reps)."],
  last: ["last answer", "When the newest answer was made."],
  engine: ["engine", "What serves the model."],
};

/** run and queue item states -> [text, icon, css class, tooltip]: a state is always shown as text */
export const STATE = {
  running: ["running", "loader-circle", "running", "Making answers now."],
  stalled: ["stalled", "circle-exclamation-point", "stalled", "Marked running, but no run process is making progress."],
  done: ["done", "circle-check", "done", "Finished."],
  failed: ["failed", "circle-x", "failed", "The run ended with an error; its log says why."],
  interrupted: ["interrupted", "circle-exclamation-point", "interrupted", "Stopped before it finished; it can be resumed."],
  cancelled: ["cancelled", "circle-x", "cancelled", "Taken out of the queue."],
  paused: ["on hold", "pause", "paused", "Kept in the queue, skipped until resumed."],
  waiting: ["waiting", "clock", "waiting", "Waiting for its turn."],
};

export const WORD = {
  outdated: "out of date",
  outdatedTip: "Out of date: made with an older version of the config, or before the current answer format was enforced. A run makes it again; the old answer stays in the database as replaced.",
  outdatedCount: n => `${n} out of date`,
  outdatedCountTip: n => `${n} ${n === 1 ? "answer was" : "answers were"} made with an older version of this config. ${n === 1 ? "It still counts" : "They still count"} in this row's numbers until a run makes ${n === 1 ? "it" : "them"} again. An answer to an older version of a task never counts.`,
  syncDue: parts => `sync due: ${parts.join(", ")} changed since the last sync. These numbers are as of that sync; the queue syncs before the run starts.`,
  na: "n/a",
  naTip: why => `n/a (${why}): this model cannot take this task, so it is not part of its score.`,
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
  noVision: "no vision",
  builds: n => `${n} builds`,
  buildsTip: n => `Its answers come from ${n} builds of its engine, accepted as giving the same answers (evalkit builds list). Speed and energy are averages over them.`,
};

/** the Results tab. RESULT: a row of a grade's reasons (evalkit/graders/explain.py); SHOWS: why a rep has no answer that
    counts (evalkit/results.py) -> [text, sentence]; ANSWER: what an answer's state and grading mean */
export const RESULT = {met: "✓ met", partial: "◐ partial", not_met: "✗ not met"};
export const SHOWS = {
  na: ["n/a", ""],
  failed: ["request failed", "The newest try gave no answer; a run tries it again."],
  not_run: ["not run", "This model has not been asked this yet."],
};
export const ANSWER = {
  grading: {graded: "", awaiting_judge: "Waits for the judge.", awaiting_grader: "Waits for an automatic grader.", not_graded: "Not graded: this suite or task only measures."},
  pill: {graded: "graded", awaiting_judge: "waits for the judge", awaiting_grader: "to grade", not_graded: "not graded"},
  state: {error: "the request failed", superseded: "replaced by a later answer", invalid: "set aside"},
  oldTask: "answers an older version of the question",
  oldConfig: "made with an older version of the config, and a newer answer exists",
  newer: "a newer answer exists",
  oldJudge: "Judged with an older version of the judge: it still counts, but the rubric shown is today's.",
};

/** the x axes of the quality vs speed chart; `lower`: a lower value is better */
export const XMETRIC = {
  time: {label: "time per answer (log) ← faster", log: true, lower: true, unit: "seconds"},
  solved: {label: "time per fully solved task (log) ← faster", log: true, lower: true, unit: "seconds"},
  tokens: {label: "tokens per answer (log) ← shorter", log: true, lower: true, unit: "tokens"},
  tps: {label: `generation speed (${UNIT.tps}) → faster`, log: false, lower: false, unit: "tps"},
};
export const XMETRIC_OPTION = {time: "time per answer", solved: "time per solved task", tokens: "tokens per answer", tps: UNIT.tps};
export const PARETO_TIP = "Pareto frontier";

/** how a time estimate was made (evalkit/estimate.py), by rule */
export const BASIS = {
  own: "this model's own earlier times on these tasks",
  tokens: "other models' answer lengths on these tasks, at this model's speed and verbosity",
  others: "other models' times (no speed known for this model yet)",
  config: "this model's average time per answer (no one answered these tasks yet)",
  none: "no estimate",
};

export const RANGE = {10: "10 min", 60: "1 hour", 360: "6 hours", 1440: "24 hours", 10080: "7 days"};
