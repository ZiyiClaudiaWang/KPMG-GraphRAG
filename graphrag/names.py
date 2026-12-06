"""Name cleanup for the use-case tools: one display name per real entity.

Step 9c keeps one Organization per spelling, and the M&A tool reads raw model
mentions. Both need variants merged and junk dropped before counting.
Edit the maps here; nothing needs reloading.
"""

from __future__ import annotations

import re

_LEGAL = re.compile(
    r"(,?\s+(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|l\.p|lp|plc|"
    r"ag|se|gmbh|n\.v|s\.a|holdings?|group)\.?)+$", re.I)
_PAREN = re.compile(r"\s*\([^)]*\)")
_LEAD = re.compile(r"^((the|our|an?)\s+)?(acquisition of\s+)?", re.I)
_TAIL = re.compile(r"\s+(business(es)?|label|disposal group|transaction)$", re.I)


def display(name: str) -> str:
    """Readable name: no brackets, leading article, 'acquisition' or legal suffix."""
    s = _PAREN.sub("", name or "").replace("’", "'").replace("“", "").replace("”", "")
    s = re.sub(r"\s+acquisition$", "", _LEAD.sub("", s.strip(" .\"")), flags=re.I)
    return re.sub(r"\s+", " ", _LEGAL.sub("", s)).strip(" .,\"'")


def key(name: str) -> str:
    """Lower-case comparison key, so spelling variants of one name collide."""
    s = re.sub(r"^(united states|us)\s+", "u.s. ", display(name), flags=re.I)
    return re.sub(r"\s+", " ", _TAIL.sub("", s)).strip(" .,").lower()


def _invert(groups: dict[str, list[str]]) -> dict[str, str]:
    out = {}
    for canonical, variants in groups.items():
        for name in [canonical, *variants]:
            out[key(name)] = canonical
    return out


# Organizations and Companies named in filings (use case 3).
ORG_ALIASES = _invert({
    "U.S. government": ["U.S. federal government", "U.S. federal and state governments"],
    "China": ["Chinese government"],
    "S&P": ["Standard & Poor's Ratings Services", "S&P Global Ratings"],
    "U.S. Department of Justice": [],
    "U.S. Department of Commerce": [],
    "U.S. Environmental Protection Agency": [],
    "U.S. Supreme Court": [],
    "Federal Trade Commission": ["U.S. Federal Trade Commission"],
    "BIS": ["U.S. Bureau of Industry and Security",
            "Commerce Department's Bureau of Industry and Security",
            "Bureau of Industry and Security (\"BIS\") of the U.S. Department of Commerce"],
    "OFAC": ["Office of Foreign Asset Control of the U.S. Department of the Treasury",
             "Treasury Department's Office of Foreign Assets Control",
             "U.S. Department of the Treasury's Office of Foreign Assets Control"],
    "U.S. Department of the Treasury": ["U.S. Treasury"],
    "HHS": ["Department of Health and Human Services", "U.S. Department of HHS"],
    "HHS OIG": ["Office of the Inspector General of the Department of Health and Human Services",
                "Health and Human Services Office of the Inspector General"],
    "CMS": ["Centers for Medicare & Medicaid Services"],
    "CDC": ["Centers for Disease Control and Prevention", "U.S. Centers for Disease Control"],
    "CAC": ["China's Cyberspace Administration"],
    "IRS": ["United States Internal Revenue Service"],
    "Court of Justice of the EU": ["Court of Justice of the European Union", "European Court of Justice"],
    "U.S. International Trade Commission": [],
    "Delaware Court of Chancery": ["Court of Chancery of the State of Delaware"],
    "Samsung": ["Samsung Electronics"],
    "SK hynix": [],
    "Yangtze Memory Technologies": ["YMTC"],
    "Spot": ["Spot by NetApp"],
    "Gearbox": ["Gearbox Entertainment"],
    "Curtis Instruments": ["Curtis"],
    "Rx Savings Solutions": ["RxSS"],
    "Rexall": ["Rexall Health"],
    "HCA": ["HCA Healthcare"],
    "Twitter": ["X, formerly known as Twitter"],
})

# "X" is a misresolution (5 companies, roles other/location). Bio and
# education mentions are people's careers, not company relationships.
ORG_DROP = {key(n) for n in ["X"]}
ORG_DROP_PATTERN = re.compile(r"\b(university|college|school|institute of technology)\b", re.I)


COURT = re.compile(r"\b(court|tribunal|circuit|judge|district of)\b", re.I)


def org(name: str) -> str | None:
    """Display name for an organization, or None to drop it."""
    k = key(name)
    if not k or k in ORG_DROP or ORG_DROP_PATTERN.search(name):
        return None
    return ORG_ALIASES.get(k, display(name))


# M&A targets (use case 4): the same deal under several names.
DEAL_ALIASES = _invert({
    "Fikes / CEFCO": ["Fikes", "Fikes Wholesale", "CEFCO Convenience Stores", "CEFCO Stores",
                      "Group Petroleum Services"],
    "Rx Savings Solutions": ["RxSS"],
    "Filtration Group": ["FGC"],
    "Curtis Instruments": ["Curtis"],
    "Core Ventures": ["Community Oncology Revitalization Enterprise Ventures"],
    "Gearbox": ["Gearbox Entertainment", "Gearbox Entertainment Company",
                "acquisition of Gearbox in June 2024"],
    "LORD": ["Lord"],
    "Exotic Metals Forming": ["Exotic"],
    "Composites and fuel containment (CFC)": ["CFC", "composites and fuel containment"],
    "Renal Care Solutions": ["RCS"],
    "Spot": ["Spot by NetApp"],
    "Instaclustr": ["Instaclustr US Holding"],
    "Nuance": ["Nuance Communications"],
    "Activision Blizzard": [],
    "Zynga": [],
    "Rexall": ["Rexall Health"],
    "MGM": ["MGM Holdings"],
    "One Medical": ["1Life Healthcare"],
    "VIZIO": ["VIZIO Holding"],
    "Flipkart": ["Flipkart Private"],
    "PhonePe": ["PhonePe Private"],
    "EOFlow": ["EOFlow Co."],
    "Fitbit": [],
    "Wiz": [],
    "Meggitt": [],
    "Playdots": ["Playdots."],
    "Walgreens Boots Alliance JV": ["WBA", "Walgreens Boots Alliance",
                                    "German pharmaceutical wholesale joint venture"],
    "EU business": ["E.U."],
    "UK business": ["U.K."],
    "Sandisk": ["21.3 million shares of Sandisk common stock"],
})

# Not a deal target: share counts, cash-flow lines, or the buyer of a sale.
DEAL_DROP = {key(n) for n in [
    "acquisitions of companies, net of cash acquired", "patent assets", "Zynga share",
    "Flexera Software",
]}

# Executive bios: "held roles at SanDisk until it was acquired by Western Digital".
BIO = re.compile(r"\b(Mr|Ms|Mrs|Dr)\.\s|\b(he|she)\s+(served|held|was)\b|\bprior to joining\b|"
                 r"\b(served|held)\b[^.]*\broles?\b", re.I)


def deal(name: str) -> str | None:
    """Display name for an M&A target, or None to drop it."""
    k = key(name)
    if not k or k in DEAL_DROP:
        return None
    return DEAL_ALIASES.get(k, display(name))
