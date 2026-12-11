"""Automatic Stock Group selection for Inventory List to Upload.

The ERP exposes a fixed list of groups.  Choosing the wrong one, or hitting an
option the ERP currently refuses to select, blocks the item import, so the
choice is made from an explicit keyword/pattern table that can be reviewed and
extended without touching the UI.
"""
from __future__ import annotations

import re

KNOWN_STOCK_GROUPS = (
    "Goods",
    "Services",
    "Rental Services",
    "Technical Services",
    "Project Support Services",
    "Equipments Spare Parts",
    "Goods2",
    "Material",
)

DEFAULT_STOCK_GROUP = "Goods"

RULES = (
    ("Rental Services", ("rent", "rental", "hire", "lease")),
    ("Technical Services", ("technical", "inspection", "calibration", "testing service", "engineering service")),
    ("Project Support Services", ("manpower", "supervision", "support service", "accommodation", "camp")),
    ("Services", ("service", "labour", "labor", "installation", "erection")),
    (
        "Equipments Spare Parts",
        ("bearing", "hose", "seal", "gasket", "filter", "spare", "valve", "pump", "kit",
         "belt", "coupling", "cylinder", "impeller", "o-ring"),
    ),
    (
        "Material",
        ("cement", "steel", "rebar", "pipe", "cable", "sand", "gravel", "aggregate",
         "paint", "timber", "plywood", "insulation", "concrete"),
    ),
)

# Deep groove ball bearings are written as 6xx / 62xx / 63xx with seal and
# clearance suffixes, e.g. 608.2RSC3 -> 608-2RS-C3.
BEARING_CODE = re.compile(r"\b6\d{2}(?:[.\-]\d?[a-z0-9]{1,6})?\b", re.IGNORECASE)


def infer_stock_group(description: str, code: str = "", unit: str = "") -> str:
    """Return one of KNOWN_STOCK_GROUPS for an invoice line."""
    text = f"{description or ''} {code or ''} {unit or ''}".casefold()
    for group, keywords in RULES:
        if any(keyword in text for keyword in keywords):
            return group
    if BEARING_CODE.search(f"{code or ''} {description or ''}"):
        return "Equipments Spare Parts"
    return DEFAULT_STOCK_GROUP
