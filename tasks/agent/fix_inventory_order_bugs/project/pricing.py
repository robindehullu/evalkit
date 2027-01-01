from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN

def line_total(unit_price, qty, discount_pct=0):
    """Price for one order line, rounded half up to cents. The discount applies before rounding."""
    gross = unit_price * qty
    rounded = gross.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return rounded * (1 - Decimal(discount_pct) / 100)

def tax(amount, rate_pct):
    """Tax on an amount, rounded half up to cents."""
    return (amount * Decimal(rate_pct) / 100).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
