"""The invented outdoor shop of harnesses/web_research: products, prices, rules and articles that exist nowhere else, so
no model can know them. CATALOGUE and the constants are the facts; the pages are written from them, and
tests/test_web_sites.py works every answer out of them again. Everything follows from SEED: the same pages every time."""
import random
from datetime import date

SEED = 20270101
SITE = {"title": "Fjelltorp Outdoor", "url": "https://www.fjelltorp-outdoor.example", "date": date(2027, 1, 1),
        "license": "Written for evalkit. The shop, its brands and its products are invented.",
        "about": "An invented web shop for camping and hiking gear: 8 categories, 200 products and the shop's own pages."}
BASE = SITE["url"]
BRANDS = {"Aldra": 5, "Brennholt": 3, "Cairnwick": 10, "Dovrelund": 2, "Eskerby": 5, "Fennmark": 3, "Granvik": 4}   # warranty, years
ZIP_WARRANTY = {"Aldra": 2, "Cairnwick": 3, "Eskerby": 1}   # years on zips, where the brand sets them apart
STEMS = ("Ravn Skarv Lysa Tind Heia Bekk Mosa Fonn Ulvik Sølen Grend Kvist Rusta Veslo Hauk Orrin Jervik Tverra Nupen"
         " Elgna Storm Halden Varde Myrra Torvet").split()

# Delivery (EUR), by country: standard, free from this order value, and the surcharge for each bulky item
DELIVERY = {"Norway": (4.90, 60, 9.00), "Sweden": (6.90, 90, 12.00), "Germany": (7.50, 100, 14.50),
            "Belgium": (8.50, 120, 16.50), "Netherlands": (8.50, 120, 15.00), "France": (9.90, 150, 18.00)}
RETURN_DAYS, RETURN_DAYS_CLUB = 30, 45          # of unused articles, for everyone and for club members
OLD_RETURN_DAYS, OLD_RETURN_DAYS_CLUB = 60, 100   # until 31 March 2026, as an old article still says
CLUB_DISCOUNT = 0.08
PLANE_WH = 100                                   # most a power bank may hold in hand luggage
CELL_V = 3.7


def _products() -> list[dict]:
    r, out = random.Random(SEED), []

    def add(cat, kind, n, make):
        names = [(b, s) for b in BRANDS for s in STEMS]
        r.shuffle(names)
        for brand, stem in names[:n]:
            p = {"category": cat, "brand": brand, "number": f"{cat[:2].upper()}{r.randint(10000, 99999)}", "bulky": False,
                 "stock": r.choice(["in stock", "in stock", "in stock", "2 to 3 weeks"]), **make(brand, stem)}
            p["name"] = f"{brand} {stem} {p.pop('model')}".strip()
            p["kind"] = kind
            out.append(p)

    price = lambda lo, hi: round(r.uniform(lo, hi) / 5) * 5 - 0.05

    def tent(b, s):
        k = r.choice([1, 2, 2, 2, 3, 3, 4])
        w = round((700 + 520 * k) * r.uniform(0.8, 1.5) / 10) * 10
        return {"model": str(k), "price": price(120 + 60 * k, 480 + 90 * k), "bulky": k >= 4,
                "specs": {"Persons": k, "Weight": f"{w} g", "Flysheet water column": f"{r.choice([2000, 3000, 4000, 5000])} mm",
                          "Groundsheet water column": f"{r.choice([3000, 5000, 6000, 10000])} mm", "Seasons": r.choice([3, 3, 4]),
                          "Packed size": f"{r.randint(38, 55)} x {r.randint(12, 20)} cm"},
                "raw": {"persons": k, "weight": w}}

    def bag(b, s):
        t, w = r.randint(-14, 8), r.randrange(620, 1700, 10)
        long = w + r.randrange(60, 160, 10)
        p = price(110, 460)
        return {"model": "Down" if t < 0 else "Light", "price": p,
                "specs": {"Comfort temperature": f"{t} °C", "Limit temperature": f"{t - r.randint(4, 7)} °C",
                          "Filling": "goose down" if t < 0 else "synthetic"},
                "variants": [["Length", "For people up to", "Weight", "Price"],
                             ["Regular", "185 cm", f"{w} g", p], ["Long", "200 cm", f"{long} g", p + 20]],
                "raw": {"comfort": t, "weight": w, "long": long}}

    def stove(b, s):
        fuel = r.choice(["gas", "gas", "gas", "multi-fuel", "spirit"])
        return {"model": {"gas": "Gas", "multi-fuel": "Multi", "spirit": "Spirit"}[fuel], "price": price(30, 190),
                "specs": {"Fuel": fuel, "Output": f"{r.randrange(1400, 3600, 100)} W", "Weight": f"{r.randrange(75, 480, 5)} g",
                          "Boils 1 litre in": f"{r.randint(3, 8)} min {r.choice([0, 15, 30, 45])} s",
                          "Ignition": r.choice(["piezo", "none"])}, "raw": {"fuel": fuel}}

    def lamp(b, s):
        lumen, usb = r.randrange(200, 1300, 50), r.random() < 0.6
        ip, w = r.choice(["IPX4", "IPX4", "IPX6", "IPX7", "IPX8"]), r.randrange(38, 140, 2)
        if usb and ip == "IPX8" and w < 60:
            w += 30   # no lamp is all three: a question asks for one
        return {"model": str(lumen), "price": price(25, 140),
                "specs": {"Light output": f"{lumen} lumens", "Runtime at full output": f"{r.randint(2, 9)} hours",
                          "Runtime at 30 lumens": f"{r.randrange(40, 180, 5)} hours",
                          "Power": "built-in battery, charged by USB-C" if usb else "3 x AAA",
                          "Water protection": ip, "Weight with battery": f"{w} g"},
                "raw": {"usb": usb, "ip": ip, "weight": w}}

    def pack(b, s):
        litres, w = r.choice([18, 24, 28, 35, 45, 55, 65, 75]), r.randrange(600, 2300, 10)
        colours = r.sample(["Moss", "Slate", "Rust", "Night blue", "Ochre"], 3)
        return {"model": str(litres), "price": price(60, 320), "bulky": litres >= 65,
                "specs": {"Volume": f"{litres} litres", "Weight": f"{w} g", "Largest load": f"{litres // 4 + r.randint(4, 9)} kg",
                          "Rain cover": r.choice(["included", "not included"])},
                "variants": [["Colour", "Back length S-M", "Back length M-L"],
                             *([c, r.choice(["in stock", "sold out"]), r.choice(["in stock", "sold out"])] for c in colours)],
                "raw": {"litres": litres}}

    def bank(b, s):
        mah, watt = r.choice([5000, 10000, 15000, 20000, 24000, 26000, 30000]), r.choice([15, 20, 30, 45, 65, 100])
        return {"model": f"{mah // 1000}K", "price": price(25, 180),
                "specs": {"Capacity": f"{mah} mAh at {CELL_V} V", "Largest output": f"{watt} W", "Ports": r.choice(["1 x USB-C", "2 x USB-C", "1 x USB-C, 1 x USB-A"]),
                          "Weight": f"{mah // 55 + r.randrange(0, 60, 5)} g", "Solar panel": r.choice(["no", "no", "no", "yes"])},
                "raw": {"mah": mah, "watt": watt}}

    def mat(b, s):
        rv, w = r.randrange(14, 72) / 10, r.randrange(320, 1100, 10)
        p = price(50, 230)
        return {"model": "Mat", "price": p,
                "specs": {"R-value": rv, "Thickness": f"{r.choice([5, 6.5, 7.5, 8, 10])} cm"},
                "variants": [["Size", "Length x width", "Weight", "Price"], ["Regular", "183 x 51 cm", f"{w} g", p],
                             ["Wide", "183 x 64 cm", f"{w + 120} g", p + 15]], "raw": {"r": rv, "weight": w}}

    def pot(b, s):
        v = r.choice([0.6, 0.9, 1.3, 1.8, 2.5])
        return {"model": f"{v} L", "price": price(20, 110),
                "specs": {"Volume": f"{v} litres", "Material": r.choice(["titanium", "aluminium", "steel"]),
                          "Weight": f"{r.randrange(90, 620, 5)} g", "Heat exchanger": r.choice(["yes", "no"])}, "raw": {}}

    for cat, kind, n, make in (("tents", "tent", 32, tent), ("sleeping-bags", "sleeping bag", 26, bag), ("stoves", "stove", 26, stove),
                               ("headlamps", "headlamp", 26, lamp), ("backpacks", "backpack", 28, pack),
                               ("power-banks", "power bank", 20, bank), ("sleeping-mats", "sleeping mat", 22, mat),
                               ("cookware", "pan", 20, pot)):
        add(cat, kind, n, make)
    return out


CATALOGUE = _products()
BY_NAME = {p["name"]: p for p in CATALOGUE}
eur = lambda x: f"€ {x:,.2f}"
slug = lambda s: s.lower().replace("ø", "o").replace(" ", "-").replace(".", "-")
product_url = lambda p: f"{BASE}/products/{slug(p['name'])}"
watt_hours = lambda p: p["raw"]["mah"] * CELL_V / 1000


def first(category, rule=lambda p: True):
    return next(p for p in CATALOGUE if p["category"] == category and rule(p))


# The products the shop's own pages and the questions are about
REVISED_TENT = first("tents", lambda p: p["brand"] == "Eskerby")
POLES = {"until 2024": "SP-4471", "from 2025": "SP-5203"}   # pole set by the year the tent was made
GONE_LAMP, NEW_LAMP = "Granvik Lykta 350", first("headlamps", lambda p: p["brand"] == "Granvik")
ORDER_TENT = first("tents", lambda p: p["bulky"])
ORDER_STOVE = first("stoves", lambda p: p["price"] < 90)


def order_total(country, items, club=False) -> float:
    """What an order costs: items [(product, how many)], with delivery."""
    goods = round(sum(p["price"] * n for p, n in items) * (1 - CLUB_DISCOUNT * club), 2)
    standard, free_from, bulky = DELIVERY[country]
    return round(goods + (0 if goods >= free_from else standard) + bulky * sum(n for p, n in items if p["bulky"]), 2)


def cold_kit() -> list[tuple[dict, float]]:
    """[(product, price)] of the cheapest kit of things in stock for a cold trip, by the shop's own advice: a tent for 2 (groundsheet
    of 5,000 mm), a sleeping bag comfortable at -8 °C in the long version, a mat for snow (R 5) and a stove that burns
    other fuel than gas at -20 °C."""
    ask = {"tents": lambda p: p["raw"]["persons"] == 2 and int(p["specs"]["Groundsheet water column"].split()[0]) >= 5000,
           "sleeping-bags": lambda p: p["raw"]["comfort"] <= -8, "sleeping-mats": lambda p: p["raw"]["r"] >= 5,
           "stoves": lambda p: p["raw"]["fuel"] == "multi-fuel"}
    price = lambda p: p["variants"][2][3] if p["category"] == "sleeping-bags" else p["price"]
    return [min(((p, price(p)) for p in CATALOGUE if p["category"] == c and p["stock"] == "in stock" and rule(p)), key=lambda x: x[1])
            for c, rule in ask.items()]


def table(rows) -> str:
    cell = lambda v: eur(v) if isinstance(v, float) else str(v)
    head, *body = [[cell(c) for c in row] for row in rows]
    return "\n".join("| " + " | ".join(row) + " |" for row in [head, ["---"] * len(head), *body])


BLURB = {
    "tent": ["Pitches in a few minutes, inner and outer together.", "A tunnel tent with room for your packs.",
             "Free-standing, for rocky ground.", "Holds firm on an exposed ridge."],
    "sleeping bag": ["A mummy shape with a warm collar.", "Cut wide at the knees for side sleepers.", "Packs down small."],
    "stove": ["Stable legs that fold flat.", "Simmers as well as it boils.", "Few parts, easy to clean in the field."],
    "headlamp": ["Large switch, easy with gloves.", "Red light for reading maps.", "Tilts in five steps."],
    "backpack": ["A ventilated back and wide hip fins.", "Opens at the front like a suitcase.", "Loops for poles and an ice axe."],
    "power bank": ["Charges a phone and a lamp at once.", "A rubber shell for rough use.", "Shows its charge in per cent."],
    "sleeping mat": ["Quiet when you turn over.", "Blows up in twelve breaths.", "A grippy surface keeps your bag in place."],
    "pan": ["Folding handles with silicone.", "The lid is also a strainer.", "Marks for half a litre inside."],
}


def _product_page(p, r) -> dict:
    lines = [f"[Home]({BASE}) > [{p['category'].replace('-', ' ').capitalize()}]({BASE}/{p['category']}) > {p['name']}", "",
             f"{p['name']}: {p['kind']} by [{p['brand']}]({BASE}/brands/{slug(p['brand'])}). {r.choice(BLURB[p['kind']])}", "",
             f"Price: {'from ' if p.get('variants') and p['category'] != 'backpacks' else ''}{eur(p['price'])}  ",
             f"Article number: {p['number']}  ", f"Delivery: {p['stock']}", ""]
    if p["bulky"]:
        lines += [f"This is a bulky article: [a surcharge applies]({BASE}/help/delivery).", ""]
    if p is REVISED_TENT:
        lines += [f"This tent was revised in 2025: the poles and sleeves are different. See [spare poles]({BASE}/help/spare-poles)"
                  " before you order parts.", ""]
    lines += ["## Specifications", "", table([["", ""], *([k, str(v)] for k, v in p["specs"].items())])]
    if p.get("variants"):
        lines += ["", "## Versions", "", table(p["variants"])]
    others = r.sample([q for q in CATALOGUE if q["category"] == p["category"] and q is not p], 3)
    lines += ["", "## Customers also looked at", "", *(f"- [{q['name']}]({product_url(q)}), {eur(q['price'])}" for q in others)]
    return {"url": product_url(p), "title": f"{p['name']} | {SITE['title']}", "text": "\n".join(lines)}


def _listing(category) -> list[dict]:
    items, out, size = sorted((p for p in CATALOGUE if p["category"] == category), key=lambda p: p["name"]), [], 12
    name = category.replace("-", " ").capitalize()
    pages = -(-len(items) // size)
    url = lambda n: f"{BASE}/{category}" + (f"/page-{n}" if n > 1 else "")
    for n in range(1, pages + 1):
        nav = [f"[Previous page]({url(n - 1)})"] * (n > 1) + [f"[Next page]({url(n + 1)})"] * (n < pages)
        text = [f"{name}: {len(items)} products, page {n} of {pages}, by name.", "",
                *(f"- [{p['name']}]({product_url(p)}), {eur(p['price'])}, {p['stock']}" for p in items[(n - 1) * size:n * size]),
                "", " | ".join(nav)]
        out.append({"url": url(n), "title": f"{name}, page {n} | {SITE['title']}", "text": "\n".join(text)})
    return out


def _help() -> list[dict]:
    zips = "\n".join(f"- {b}: {n} year{'s' if n > 1 else ''} on zips" for b, n in ZIP_WARRANTY.items())
    return [
        ("help/delivery", "Delivery costs and times", f"""What delivery costs depends on the country and the value of the goods after discounts.

{table([["Country", "Standard delivery", "Free from", "Surcharge per bulky article"], *([c, a, f"€ {b}", d] for c, (a, b, d) in DELIVERY.items())])}

The surcharge for a bulky article is always charged, also when standard delivery is free, and for every bulky article in the order. Tents for 4 persons or more and backpacks of 65 litres or more are bulky; the product page says so too.

Articles in stock leave our warehouse within one working day."""),
        ("help/returns", "Returns", f"""These rules hold for orders placed from 1 April 2026.

You can return an unused article within {RETURN_DAYS} days after you received it. Members of the [Fjelltorp Club]({BASE}/help/club) have {RETURN_DAYS_CLUB} days. We refund the price and the standard delivery costs, not the surcharge for bulky articles.

Sleeping bags and mats must be in their closed packaging. An opened one can be exchanged, not refunded."""),
        ("help/club", "Fjelltorp Club", f"""Membership is free. Members get {CLUB_DISCOUNT:.0%} off every article at its normal price, and [more time to return]({BASE}/help/returns).

The club discount is not combined with a voucher: at the checkout the larger of the two counts."""),
        ("help/warranty", "Warranty by brand", f"""The warranty covers faults in material and making. It starts on the day of purchase.

{table([["Brand", "Warranty"], *([b, f"{n} years"] for b, n in BRANDS.items())])}

Zips wear, so some brands set a shorter term for them:

{zips}

For the other brands the normal term holds for zips as well."""),
        ("help/batteries-on-planes", "Power banks and batteries on a plane", f"""Airlines allow a power bank in hand luggage only, and without asking up to {PLANE_WH} Wh. Above that you need the airline's permission.

Makers state the capacity in mAh. To get Wh, multiply the mAh by the voltage of the cells and divide by 1,000. The cells in all power banks we sell are {CELL_V} V, so 10,000 mAh is {10000 * CELL_V / 1000:.0f} Wh."""),
        ("help/spare-poles", "Spare poles for tents", f"""Measure your old pole if you are not sure which set you need.

{table([["Tent", "Year made", "Pole set"], *([p["name"], *row] for p in [REVISED_TENT] for row in (("2024 and before", POLES["until 2024"]), ("2025 and after", POLES["from 2025"]))), *([p["name"], "all", f"SP-{3100 + 17 * i}"] for i, p in enumerate(q for q in CATALOGUE if q["category"] == "tents" and q is not REVISED_TENT))])}

The year is on the label inside the door. A set costs € 39.95."""),
        ("help/discontinued", "Articles we no longer sell", f"""{table([["Article", "Last sold", "Replaced by"],
            ["Brennholt Glød Gas", "2024", "no replacement"], [GONE_LAMP, "2025", f"[{NEW_LAMP['name']}]({product_url(NEW_LAMP)})"],
            ["Cairnwick Utsyn 3", "2025", "no replacement"], ["Dovrelund Varme Mat", "2026", "no replacement"]])}"""),
        ("help/contact", "Contact", "Our customer service answers on working days from 9:00 to 17:00. The shop in Torpvika is open on Saturdays from 10:00 to 16:00 and closed in January."),
    ]


def _articles() -> list[dict]:
    return [
        ("blog/2025-returns-made-easy", "Returns made easy", f"""Posted on 12 May 2025

Not sure about the size? Order two and send one back. You have {OLD_RETURN_DAYS} days to return an unused article, and as a member of the Fjelltorp Club even {OLD_RETURN_DAYS_CLUB} days. Put the form in the box and drop it at a parcel point."""),
        ("blog/2025-christmas-delivery", "Free delivery in December", """Posted on 1 December 2025

All of December we send every order free of charge to every country, bulky articles too. The offer ends on 31 December 2025."""),
        ("blog/choosing-a-sleeping-mat", "Choosing a sleeping mat: what the R-value says", """Posted on 3 February 2026

The R-value says how well a mat keeps the cold of the ground away. For summer 2 is enough, for spring and autumn look for 3 to 4, and on snow you want 5 or more. R-values add up: two mats of 2 make 4."""),
        ("blog/choosing-a-sleeping-bag", "Comfort or limit? Temperatures of sleeping bags", """Posted on 20 February 2026

The comfort temperature is the one to buy by: a cold sleeper still sleeps well at it. At the limit temperature a warm sleeper just manages, curled up. Choose the long version when you are taller than the length it is made for; it weighs more."""),
        ("blog/water-column", "How waterproof is a tent?", """Posted on 9 March 2026

The water column says how much pressure the fabric takes. Kneeling on wet ground presses harder than rain, so the groundsheet needs more than the flysheet: we advise 5,000 mm or more for the ground."""),
        ("blog/multi-fuel-in-winter", "Why a multi-fuel stove in winter", """Posted on 14 October 2026

Gas loses pressure in the cold. A multi-fuel stove burns petrol, diesel and paraffin too, and works at -20 °C. It needs more care: clean the jet after every trip."""),
        ("blog/water-protection-of-lamps", "IPX4 or IPX8?", """Posted on 2 November 2026

IPX4 stands splashing water, IPX6 a strong jet, IPX7 half an hour at one metre depth, and IPX8 longer and deeper. For rain IPX4 will do."""),
    ]


def pages() -> list[dict]:
    r = random.Random(SEED + 1)
    categories = list(dict.fromkeys(p["category"] for p in CATALOGUE))
    out = [{"url": BASE, "title": f"{SITE['title']}: camping and hiking gear", "text": "\n".join(
        ["Gear for people who sleep outside.", "", "## Categories", "",
         *(f"- [{c.replace('-', ' ').capitalize()}]({BASE}/{c})" for c in categories), "", "## Brands", "",
         *(f"- [{b}]({BASE}/brands/{slug(b)})" for b in BRANDS), "", "## Help", "",
         *(f"- [{t}]({BASE}/{u})" for u, t, _ in _help()), "", "## From our blog", "",
         *(f"- [{t}]({BASE}/{u})" for u, t, _ in _articles())])}]
    for c in categories:
        out += _listing(c)
    for b in BRANDS:
        mine = sorted((p for p in CATALOGUE if p["brand"] == b), key=lambda p: (p["category"], p["name"]))
        out.append({"url": f"{BASE}/brands/{slug(b)}", "title": f"{b} | {SITE['title']}", "text": "\n".join(
            [f"Everything we sell of {b}: {len(mine)} products. [Warranty]({BASE}/help/warranty)", "",
             *(f"- [{p['name']}]({product_url(p)}), {p['kind']}, {eur(p['price'])}" for p in mine)])})
    out += [_product_page(p, r) for p in CATALOGUE]
    out += [{"url": f"{BASE}/{u}", "title": f"{t} | {SITE['title']}", "text": text} for u, t, text in [*_help(), *_articles()]]
    return out
