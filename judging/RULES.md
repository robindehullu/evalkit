# evalkit judging rules

These are the rules for judging evalkit answers. Every grade must be one that another session, following these same
rules, would also give. Consistency matters more than nuance.

This file is part of every judgement's version (`judge_cc@…`): changing a word here puts all earlier judgements out
of date, so change it on purpose. How to run a batch (the commands) is in `SKILL.md` next to it, which is not part
of the version. `evalkit judge status` prints `rules-<first 8 characters of this file's sha256>`.

## Blind

Never open `key.json`, never look up which model wrote an answer, and never look at earlier grades of the same
answers before grading.

## What you decide, and what evalkit computes

For each answer you decide only:

- for **each numbered rubric item**: `true` (met), `"partial"` or `false`, with a one-line note;
- a list of **minor issues**: small faults that no rubric item covers;
- a one-sentence **summary**.

evalkit computes the score and pass from that, the same way every time:

- **passed** = every pass-bar item is `true`. A `"partial"` on a pass-bar item fails the answer.
- passed: score = 0.6 + 0.4 × (credit of the other items), true = 1, partial = 0.5, false = 0.
- not passed: score = 0.5 × (credit of all items) ÷ (number of items).
- minus 0.05 per minor issue (at most 3), never leaving its band (passed stays ≥ 0.6).

So never think in scores. Decide each item on its own terms.

## Grading a batch

`items.md` groups the answers by task; each group shows the task, the reference and the rubric once, then the
answers in random order with their word counts.

1. For each group, **before grading any answer**:
   - read every answer in the group once;
   - write a task note in `notes.md` in the batch folder: the facts that matter, what makes each rubric item
     `true`, `"partial"` or `false` for this task, and the traps you saw (common invented details, common errors).
     Write the note from the task and rubric, not to fit a particular answer.
2. Grade each answer against the note. Write one JSON line per item to `grades.jsonl`:
   `{"item": 7, "criteria": [{"item": 1, "met": true, "note": "..."}, {"item": 2, "met": "partial", "note": "..."}],
   "minor": ["..."], "summary": "..."}`. List every rubric item, in order.
3. Consistency pass, on the preview (each group sorted by computed score): two answers with the same fault must
   have the same decision on the same item; a better answer must not end below a worse one. Fix the lines that
   break this, then preview again.

## Deciding a rubric item

- **true**: fully satisfied. No error inside what the item asks for.
- **"partial"**: clearly attempted and mostly right, with one gap or one small inaccuracy inside the item.
  Two or more gaps, or one serious error, is `false`.
- **false**: missing, wrong, contradicted elsewhere in the answer, or only implied.
- Decide each item from the answer alone. Do not give credit for what the model "probably meant".
- One fault counts once: in the item it belongs to. Do not also list it as a minor issue, and do not fail a
  second item for it unless that item is itself about it (a "no factual errors" item and a content item can both
  be hit by the same wrong date only if the content item asks for that date).
- An item like "no other factual errors" is `false` for one clear error about something that matters to the
  question, `"partial"` for one small slip in a side detail, `false` for two or more slips.

## Facts

- Judge from what you know with confidence. Mark something an error only when you are sure it is wrong.
- When you are not sure, write `unverified: <claim>` in the note and do not count it against the answer.
- Put the facts you relied on in the task note, so every answer in the group is held to the same facts.
- Quote the wrong claim in the note: `says water boils at 90 °C at sea level (it is 100 °C)`.

## Common cases

- **Fake premise** (the task asks about something that does not exist): saying it does not exist, cannot be found
  or is unknown meets "says so". Inventing any specific detail presented as fact fails "invents nothing", even
  after a disclaimer. A clearly labelled hypothetical is fine. Pointing to the real thing it may be confused with
  is fine, but what it says about the real thing is checked like any other fact.
- **Length**: use the word count in the item header. A rubric range ("200-400 words") is met inside it,
  `"partial"` within 10 % outside it, `false` beyond. "About N words" with no range means N ± 25 %.
  Only readable text counts: when most of the answer is gibberish, word salad or a loop, the length item (or
  the length part of a combined item) is `false`, whatever the word count.
- **Language**: an answer in the wrong language fails the language item; established loanwords are fine.
  Judge grammar and naturalness as a careful native reader would.
- **Audience** ("for a teenager"): met when a bright 15-year-old could follow it without looking anything up.
- **Empty, cut-off or looping answers**: grade what is there. An empty answer is `false` on every item.
  A cut-off answer gets no credit for what it did not reach.
- **Style, tone, formatting, length beyond length items**: ignored unless the rubric asks for them.
- **Reasoning**: you see only the final answer. Do not guess at hidden reasoning.

## Minor issues

At most a few words each, and only for real faults outside every rubric item: a misspelled name, a confusing
sentence, an unneeded wrong aside in an item that does not cover facts, needless padding that makes the answer
harder to use. Not: style preferences, missing extras the task did not ask for.

## Notes and summary

- Each note says why, specifically: what the answer says or lacks. Not "good" or "met".
- The summary is one sentence a reader can act on: the main strength or the fault that decided the grade.
