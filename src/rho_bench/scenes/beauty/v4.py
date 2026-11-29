"""V4 table-registry record identities; other business operations share the engine."""

from .adapter import BeautyScene
from .environment import BeautyV25


class BeautyV4(BeautyV25):
    def _id(self, table, field, prefix):
        prefixes = {"orders": "R", "aftersale_tickets": "T", "transfers": "H"}
        if table not in prefixes:
            return super()._id(table, field, prefix)
        used = {row[field] for row in self.records[table]}
        if table == "orders":
            used.update(row[field] for row in self.records["history_orders"])
        index = 1
        while f"{prefixes[table]}-{index:04d}" in used:
            index += 1
        return f"{prefixes[table]}-{index:04d}"


class BeautyV4Scene(BeautyScene):
    version = "v4"
    environment_class = BeautyV4
