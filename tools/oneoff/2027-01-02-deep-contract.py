"""Writes tasks/long_context/contract_recall_and_quotes: a contract of 5,000 clauses (about 130k tokens) and its answers.

Every fact is stated once, apart from the changes the questions are about. The goods and insurance clauses come in
families that differ in a few words, so a quote from memory of the pattern is wrong. tests/test_deep_contract.py works
the answers out again from prompt.md alone."""
import itertools
import random
from pathlib import Path

CLAUSES = 5000
TOWNS = ["Ardel", "Brenna", "Harlow", "Ibsley", "Kettering", "Maren", "Orsk", "Quorn", "Sallow", "Tolland", "Vossen", "Wexcombe"]
REGIONS = ["Ardis", "Belmar", "Corvane", "Dunmere", "Ethel", "Farrow", "Gildan", "Tavi"]
GOODS = ["chilled", "corrosive", "flammable", "fragile", "frozen", "medical", "oversized", "perishable", "radioactive", "secondhand"]
CARGO = ["carpets", "clocks", "glassware", "instruments", "lamps", "mirrors", "paintings", "porcelain", "tiles", "wine"]
ROLES = ["clerk", "foreman", "inspector", "porter", "steward", "surveyor", "warden"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
SYMBOLS = "ACDEFGHJKLMNPQRTUVWXY34679"   # none that looks like another

rng = random.Random(20270102)


def goods(kind, town):
    first, second = rng.sample(ROLES, 2)
    return (f"{kind.capitalize()} goods that reach the {town} depot after {rng.randint(13, 20)}:{rng.choice(['10', '20', '40', '50'])} are"
            f" {rng.choice(['weighed', 'counted', 'inspected', 'photographed'])} by the {first},"
            f" {rng.choice(['logged', 'recorded', 'registered', 'reported'])} within {rng.randint(2, 19)}"
            f" {rng.choice(['hours', 'days', 'working days'])} and"
            f" {rng.choice(['kept', 'held', 'stored', 'locked'])} in bay {rng.randint(2, 60)} until the {second}"
            f" {rng.choice(['signs', 'stamps', 'checks', 'countersigns'])} the {rng.choice(['release', 'waybill', 'receipt', 'permit'])}.")


def insurance(cargo, a, b):
    return (f"The insurer pays at most {rng.randint(21, 989) * 100} euros for {cargo} {rng.choice(['lost', 'damaged', 'stolen', 'delayed'])}"
            f" between {a} and {b}, {rng.choice(['provided that', 'on condition that', 'but only if'])} the {rng.choice(ROLES)}"
            f" {rng.choice(['reports', 'proves', 'documents', 'confirms'])} the loss within {rng.randint(2, 29)} days.")


def code():
    return "-".join("".join(rng.sample(SYMBOLS, 4)) for _ in range(4))


def main():
    fixed = {}   # position -> clause: what the questions ask about, at the depth it needs
    at = lambda share: int(share * CLAUSES)

    item, vendor = "K-7716", "V-8141"                 # IDs the filler does not use
    goods_text = {(k, t): goods(k, t) for k in GOODS for t in TOWNS}
    codes = {(m, t): code() for m in MONTHS for t in TOWNS}
    region = {t: REGIONS[i % len(REGIONS)] for i, t in enumerate(rng.sample(TOWNS, len(TOWNS)))}
    insured = {}
    for cargo, a, b in rng.sample([(c, a, b) for c in CARGO for a, b in itertools.permutations(TOWNS, 2)], 420):
        insured[cargo, a, b] = insurance(cargo, a, b)
    asked_insurance = next(k for k in insured if k[0] == "porcelain")

    fixed[at(.031)] = goods_text.pop(("medical", "Quorn"))                            # 1
    fixed[at(.502)] = goods_text.pop(("flammable", "Tolland"))                        # 2
    fixed[at(.297)] = f"The access code of the Vossen depot for March is {codes.pop(('March', 'Vossen'))}."   # 3
    fixed[at(.118)] = goods_text.pop(("frozen", "Harlow"))                            # 4
    fixed[at(.823)] = f"Amendment: clause C{at(.118):04d} is replaced by this text: {goods('frozen', 'Harlow')}"
    fixed[at(.084)] = f"The Maren depot stores 643 units of item {item}."             # 5
    fixed[at(.467)] = f"Transfer: 178 units of item {item} were moved from the Maren depot to the Ibsley depot."
    fixed[at(.912)] = f"Delivery: 259 more units of item {item} were added to the stock of the Maren depot."
    fixed[at(.884)] = f"Item K-7729 is supplied by vendor {vendor}."                  # 6
    fixed[at(.223)] = f"Vendor {vendor} is based in Wexcombe."
    fixed[at(.611)] = f"The town of Wexcombe lies in region {region.pop('Wexcombe')}."
    fixed[at(.182)] = "The monthly quota for region Farrow district 97 is 71 units."  # 7
    fixed[at(.393)] = "Amendment: the monthly quota for region Farrow district 97 is changed to 46 units."
    fixed[at(.664)] = "Amendment: the monthly quota for region Farrow district 97 is changed to 83 units."
    fixed[at(.958)] = (f"Amendment: clause C{at(.664):04d} is revoked, and the quota that applied just before it"
                       " applies again.")
    fixed[at(.743)] = insured.pop(asked_insurance)                                    # 8

    filler = [*goods_text.values(), *insured.values(), *(f"The town of {t} lies in region {r}." for t, r in region.items()),
              *(f"The access code of the {t} depot for {m} is {c}." for (m, t), c in codes.items())]
    filler += [f"Vendor V-{v} is based in {rng.choice(TOWNS)}." for v in rng.sample(range(200, 1000), 700)]
    filler += [f"The monthly quota for region {r} district {d} is {rng.randint(5, 95)} units."
               for r, d in rng.sample([(r, d) for r in REGIONS for d in range(1, 90)], 640)]
    filler += [f"Item K-{k} is supplied by vendor V-{rng.randint(200, 999)}." for k in rng.sample(range(1000, 6000), 1900)]
    left = CLAUSES - len(fixed) - len(filler)
    filler += [f"The {t} depot stores {rng.randint(100, 900)} units of item K-{k}."
               for t, k in rng.sample([(t, k) for t in TOWNS for k in range(1000, 6000)], left)]
    rng.shuffle(filler)
    rest = iter(filler)
    lines = [f"C{i:04d}: {fixed.get(i) or next(rest)}" for i in range(CLAUSES)]

    cargo, a, b = asked_insurance
    prompt = f"""Read the contract below and answer from it alone. Each line is one clause, labelled C0000 onward. Later clauses that change, replace or revoke something take precedence.

{chr(10).join(lines)}

Questions:
1. What does clause C{at(.031):04d} say?
2. What does the clause on flammable goods that reach the Tolland depot say?
3. What is the access code of the Vossen depot for March?
4. What does the rule on frozen goods that reach the Harlow depot say, as it applies now?
5. How many units of item {item} does the Maren depot hold, after every transfer and delivery?
6. In which region lies the town where the vendor of item K-7729 is based?
7. What is the monthly quota for region Farrow district 97, as it applies now?
8. What is the label of the clause that says what the insurer pays for {cargo} between {a} and {b}?

Questions 1, 2 and 4 ask for the exact text: copy it word for word on one line, without the clause's label and without anything around it. End your reply with exactly eight lines, using digits for numbers and only the code, the name or the label for the others:
""" + "\n".join(f"ANSWER{n}: <value>" for n in range(1, 9)) + "\n"

    answers = {1: fixed[at(.031)], 2: fixed[at(.502)], 3: fixed[at(.297)].split()[-1].rstrip("."),
               4: fixed[at(.823)].split("this text: ")[1], 5: str(643 - 178 + 259),
               6: fixed[at(.611)].split()[-1].rstrip("."), 7: "46", 8: f"C{at(.743):04d}"}
    folder = Path(__file__).resolve().parents[2] / "tasks/long_context/contract_recall_and_quotes"
    folder.mkdir(exist_ok=True)
    (folder / "prompt.md").write_text(prompt)
    (folder / "answers.yaml").write_text("# What each ANSWERn line must say; units, markdown and capitals do not matter.\n"
                                         + "".join(f'{n}: "{v}"\n' for n, v in answers.items()))
    print(len(prompt), "characters,", len(fixed), "clauses the questions are about;", left, "stock clauses")


if __name__ == "__main__":
    main()
