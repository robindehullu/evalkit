"""Write the sites of harnesses/web_research/sites from their sources in this folder:

  .venv/bin/python tools/web_sites/build.py shop town manual     # invented: the same pages every time
  .venv/bin/python tools/web_sites/build.py wikipedia            # fetches the articles of wikipedia.txt again, as they are today

A changed site makes new versions of the tasks that use it: their answers are asked again. So fetch Wikipedia only when
its questions change too."""
import importlib
import json
import sys
from datetime import date
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SITES = HERE.parents[1] / "harnesses" / "web_research" / "sites"
INVENTED = ("shop", "town", "manual")


def lines(pages: list[dict]) -> str:
    return "".join(json.dumps(p, ensure_ascii=False) + "\n" for p in pages)


def write(name: str, site: dict, pages: list[dict]):
    folder = SITES / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "site.yaml").write_text(yaml.safe_dump(site, sort_keys=False, allow_unicode=True, width=110))
    (folder / "pages.jsonl").write_text(lines(pages))
    print(f"{name}: {len(pages)} pages, {sum(len(p['text']) for p in pages):,} characters")


def main(names):
    sys.path.insert(0, str(HERE))
    for name in names:
        source = importlib.import_module(name)
        if name in INVENTED:
            write(name, source.SITE, source.pages())
        elif name == "wikipedia":
            titles = [t for t in (HERE / "wikipedia.txt").read_text().splitlines() if t and not t.startswith("#")]
            write(name, {"title": "Wikipedia", "url": "https://en.wikipedia.org", "date": date.today(),
                         "license": "Text of Wikipedia by its authors, CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/); every"
                                    " page names its article and revision. Changed: made into plain text, without references and pictures.",
                         "about": "Articles of the English Wikipedia about events of late 2026, and articles around them."},
                  source.articles(titles))


if __name__ == "__main__":
    main(sys.argv[1:] or sys.exit(__doc__))
