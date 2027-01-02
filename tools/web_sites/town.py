"""The website of an invented Flemish town, in Dutch: rules, rates and opening hours, with news that changes some of them.
The facts are constants; tests/test_web_sites.py works the answers out of them."""
from datetime import date, timedelta

SITE = {"title": "Gemeente Wilderbeke", "url": "https://www.wilderbeke.example", "date": date(2027, 1, 1),
        "license": "Written for evalkit. The town is invented.",
        "about": "The website of an invented Flemish town, in Dutch: waste, parking, library, pool and news."}
BASE = SITE["url"]

PARK_HOURS = {"maandag": "gesloten", "dinsdag": "9 - 17 uur", "woensdag": "9 - 17 uur", "donderdag": "12 - 19 uur",
              "vrijdag": "9 - 17 uur", "zaterdag": "9 - 16 uur", "zondag": "gesloten"}
PARK_WINTER_SATURDAY = ("10", "14")     # January and February 2027, says a news item
RUBBLE_FREE, RUBBLE_RATE = 1.0, 28.50   # m³ a year per household, then EUR per m³ begun or not
WOOD_RATE = 9.00
PERMITS = {"A": (30, 180), "B": (15, 95), "C": (0, 40)}   # EUR a year: first and second car of a household
GROUND_2026 = {"A": 1.50, "B": 1.00, "C": 0.60}   # EUR per m² and day for what stands on public ground, as the page still says
GROUND = {"A": 1.80, "B": 1.20, "C": 0.75}        # from 1 January 2027, says a news item
GROUND_FREE_DAYS, GROUND_FILE = 3, 25.00          # first days free; EUR per request
STREETS = {"Molenstraat": ("B", "vrijdag"), "Kapelleberg": ("C", "dinsdag"), "Stationsplein": ("A", "maandag"),
           "Vlasmarkt": ("A", "maandag"), "Oude Leiweg": ("C", "donderdag"), "Begijnhof": ("A", "woensdag"),
           "Kouterdreef": ("B", "dinsdag"), "Sint-Annalaan": ("B", "vrijdag"), "Ververijstraat": ("B", "woensdag"),
           "Hoge Akker": ("C", "donderdag")}
DAYS = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
MONTHS = "januari februari maart april mei juni juli augustus september oktober november december".split()
MOVED = {date(2027, 1, 1): date(2027, 1, 4), date(2027, 3, 29): date(2027, 4, 3), date(2027, 5, 6): date(2027, 5, 8)}
PMD_START = date(2026, 12, 28)   # the Monday of a week with PMD; then every second week
POOL_SWIM, POOL_SWIM_TOWN, POOL_TEN_TOWN = 6.00, 4.20, 36.00


def spoken(d: date) -> str:
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {d.year}"


def pmd_days(street: str, until=date(2027, 6, 30)) -> list[date]:
    """The days the blue bag is collected in a street, holidays moved."""
    day, out = PMD_START + timedelta(days=DAYS.index(STREETS[street][1])), []
    while day <= until:
        out.append(MOVED.get(day, day))
        day += timedelta(days=14)
    return out


def ground_cost(street: str, m2: int, first: date, last: date) -> float:
    """What something on public ground costs in 2027, the day it comes and the day it goes included."""
    days = (last - first).days + 1
    return round(GROUND_FILE + max(0, days - GROUND_FREE_DAYS) * m2 * GROUND[STREETS[street][0]], 2)


def table(rows) -> str:
    head, *body = [[str(c) for c in row] for row in rows]
    return "\n".join("| " + " | ".join(row) + " |" for row in [head, ["---"] * len(head), *body])


euro = lambda x: f"€ {x:.2f}".replace(".", ",")


def pages() -> list[dict]:
    p = lambda path, title, text: {"url": f"{BASE}/{path}".rstrip("/"), "title": f"{title} | {SITE['title']}", "text": text}
    news = [
        ("nieuws/winteruren-recyclagepark", "Winteruren voor het recyclagepark", f"""Gepubliceerd op 14 december 2026

In januari en februari 2027 is het recyclagepark op zaterdag open van {PARK_WINTER_SATURDAY[0]} tot {PARK_WINTER_SATURDAY[1]} uur. Op de andere dagen verandert er niets. Vanaf maart gelden weer de [gewone uren]({BASE}/afval/recyclagepark)."""),
        ("nieuws/ophaling-feestdagen-2027", "Afvalophaling op feestdagen in 2027", f"""Gepubliceerd op 7 december 2026

Op een feestdag halen we geen afval op. De ophaling schuift dan op:

{table([["Gewone dag", "Nieuwe dag"], *([spoken(a), spoken(b)] for a, b in MOVED.items())])}"""),
        ("nieuws/winteruren-2025", "Recyclagepark: uren in januari 2026", """Gepubliceerd op 12 december 2025

In januari 2026 sluit het recyclagepark op zaterdag om 15 uur. Vanaf februari 2026 gelden de gewone uren."""),
        ("nieuws/nieuwe-tarieven-parkeren", "Bewonerskaart wordt goedkoper in zone C", f"""Gepubliceerd op 30 november 2026

De gemeenteraad keurde de nieuwe tarieven voor 2027 goed. De eerste bewonerskaart in zone C wordt gratis. Alle tarieven staan op de pagina [parkeren voor bewoners]({BASE}/mobiliteit/bewonerskaart)."""),
        ("nieuws/gemeenteraad-december-2026", "Wat besliste de gemeenteraad in december?", f"""Gepubliceerd op 16 december 2026

- De retributie voor de inname van het openbaar domein wordt vanaf 1 januari 2027 aangepast: {euro(GROUND["A"])} per m² en per dag in zone A, {euro(GROUND["B"])} in zone B en {euro(GROUND["C"])} in zone C. De andere voorwaarden blijven dezelfde.
- De Oude Leiweg krijgt in het najaar nieuwe riolering.
- De subsidie voor jeugdverenigingen stijgt met 3 procent."""),
        ("nieuws/zwembad-dicht", "Zwembad De Lede dicht voor onderhoud", """Gepubliceerd op 18 december 2026

Het zwembad is gesloten van maandag 4 januari tot en met zondag 17 januari 2027. Tienbeurtenkaarten die in die periode vervallen, blijven een maand langer geldig."""),
        ("nieuws/boekenverkoop", "Boekenverkoop in de bibliotheek", """Gepubliceerd op 2 november 2026

Op zaterdag 21 november verkoopt de bibliotheek afgevoerde boeken voor 1 euro per stuk."""),
    ]
    out = [
        p("", "Welkom", "\n".join(["Welkom op de website van Wilderbeke, een gemeente met 11.480 inwoners.", "", "## Diensten", "",
          f"- [Recyclagepark]({BASE}/afval/recyclagepark)", f"- [Tarieven recyclagepark]({BASE}/afval/tarieven)", f"- [Ophaalkalender]({BASE}/afval/ophaalkalender)",
          f"- [Parkeren voor bewoners]({BASE}/mobiliteit/bewonerskaart)", f"- [Parkeerzones per straat]({BASE}/mobiliteit/parkeerzones)",
          f"- [Inname van het openbaar domein]({BASE}/wonen/openbaar-domein)", f"- [Bibliotheek]({BASE}/vrije-tijd/bibliotheek)", f"- [Zwembad De Lede]({BASE}/vrije-tijd/zwembad)", "", "## Nieuws", "",
          *(f"- [{t}]({BASE}/{u})" for u, t, _ in news)])),
        p("afval/recyclagepark", "Recyclagepark", f"""Het recyclagepark ligt aan de Steenovenkaai 12. Breng je identiteitskaart mee.

{table([["Dag", "Open"], *PARK_HOURS.items()])}

De laatste bezoekers mogen een kwartier voor sluitingstijd binnen. Tijdelijke wijzigingen staan bij het [nieuws]({BASE}). Zie ook de [tarieven]({BASE}/afval/tarieven)."""),
        p("afval/tarieven", "Tarieven recyclagepark", f"""Papier, glas, metaal, elektro en snoeihout zijn gratis. Voor andere soorten betaal je:

{table([["Soort", "Tarief per m³", "Gratis per gezin en per jaar"], ["Steenpuin", euro(RUBBLE_RATE), "1 m³"], ["Behandeld hout", euro(WOOD_RATE), "niets"], ["Grofvuil", "€ 22,00", "niets"], ["Gips en cellenbeton", "€ 31,00", "niets"]])}

We rekenen per halve m³. De gratis hoeveelheid geldt voor het kalenderjaar en gaat niet mee naar het volgende."""),
        p("afval/ophaalkalender", "Ophaalkalender", f"""Restafval en gft halen we elke week op, de blauwe zak (pmd) om de twee weken, op de vaste dag van je straat. De eerste week met pmd is de week van {spoken(PMD_START)}.

{table([["Straat", "Vaste dag"], *([s, d] for s, (_, d) in STREETS.items())])}

Valt de dag op een feestdag, dan verschuift de ophaling: zie het [nieuws over feestdagen]({BASE}/nieuws/ophaling-feestdagen-2027). Zet de zakken buiten voor 7 uur."""),
        p("mobiliteit/bewonerskaart", "Parkeren voor bewoners", f"""Met een bewonerskaart parkeer je zonder schijf in je eigen zone. Een gezin krijgt ten hoogste twee kaarten. De kaart is een jaar geldig.

{table([["Zone", "Eerste wagen", "Tweede wagen"], *([z, euro(a) if a else "gratis", euro(b)] for z, (a, b) in PERMITS.items())])}

Weet je niet in welke zone je woont? Kijk bij de [parkeerzones per straat]({BASE}/mobiliteit/parkeerzones). Wie een elektrische wagen heeft, betaalt voor de tweede kaart de helft."""),
        p("mobiliteit/parkeerzones", "Parkeerzones per straat", table([["Straat", "Zone"], *([s, z] for s, (z, _) in sorted(STREETS.items()))])),
        p("wonen/openbaar-domein", "Inname van het openbaar domein", f"""Plaats je bij werken iets op de stoep of de rijweg, zoals een stelling, een kraan of een bak voor afbraakafval? Dan heb je een vergunning nodig. Vraag ze tien dagen vooraf aan.

Je betaalt {euro(GROUND_FILE)} dossierkosten per aanvraag en daarbij een retributie per m² en per dag:

{table([["Zone", "Per m² en per dag (2026)"], *([z, euro(x)] for z, x in GROUND_2026.items())])}

De zones zijn die van het [parkeren]({BASE}/mobiliteit/parkeerzones). De eerste {GROUND_FREE_DAYS} dagen zijn vrij van retributie. De dag waarop je plaatst en de dag waarop je weghaalt tellen mee."""),
        p("vrije-tijd/bibliotheek", "Bibliotheek", """De bibliotheek is open van dinsdag tot vrijdag van 13 tot 18 uur en op zaterdag van 9.30 tot 12.30 uur. Je leent 15 stuks voor drie weken. Verlengen kan twee keer, als niemand anders het boek gevraagd heeft. Te laat kost 10 cent per stuk en per week."""),
        p("vrije-tijd/zwembad", "Zwembad De Lede", f"""{table([["Kaartje", "Inwoner", "Niet-inwoner"], ["Een beurt", euro(POOL_SWIM_TOWN), euro(POOL_SWIM)], ["Tien beurten", euro(POOL_TEN_TOWN), "€ 54,00"], ["Kind tot 5 jaar", "gratis", "gratis"]])}

Banenzwemmen kan elke werkdag van 7 tot 8.30 uur. Kinderen tot 8 jaar zwemmen samen met een volwassene."""),
    ]
    return out + [p(*n) for n in news]
