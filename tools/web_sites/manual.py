"""The documentation of an invented server program: a reference, a guide per big version, release notes for every release and
a few articles that time has overtaken. Everything follows from SEED; tests/test_web_sites.py works out the answers."""
import random
from datetime import date, timedelta

SEED = 20270102
SITE = {"title": "Tarnhollow documentation", "url": "https://docs.tarnhollow.example", "date": date(2027, 1, 1),
        "license": "Written for evalkit. The program is invented.",
        "about": "Documentation of an invented message server: reference, guides, release notes and articles."}
BASE = SITE["url"]
LAST = {3: 6, 4: 7, 5: 8, 6: 3}                       # the last minor release of each big version
PATCHES = {"5.8": 9, "6.1": 4, "6.2": 2, "6.3": 1}    # patch releases after x.y.0; the others have 1 to 3
IDLE_CHANGED = "5.4.0"                                # session.idle_timeout: default 1800 -> 600
IDLE_BACK = "6.2.0"                                   # and -> 900
LEAK, LEAK_FIXED = "TH-2291", {"6.1": "6.1.3", "5.8": "5.8.7"}   # a fix in two series
SPILL = ["cache.spill_dir", "cache.overflow_dir", "storage.overflow_path"]   # renamed in 4.0 and in 6.0
MEMORY = {"5": 2, "6": 4}                             # GB, least; the search module comes on top
SEARCH_MEMORY = {"5": 1, "6": 3}
ROUTINE = ["Faster start with many queues.", "The log names the client that closed a connection.", "Fixed a wrong count of waiting messages after a restart.",
           "`tarnctl status` shows the time of the last backup.", "Fixed a crash when a certificate has no common name.",
           "Less memory for idle connections.", "Fixed: a paused queue took new messages.", "The health page answers while a backup runs.",
           "Messages above `message.max_size` get error 413 instead of a closed connection.", "Fixed the order of messages with equal priority.",
           "`tarnctl export` writes one file per queue.", "Updated the bundled TLS library.", "Fixed a typing error in the French messages.",
           "New counter `queue_oldest_seconds`.", "Fixed a slow leak of file handles on Windows."]


def releases() -> list[dict]:
    """Every release, by version: version, day, notes."""
    r, out, day = random.Random(SEED), [], date(2023, 7, 11)
    number, issue = {}, 1100
    for big, last in LAST.items():
        for minor in range(last + 1):
            for patch in range(PATCHES.get(f"{big}.{minor}", r.randint(1, 3)) + 1):
                number[f"{big}.{minor}.{patch}"] = None
    for v in number:
        day += timedelta(days=r.randint(5, 24))
        notes = []
        for text in r.sample(ROUTINE, r.randint(2, 4)):
            issue += r.randint(3, 11)
            notes.append(f"{text} (TH-{issue if issue != 2291 else 2290})")
        out.append({"version": v, "day": day, "notes": notes})
    # from 6.1.0 on, 5.8 gets its fixes on the same days
    days, twins = {x["version"]: x["day"] for x in out}, dict(zip([f"5.8.{n}" for n in range(4, 10)], ["6.1.0", "6.1.1", "6.1.2", "6.1.3", "6.1.4", "6.2.0"]))
    for x in out:
        x["day"] = days[twins.get(x["version"], x["version"])]
    special = {"4.0.0": f"Renamed the setting `{SPILL[0]}` to `{SPILL[1]}`. The old name stops working.",
               "6.0.0": f"Settings for files moved to `storage`: `{SPILL[1]}` is now `{SPILL[2]}`. The old name stops working.",
               IDLE_CHANGED: "The default of `session.idle_timeout` is now 600 seconds instead of 1800.",
               IDLE_BACK: "The default of `session.idle_timeout` is now 900 seconds instead of 600.",
               **{v: f"Security: closed a leak of message headers between tenants ({LEAK})." for v in LEAK_FIXED.values()}}
    for x in out:
        if x["version"] in special:
            x["notes"].insert(r.randrange(len(x["notes"]) + 1), special[x["version"]])
    return out


def reference(big: str) -> str:
    spill = SPILL[{"4": 1, "5": 1, "6": 2}[big]]
    idle = {"4": 1800, "5": 600, "6": 900}[big]
    rows = [("listen.port", 7431, "The port clients connect to."), ("listen.backlog", 512, "Connections that may wait to be accepted."),
            ("session.idle_timeout", idle, "Seconds after which a silent session is closed."), ("session.max_per_user", 20, "Open sessions of one user."),
            ("message.max_size", "4 MB", "The largest message a queue takes."), (spill, "/var/lib/tarnhollow/overflow", "Where messages go that do not fit in memory."),
            ("queue.default_ttl", "7 days", "How long a message is kept."), ("backup.keep", 14, "Backups to keep."), ("log.level", "info", "debug, info, warning or error.")]
    return ("\n".join(["| Setting | Default | Meaning |", "| --- | --- | --- |", *(f"| `{a}` | {b} | {c} |" for a, b, c in rows)])
            + f"\n\nThe defaults are those of the last {big}.x release. [Release notes]({BASE}/releases) say when one changed.")


def pages() -> list[dict]:
    p = lambda path, title, text: {"url": f"{BASE}/{path}".rstrip("/"), "title": f"{title} | {SITE['title']}", "text": text}
    all_releases = releases()
    articles = [
        ("articles/small-machines", "Tarnhollow on a small machine", """Posted in June 2025, for version 5

A server with the search module runs well in 3 GB of memory. Turn off what you do not use and lower `message.max_size`."""),
        ("articles/idle-sessions", "Who closed my session?", f"""Posted in March 2025

A session that is silent for half an hour is closed: the default of `session.idle_timeout` is 1800 seconds. Send a ping every few minutes, or raise the value in the [settings]({BASE}/6/reference/settings)."""),
        ("articles/tenants", "Several tenants on one server", """Posted in October 2025

Each tenant has its own queues, users and limits. Put tenants with very different loads on different servers."""),
    ]
    out = [p("", "Start", "\n".join(["Tarnhollow is a message server. These pages describe versions 4, 5 and 6.", "",
             *(f"- Version {b}: [settings]({BASE}/{b}/reference/settings), [installing]({BASE}/{b}/guide/install)" for b in "654"),
             f"- [Upgrading to version 6]({BASE}/6/guide/upgrade)", f"- [Upgrading to version 4]({BASE}/4/guide/upgrade)", f"- [All releases]({BASE}/releases)",
             f"- [Support and security]({BASE}/support)", "", "Articles:", "", *(f"- [{t}]({BASE}/{u})" for u, t, _ in articles)])),
           p("support", "Support and security", f"""Version 6 gets new features and fixes. Version 5.8 gets security fixes until 30 June 2027. Older versions get nothing.

A security fix is made for every supported series, so it can be in two releases. The [release notes]({BASE}/releases) name the issue.""")]
    for b in "456":
        memory = "" if b == "4" else f"""

## Memory

The server needs at least {MEMORY[b]} GB. Modules come on top: search {SEARCH_MEMORY[b]} GB, archive 1 GB, dashboard half a GB."""
        out += [p(f"{b}/reference/settings", f"Settings of version {b}", reference(b)),
                p(f"{b}/guide/install", f"Installing version {b}", f"""Download the package for your system and start the service with `tarnctl start`. The first start writes `/etc/tarnhollow/tarnhollow.toml` with every [setting]({BASE}/{b}/reference/settings) at its default.{memory}""")]
    out += [p("4/guide/upgrade", "Upgrading to version 4", f"""Stop the server, make a backup and install version 4.

- `{SPILL[0]}` is now called `{SPILL[1]}`.
- Passwords in the old format must be set again."""),
            p("6/guide/upgrade", "Upgrading to version 6", f"""Upgrade to the last 5.8 release first. Then:

- Settings about files have moved to the group `storage`. `tarnctl check-config` lists the names that no longer work.
- The search index is built again, which takes about a minute per GB.
- Clients older than version 4 cannot connect."""),
            p("releases", "All releases", "\n".join(["Newest first.", "", *(f"- [{x['version']}]({BASE}/releases/{x['version']}), {x['day']:%d %B %Y}" for x in sorted(all_releases, key=lambda x: x["day"], reverse=True))]))]
    out += [p(f"releases/{x['version']}", f"Release {x['version']}", "\n".join([f"Released on {x['day'].day} {x['day']:%B %Y}", "", *(f"- {n}" for n in x["notes"])]))
            for x in all_releases]
    return out + [p(*a) for a in articles]
