"""Name cleanup for the use-case tools: one display name per real entity.

Step 9c keeps one Organization per spelling, and the M&A tool reads raw model
mentions. Both need variants merged and junk dropped before counting.
Edit the maps here; nothing needs reloading.
"""

from __future__ import annotations

import re

_LEGAL = re.compile(
    r"(,?\s+(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|l\.p|lp|plc|"
    r"ag|se|gmbh|n\.v|s\.a|holdings?)\.?)+$", re.I)
_PAREN = re.compile(r"\s*\([^)]*\)")
_LEAD = re.compile(r"^((the|our|an?)\s+)?(acquisition of\s+)?", re.I)
_TAIL = re.compile(r"\s+(business(es| units?)?|label|disposal groups?|transaction|facility|operations)$", re.I)


def display(name: str) -> str:
    """Readable name: no brackets, leading article, 'acquisition' or legal suffix."""
    s = _PAREN.sub("", name or "").replace("’", "'").replace("“", "").replace("”", "")
    s = re.sub(r"\s+acquisition$", "", _LEAD.sub("", s.strip(" .\"")), flags=re.I)
    s = re.sub(r"\s*(&|\band)$", "", _LEGAL.sub("", s))  # "Festo AG & Co." -> "Festo"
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


# Pipeline companies, by ticker, as a reader would name them.
COMPANIES = {
    "AAPL": "Apple", "AMZN": "Amazon", "CASY": "Casey's", "GOOGL": "Alphabet", "MCK": "McKesson",
    "MDT": "Medtronic", "MSFT": "Microsoft", "MU": "Micron", "NKE": "Nike", "NTAP": "NetApp",
    "PH": "Parker-Hannifin", "TTWO": "Take-Two", "WDC": "Western Digital", "WMT": "Walmart",
    "INTC": "Intel", "CAH": "Cardinal Health",
}

# Organizations and Companies named in filings (use case 3).
ORG_ALIASES = _invert({
    "Microsoft": ["Microsoft Corporation and its affiliates"],
    "Micron": ["Micron Technology"],
    "Western Digital": [],
    "Amazon": ["Amazon.com"],
    "Walmart": [],
    "SEC": ["U.S. Securities and Exchange Commission"],
    "OECD": ["Organisation for Economic Co-operation and Development",
             "Organization for Economic Cooperation and Development Inclusive Framework on Base "
             "Erosion and Profit Shifting", "G20 Inclusive Framework on Base Erosion and Profit Shifting"],
    "CXMT": ["ChangXin Memory Technologies"],
    "Change Healthcare": ["Change", "Change Healthcare JV"],
    "ESRB": ["ESRB system"],
    "ZMC": ["ZMC Advisors", "ZelnickMedia"],
    "Fikes / CEFCO": ["Fikes", "CEFCO Convenience Stores"],
    "NMPA": ["China National Medical Product Administration"],
    "U.S. Tax Court": ["Tax Court Opinion"],
    "U.S. District Court for the District of Columbia": ["D.C. District Court"],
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
ORG_DROP = {key(n) for n in [
    "X", "U.K", "Netherlands", "U.S. federal income tax returns",
    "December 2021 U.S. FDA warning letter",
    "Agreements with the U.S. Environmental Protection Agency and certain states",
]}
ORG_DROP_PATTERN = re.compile(r"\b(university|college|school|institute of technology)\b", re.I)


COURT = re.compile(r"\b(courts?|tribunal|circuit|judge|district of)\b", re.I)


def org(name: str, filer: str | None = None) -> str | None:
    """Display name for an organization, or None to drop it.

    `filer` (a ticker) drops the filer's own affiliates: "McKesson Canada", "NIKE Foundation".
    """
    k = key(name)
    if not k or k in ORG_DROP or ORG_DROP_PATTERN.search(name):
        return None
    own = key(COMPANIES.get(filer, "")) if filer else ""
    if own and (k == own or k.startswith(own + " ")):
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
    "Sandisk": ["21.3 million shares of Sandisk common stock", "Flash business unit", "Flash",
                "HDD and Flash"],
    "Norway business": ["Norway"],
    "Patient Monitoring and Respiratory Interventions (PMRI)": [
        "PMRI", "Patient Monitoring and Respiratory Interventions"],
    "IMFT (Intel's interest)": ["Intel's"],
})

# Not a deal target: share counts, cash-flow lines, or the buyer of a sale.
DEAL_DROP = {key(n) for n in [
    "acquisitions of companies, net of cash acquired", "patent assets", "Zynga share",
    "Flexera Software", "IPR&D",
]}

# Executive bios: "held roles at SanDisk until it was acquired by Western Digital".
BIO = re.compile(r"\b(Mr|Ms|Mrs|Dr)\.\s|\b(he|she)\s+(served|held|was)\b|\bprior to joining\b|"
                 r"\b(served|held)\b[^.]*\broles?\b", re.I)


# Fallback for deal sentences whose model mentions name no target (8b returned
# none for 278 of them): the capitalised name right after a deal verb, when the
# filer ("we", "our", "the Company") is the one acting.
_NAME = (r"([A-Z][\w.&'’\u2011-]*(?:\s+(?:[A-Z][\w.&'’\u2011-]*|of|and|&))*"
         r"(?:\s+(?:[a-z][\w-]*\s+){0,2}?(?:business(?:es)?|disposal groups?|operations|facility|"
         r"business units?|label))?)")
DEAL_TEXT = re.compile(
    r"\b(?:acquired|acquire|acquisition of|sale of|sold|divested|divestiture of|spin-off of|"
    r"separation of)\s+(?:(?:all|substantially all|the remaining|our|its|the|certain)\s+(?:of\s+)?)*"
    r"(?:(?:the\s+)?outstanding\s+(?:shares|equity|stock)\s+(?:of\s+)?)?(?:privately[- ]held\s+)?"
    + _NAME)
_ACTOR = re.compile(r"\b(we|our|the Company)\b", re.I)
_NOT_A_NAME = {"The", "Company", "We", "Our", "In", "On", "Of", "And"}


def deals_in_text(quote: str) -> list[str]:
    """Deal targets read from the sentence itself, filer as the actor only."""
    out = []
    for m in DEAL_TEXT.finditer(quote or ""):
        name = m.group(1).rstrip(" ,.")
        if name.split()[0] in _NOT_A_NAME or not _ACTOR.search(quote[:m.start()]):
            continue
        if found := deal(name):
            out.append(found)
    return out


def deal(name: str) -> str | None:
    """Display name for an M&A target, or None to drop it."""
    k = key(name)
    if not k or k in DEAL_DROP:
        return None
    return DEAL_ALIASES.get(k, display(name))
