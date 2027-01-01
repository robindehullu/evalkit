from decimal import Decimal as D
from pricing import line_total, tax
assert line_total(D("9.99"), 3) == D("29.97")
assert line_total(D("10.00"), 1, 15) == D("8.50")
assert tax(D("10.05"), 10) == D("1.01")
print("visible tests passed")
