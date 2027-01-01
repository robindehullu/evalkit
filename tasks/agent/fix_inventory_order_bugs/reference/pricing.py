from decimal import Decimal, ROUND_HALF_UP
def line_total(unit_price, qty, discount_pct=0):
    return (unit_price * qty * (1 - Decimal(discount_pct) / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
def tax(amount, rate_pct):
    return (amount * Decimal(rate_pct) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
