class OutOfStock(Exception):
    pass

class Stock:
    def __init__(self, levels):
        self.levels = dict(levels)
        self.reserved = {}

    def available(self, sku):
        return self.levels.get(sku, 0) - self.reserved.get(sku, 0)

    def reserve(self, sku, qty):
        if qty <= 0:
            raise ValueError("qty must be positive")
        if self.available(sku) < qty:
            raise OutOfStock(sku)
        self.reserved[sku] = self.reserved.get(sku, 0) + qty

    def release(self, sku, qty):
        self.reserved[sku] -= qty

    def commit(self, sku, qty):
        """Ship reserved goods: they leave both the reservation and the stock level."""
        self.reserved[sku] -= qty
        self.levels[sku] -= qty
