"""Which tasks are short, medium or long: how long a task takes models, as one value that is the same for every config.

Each config's durations are divided by its own median duration, so that a slow model weighs no more than a fast one; a task's
length is the median of that over the configs that decide (`deciding`). The tasks in that order make three groups of equal
size. Give `split` every task of a skill (not catalog.APART), not only those being compared, or a task's group depends on what
the person selects.
Long is not the same as hard: the names say what is measured."""
import statistics
from collections import Counter

NAMES = ("short", "medium", "long")


def deciding(configs) -> list:
    """The configs whose durations decide: those in use, one per variant (name and images), so that a variant with more
    efforts weighs no more and an extra effort moves no task. Of several it is one not made for a further effort (its name is
    the variant's own), then one that thinks, then the preferred one, then the first by name. configs: {config: a row of
    config_summary}"""
    by = {}
    for name, c in configs.items():
        if c["status"] in ("active", "preferred"):
            by.setdefault((c["base_variant"], c["vision"]), []).append(
                (c["variant"] != c["base_variant"], not c["thinking"], c["status"] != "preferred", name))
    return sorted(min(of)[-1] for of in by.values())


def _seconds(task, configs) -> list:
    return [task["duration"][c] for c in configs if task["duration"].get(c) is not None]


def split(tasks, configs) -> list:
    """The group (NAMES) of each task, in the order given; None for one without a duration. tasks: [{"duration": {config:
    seconds or None}}]; configs: the ones that decide."""
    own = {c: statistics.median(ds) for c in configs if (ds := [s for t in tasks for s in _seconds(t, [c])])}
    length = {}
    for k, t in enumerate(tasks):
        relative = [t["duration"][c] / own[c] for c in own if own[c] and t["duration"].get(c) is not None]
        if relative:
            length[k] = statistics.median(relative)
    out = [None] * len(tasks)
    for place, k in enumerate(sorted(length, key=length.get)):
        out[k] = NAMES[place * len(NAMES) // len(length)]
    return out


def describe(tasks, configs) -> dict:
    """What a group holds: the number of tasks, the lowest and highest median duration of one over `configs`, and how many
    tasks of each category, most first."""
    typical = [statistics.median(ds) for t in tasks if (ds := _seconds(t, configs))]
    return {"n": len(tasks), "from": min(typical, default=None), "to": max(typical, default=None),
            "categories": dict(Counter(t["category"] for t in tasks).most_common())}
