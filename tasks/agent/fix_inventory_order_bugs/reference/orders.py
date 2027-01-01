from dataclasses import dataclass
from decimal import Decimal
from pricing import line_total, tax
from stock import OutOfStock

@dataclass
class Order:
    lines: list
    subtotal: Decimal
    tax: Decimal
    total: Decimal

def place_order(stock, lines, tax_rate):
    """lines: list of (sku, unit_price, qty, discount_pct). Reserves everything or nothing."""
    done = []
    try:
        for sku, price, qty, disc in lines:
            stock.reserve(sku, qty)
            done.append((sku, qty))
    except Exception:
        for sku, qty in done:
            stock.release(sku, qty)
        raise
    subtotal = sum((line_total(p, q, d) for _, p, q, d in lines), Decimal("0"))
    t = tax(subtotal, tax_rate)
    return Order(lines, subtotal, t, subtotal + t)

def fulfil(stock, order):
    for sku, _, qty, _ in order.lines:
        stock.commit(sku, qty)

def cancel(stock, order):
    for sku, _, qty, _ in order.lines:
        stock.release(sku, qty)
