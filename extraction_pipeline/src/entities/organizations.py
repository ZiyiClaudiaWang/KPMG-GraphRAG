"""Step 9c - Organizations: other organizations and government bodies named in Claims, resolved
into one entity each (entity resolution after extraction; a small paid LLM check).

Input : data/output/claims.jsonl (step 9: typed_mentions, from step 8b), data/entity_catalog.json
        (step 6b), config/entity_linking.yaml (the pipeline companies' names)
Output: data/interim/organizations.jsonl          one row per entity, read by step 10
        data/checks/organizations/entities.csv    every entity, its names, companies, roles, check
        data/checks/organizations/pairs.csv       every proposed merge, its evidence and decision
        data/checks/organizations/dropped.csv     names left out before the check
        data/output/usage_organizations.jsonl     the step's ledger

Step 9 links names to a closed catalog (subsidiaries, segments, the pipeline companies). Step 8b
also finds names outside it: Sony, Kioxia, OpenAI, the SEC, the FDA. Each is written many ways
("SEC", "the Securities and Exchange Commission", "U.S. Securities and Exchange Commission (SEC)"),
so this step merges the spellings into one entity, in four parts:

1. Names: step 8b mentions of type organization or government, reference_kind named, not
   already linked by step 9. Left out (dropped.csv): a name in lower case ("customers"), a
   generic opener ("our suppliers", "certain regulators"), STOP names ("Board of Directors",
   "the Commission"), financing terms ("2022 Credit Agreement", "indenture"), and any name the
   closed catalog covers for the filing (its registrant, subsidiaries, segments) or that names a
   pipeline company: step 9 links those.
2. Rules (pairs.csv, decision auto): a defined term in a Claim, when the term is the name's
   initials or a part of it ('Securities and Exchange Commission ("SEC")'), and a "U.S." prefix
   ("U.S. FDA" / "FDA") merge two names.
3. Candidates for the LLM (pairs.csv, decision llm_same / llm_different / not_checked): an
   acronym ("DOJ" / "Department of Justice"), a one-word name inside a longer name of the same
   company ("Change" / "Change Healthcare JV"), the same words ("U.S. Treasury Department" /
   "U.S. Department of the Treasury") or a spelling variant (difflib >= 0.9: "Organisation for
   Economic Co-operation" / "Organization for Economic Cooperation").
4. LLM check (prompts/organizations_v2.txt, batches of `batch` items): is each entity one
   specific organization or government body (false for "OEMs", "SEC filings", "Corporate"),
   and are the two names of each candidate pair the same one.

5. After the check (no request changes, so every saved reply still counts):
   - rule: "United States" / "US" spell "U.S." ("United States District Court for the District
     of Delaware" / "U.S. District Court ..."), decision auto;
   - config/organization_overrides.yaml, a person's decisions: `same` (one entity; the first
     name is its display name) and `not_an_entity` (overrides the check), decision manual;
   - kind: court for a government body whose name says so, else the entity_type;
   - owner: the pipeline company whose name the entity starts with ("McKesson Canada" -> MCK),
     or the overrides' `owner` list (GitHub -> MSFT). Step 10 links no Claim of the owner itself
     to it: a company's own affiliate is not an outside party.

An entity's org_id is uuid5 of its type and its longest, most frequent name key. Step 10 loads
an entity (Organization node) only when the check said it is specific (check = specific), and
a MENTIONS edge from each Claim that names it (role from step 8b) where the closed catalog
covers none of the entity's names for that filing (Exhibit 21: Nuance is MSFT's own from the
filings that list "Nuance Communications, Inc.", an outside party before), the Claim is not
about careers (executive section), and the filer is not the entity's owner. A default run only reads saved replies; it sends when the step
is named (`--steps organizations`).
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import uuid
from collections import Counter, defaultdict

from .names import bare_name, match_key
from ..common import (PROMPTS_DIR, Paths, Progress, checks_dir, data_dir, load_config, log, read_jsonl,
                      write_csv, write_jsonl)
from ..llm import cost as llm_cost

STEP = "organizations"
VERSION = "organizations_v2"
RUNNER_VERSION = "kelly_organizations_v2"
PROMPT_VERSION = "organizations_v2"
EXAMPLES = 3  # sentences per entity sent to the check
TYPES = ("organization", "government")
NAMESPACE = uuid.UUID("6d1c5f0e-3f43-4b8e-9c59-2f6a3c1f0a11")

STOP = {"board of directors", "board", "management", "company", "companies", "government", "governments",
        "commission", "court", "courts", "district court", "agency", "agencies", "regulators", "u s",
        "united states", "us", "congress"}
GENERIC = re.compile(r"^(our|certain|other|various|some|many|these|such|third[- ]party|several|any|all)\s", re.I)
FINANCE = re.compile(r"\b(credit agreement|credit facility|term loan|indenture|notes|debentures|obligor group|"
                     r"guarantors|commercial paper|revolving)\b")
SMALL = {"of", "the", "and", "for", "on", "in", "de", "la", "&"}
DEFINED = re.compile(r"((?:[A-Z][\w&.'’\-]*\s+(?:(?:of|the|and|for|on|de|&)\s+)?){0,8}[A-Z][\w&.'’\-]*)\s*"
                     r"\((?:the\s+|collectively,?\s+)?[\"“]([^\"”]{2,40})[\"”]\)")
COURT = re.compile(r"\b(courts?|tribunal|circuit|judges?)\b", re.I)
US_SPELLING = re.compile(r"^(united states|us) ")
CHECK_FIELDS = ["org_id", "name", "entity_type", "kind", "owner", "check", "mentions", "companies", "tickers", "roles", "names",
                "merged_keys", "example"]
PAIR_FIELDS = ["a", "b", "evidence", "decision", "a_mentions", "b_mentions", "a_tickers", "b_tickers"]


# ---------- names ----------

def closed_keys() -> dict[str, set[str]]:
    """accession -> the name keys step 9 covers there: the catalog's entries for the filing and
    every pipeline company's names (these are linked by step 9, not here)."""
    from .companies import config as company_config
    pipeline = set(company_config()["names"])
    out: dict[str, set[str]] = defaultdict(lambda: set(pipeline))
    if Paths.entity_catalog().exists():
        for e in json.loads(Paths.entity_catalog().read_text(encoding="utf-8")):
            keys = {match_key(n) for n in [e["name"]] + e["aliases"]}
            for acc in e["accessions"]:
                out[acc] |= keys
    return out


def mention_key(mention: dict, closed: set[str]) -> tuple[str | None, str]:
    """(the name key, or None and why the mention is left out)."""
    if mention.get("entity_type") not in TYPES:
        return None, "type"
    if mention.get("reference_kind") != "named":
        return None, "not named"
    text = mention.get("mention_text") or ""
    bare = bare_name(text)
    key = match_key(bare)
    first = next((c for c in bare if c.isalnum()), "")
    if not key or not (first.isupper() or first.isdigit()):
        return None, "lower case"
    if GENERIC.match(text) or key in STOP or "www." in text.lower():
        return None, "generic or stop list"
    if FINANCE.search(key):
        return None, "financing term"
    if key in closed:
        return None, "closed catalog"
    return key, ""


def acronym(key: str, small: bool = False) -> str | None:
    toks = key.split()
    # a possessive "s" ("standard and poor s") is no word; the "s" of "u s" is
    words = [w for i, w in enumerate(toks) if (small or w not in SMALL)
             and not (w == "s" and i and toks[i - 1] != "u")]
    return "".join(w[0] for w in words) if len(words) >= 2 else None


def abbreviates(short: str, full: str) -> bool:
    """A defined term is the full name's initials or a part of it, not another name."""
    if short.replace(" ", "") in {acronym(full), acronym(full, small=True)}:
        return True
    return set(short.split()) <= set(full.split())


def collect(claims, closed: dict[str, set[str]], tickers: dict[str, str]) -> tuple[dict, Counter, Counter]:
    """(names by key, dropped (text, type, reason) counts, defined-term pairs)."""
    names: dict[str, dict] = {}
    dropped: Counter = Counter()
    defined: Counter = Counter()
    for c in claims:
        acc = c["accession_number"]
        linked = {m["mention_text"] for m in c.get("entity_mentions") or []
                  if m.get("match_status") in ("matched", "matched_auto")}
        linked |= {m["mention_text"] for m in c.get("company_mentions") or []}
        pool = [m for m in c.get("typed_mentions") or [] if m.get("entity_type") in TYPES]
        for m in pool:
            if m.get("mention_text") in linked:
                continue
            key, why = mention_key(m, closed[acc])
            if key is None:
                if why not in ("type", "not named"):
                    dropped[(m["mention_text"], m["entity_type"], why)] += 1
                continue
            e = names.setdefault(key, {"n": 0, "types": Counter(), "roles": Counter(), "tickers": Counter(),
                                       "surface": Counter(), "examples": []})
            e["n"] += 1
            e["types"][m["entity_type"]] += 1
            e["roles"][m.get("role") or "other"] += 1
            e["tickers"][tickers.get(acc) or "?"] += 1
            e["surface"][bare_name(m["mention_text"])] += 1
            quote = c["quote"][:240]
            if len(e["examples"]) < EXAMPLES and quote not in e["examples"]:
                e["examples"].append(quote)
        if pool:
            for full, short in DEFINED.findall(c["quote"]):
                a, b = match_key(full), match_key(short)
                if a and b and a != b and abbreviates(b, a):
                    defined[(a, b)] += 1
    return names, dropped, defined


# ---------- pairs ----------

def core(key: str) -> frozenset:
    """The words of a name without small words and a "u s" prefix."""
    words = key.split()
    if words[:2] == ["u", "s"]:
        words = words[2:]
    return frozenset(w for w in words if w not in SMALL)


def candidate_pairs(names: dict, defined: Counter) -> dict[tuple, tuple]:
    """(a, b) sorted -> (decision, evidence): "auto" by a rule, "ask" for the LLM."""
    pairs: dict[tuple, tuple] = {}

    def add(a, b, decision, why):
        if a == b or a not in names or b not in names:
            return
        p = tuple(sorted((a, b)))
        if p not in pairs or (pairs[p][0] == "ask" and decision == "auto"):
            pairs[p] = (decision, why)

    for (a, b), n in defined.items():
        add(a, b, "auto", f"defined term in a Claim ({n}x)")
    keys = sorted(names)
    acr = defaultdict(list)
    for k in keys:
        for small in (False, True):
            a = acronym(k, small)
            if a:
                acr[a].append(k)
        toks = k.split()
        if len(toks) > 2 and toks[:2] == ["u", "s"]:
            add(" ".join(toks[2:]), k, "auto", "U.S. prefix")
        if len(toks) > 1 and toks[0] == "us":
            add(" ".join(toks[1:]), k, "auto", "U.S. prefix")
    by_core = defaultdict(list)
    for k in keys:
        short = {k.replace(" ", ""), "".join(w for w in k.split() if w not in SMALL)}   # "s and p" -> "sp"
        for full in {f for a in short if len(a) >= 2 for f in acr.get(a, [])}:
            add(k, full, "ask", "acronym")
        by_core[core(k)].append(k)
        toks = k.split()
        if len(toks) == 1 and len(k) >= 4:
            for other in keys:
                ot = other.split()
                if other != k and k in ot and len(ot) <= 4 and set(names[k]["tickers"]) & set(names[other]["tickers"]):
                    add(k, other, "ask", "one-word name inside a longer one, same company")
        if len(k) >= 4 and len(toks) <= 2 and not (set(toks) <= SMALL):
            for other in keys[keys.index(k) + 1:]:
                if not other.startswith(k + " "):
                    break
                if len(other.split()) <= len(toks) + 3:
                    add(k, other, "ask", "longer name starting with it")
    for group in by_core.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                add(a, b, "ask", "same words")
    long = [k for k in keys if len(k) >= 10]
    for i, a in enumerate(long):
        for b in long[i + 1:]:
            if abs(len(a) - len(b)) > 4 or a[:2] != b[:2]:
                continue
            m = difflib.SequenceMatcher(None, a, b)
            if m.real_quick_ratio() >= 0.9 and m.quick_ratio() >= 0.9 and m.ratio() >= 0.9:
                add(a, b, "ask", "spelling variant")
    return pairs


def clusters(keys, merges) -> dict[str, str]:
    """key -> its cluster's root, merging the pairs given."""
    parent = {k: k for k in keys}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in merges:
        parent[find(a)] = find(b)
    return {k: find(k) for k in keys}


def entities(names: dict, root: dict[str, str]) -> list[dict]:
    groups = defaultdict(list)
    for k, r in root.items():
        groups[r].append(k)
    out = []
    for members in groups.values():
        agg = {f: Counter() for f in ("types", "roles", "tickers", "surface")}
        for k in members:
            for f in agg:
                agg[f] += names[k][f]
        canonical = max(members, key=lambda k: (len(k.split()), names[k]["n"], k))
        kind = agg["types"].most_common(1)[0][0]
        out.append({"org_id": str(uuid.uuid5(NAMESPACE, f"{kind}|{canonical}")), "canonical_key": canonical,
                    "name": agg["surface"].most_common(1)[0][0], "entity_type": kind, "keys": sorted(members),
                    "names": [s for s, _ in agg["surface"].most_common()], "mentions": sum(names[k]["n"] for k in members),
                    "tickers": sorted(agg["tickers"]), "roles": dict(agg["roles"].most_common()),
                    "examples": examples(names, members, canonical)})
    out.sort(key=lambda e: (-e["mentions"], e["canonical_key"]))
    return out


# ---------- after the check ----------

def overrides() -> dict:
    """config/organization_overrides.yaml: {"same": [[names]], "not_an_entity": [names],
    "owner": {ticker: [names]}}."""
    try:
        cfg = load_config("organization_overrides") or {}
    except FileNotFoundError:
        cfg = {}
    return {"same": cfg.get("same") or [], "not_an_entity": cfg.get("not_an_entity") or [],
            "owner": cfg.get("owner") or {}}


def name_key(name: str) -> str:
    return match_key(bare_name(name))


def after_check_pairs(names: dict, cfg: dict) -> dict[tuple, tuple]:
    """(a, b) -> (decision, evidence) for merges that need no request: U.S. spelling, overrides."""
    pairs = {}
    by_us = defaultdict(list)
    for k in names:
        by_us[US_SPELLING.sub("u s ", k)].append(k)
    for group in by_us.values():
        for b in group[1:]:
            pairs[tuple(sorted((group[0], b)))] = ("auto", "U.S. spelling (after the check)")
    for group in cfg["same"]:
        keys = [k for k in dict.fromkeys(name_key(n) for n in group) if k in names]
        for b in keys[1:]:
            pairs[tuple(sorted((keys[0], b)))] = ("manual", "organization_overrides.yaml same")
    return pairs


def owner(keys: list[str], cfg: dict) -> str | None:
    """The overrides' owner of one of these names, else the pipeline company whose name an
    entity's name starts with ("mckesson canada" -> MCK)."""
    from .companies import config as company_config
    for ticker, names in cfg.get("owner", {}).items():
        if {name_key(n) for n in names} & set(keys):
            return ticker
    for k in keys:
        for name, ticker in company_config()["names"].items():
            if k.startswith(name + " "):
                return ticker
    return None


def finish(ents: list[dict], cfg: dict) -> None:
    """Display names and not_an_entity from the overrides; kind and owner."""
    display = {name_key(n): group[0] for group in cfg["same"] for n in group}
    dropped = {name_key(n) for n in cfg["not_an_entity"]}
    for e in ents:
        e["name"] = next((display[k] for k in e["keys"] if k in display), e["name"])
        if dropped & set(e["keys"]):
            e["check"] = "not_an_entity"
            e["check_by"] = "manual"
        e["kind"] = "court" if e["entity_type"] == "government" and COURT.search(e["name"]) else e["entity_type"]
        e["owner"] = owner(e["keys"], cfg)


# ---------- requests ----------

def schema() -> dict:
    item = {"type": "object", "additionalProperties": False, "required": ["id", "answer"],
            "properties": {"id": {"type": "string"}, "answer": {"type": "boolean"}}}
    return {"name": "organizations", "strict": True,
            "schema": {"type": "object", "additionalProperties": False, "required": ["results"],
                       "properties": {"results": {"type": "array", "items": item}}}}


def plans(task: str, items: list[dict], cfg: dict) -> list[dict]:
    """One request per batch of items ({id, ...}); the request has the items only, so a batch
    that did not change keeps its saved reply."""
    from ..llm.client import canonical, digest
    system = (PROMPTS_DIR / f"{PROMPT_VERSION}.txt").read_text(encoding="utf-8")
    size = int(cfg.get("batch", 40))
    out = []
    for start in range(0, len(items), size):
        chunk = items[start:start + size]
        request = {"model": cfg["model"],
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": canonical({"task": task, "items": chunk})}],
                   "response_format": {"type": "json_schema", "json_schema": schema()}, "store": False}
        if task == "pairs":     # the reply repeats each "a||b" id: count its length, not a flat rate
            answer = sum(len(x["id"]) // 3 + 12 for x in chunk) + 50
        else:
            answer = int(cfg.get("answer_tokens_per_item", 15)) * len(chunk) + 50
        llm_cost.model_params(request, cfg, answer_tokens=answer)
        batch = {"batch_id": f"{task}|{start}", "ids": [x["id"] for x in chunk]}
        key = {"runner_version": RUNNER_VERSION, "request": request}
        out.append({"batch": batch, "request": request, "request_hash": digest(canonical(key)),
                    "identity": {"runner_version": RUNNER_VERSION, "prompt_version": PROMPT_VERSION,
                                 "request": request, "batch": batch}})
    return out


def answers(plan: dict, record: dict) -> dict[str, bool]:
    """id -> answer, for the ids of the batch (others are ignored)."""
    from ..llm.client import parse_reply
    problems, parsed = parse_reply(record["raw_response"], schema()["schema"], "results")
    if problems:
        return {}
    wanted = set(plan["batch"]["ids"])
    return {r["id"]: bool(r["answer"]) for r in parsed["results"] if r["id"] in wanted}


def examples(names: dict, members: list[str], first: str) -> list[str]:
    """Up to EXAMPLES sentences, the canonical name's first, then the other spellings' in turn."""
    out = []
    pools = [names[first]["examples"]] + [names[k]["examples"] for k in sorted(members) if k != first]
    for i in range(EXAMPLES):
        for pool in pools:
            if i < len(pool) and pool[i] not in out and len(out) < EXAMPLES:
                out.append(pool[i])
    return out


def entity_items(ents: list[dict]) -> list[dict]:
    return [{"id": e["canonical_key"], "name": e["name"], "other_names": e["names"][1:5],
             "roles": list(e["roles"])[:3], "sentences": e["examples"]} for e in ents]


def pair_items(pairs: dict, names: dict) -> list[dict]:
    return [{"id": f"{a}||{b}", "a": {"name": names[a]["surface"].most_common(1)[0][0], "sentence": names[a]["examples"][0]},
             "b": {"name": names[b]["surface"].most_common(1)[0][0], "sentence": names[b]["examples"][0]}}
            for (a, b), (d, _) in sorted(pairs.items()) if d == "ask"]


# ---------- run ----------

def build(cfg: dict) -> tuple[dict, Counter, dict, list[dict], list[dict]]:
    """(names, dropped, candidate pairs, entity plans, pair plans); entity plans are built on the
    entities after the rule merges."""
    tickers = {}
    if Paths.manifest().exists():
        import csv
        with open(Paths.manifest(), encoding="utf-8-sig", newline="") as f:
            tickers = {r["accession_number"]: r["ticker"] for r in csv.DictReader(f)}
    names, dropped, defined = collect(read_jsonl(Paths.claims()), closed_keys(), tickers)
    pairs = candidate_pairs(names, defined)
    root = clusters(names, [p for p, (d, _) in pairs.items() if d == "auto"])
    return (names, dropped, pairs, plans("entities", entity_items(entities(names, root)), cfg),
            plans("pairs", pair_items(pairs, names), cfg))


def run(dry_run: bool = False, limit: int | None = None, model: str | None = None, send: bool = True,
        workers: int | None = None) -> None:
    """send=False (a default run): only the saved replies are read, nothing is sent."""
    from ..llm.client import Client, StopRun
    if not Paths.claims().exists():
        log(STEP, f"no {Paths.claims()}: run step 9 first")
        return
    cfg = llm_cost.step_cfg(STEP, model)
    names, dropped, pairs, ent_plans, pair_plans = build(cfg)
    client = Client(cfg, Paths.step_usage(STEP))
    todo = ent_plans + pair_plans
    new = [p for p in todo if client.cached(p, STEP) is None]
    log(STEP, f"{len(names)} names ({sum(e['n'] for e in names.values())} mentions), {len(dropped)} left out; "
              f"pairs: {sum(d == 'auto' for d, _ in pairs.values())} by rule, "
              f"{sum(d == 'ask' for d, _ in pairs.values())} for the LLM; {len(todo)} requests, {len(new)} without "
              f"a saved reply, model {cfg['model']}")
    llm_cost.report(STEP, cfg, lambda c: new,
                    lambda ps: [int(cfg.get("answer_tokens_per_item", 15)) * len(p["batch"]["ids"]) for p in ps], log)
    if dry_run:
        return
    if not send:
        if new:
            log(STEP, f"{len(new)} requests not sent (a default run sends nothing): "
                      "run `python run_pipeline.py --steps organizations` to send them")
        new = []
    new = new if limit is None else new[:limit]
    state = {"stopped": None}
    bar = Progress(STEP, len(new), "requests", spent=lambda: client.spent)
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=max(1, int(workers or cfg.get("concurrency") or 1))) as pool:
            for _ in pool.map(lambda p: (client.send(p, STEP), bar.tick()), new):
                pass
    except StopRun as err:
        state["stopped"] = str(err)
    bar.close()
    if state["stopped"]:
        log(STEP, f"stopped: {state['stopped']}")
    write(names, dropped, pairs, ent_plans, pair_plans, client)


def write(names, dropped, pairs, ent_plans, pair_plans, client) -> None:
    said: dict[str, bool] = {}
    for p in ent_plans + pair_plans:
        record = client.cached(p, STEP)
        if record is not None:
            said.update(answers(p, record))
    decided = {}
    for (a, b), (d, why) in pairs.items():
        verdict = said.get(f"{a}||{b}")
        decided[(a, b)] = ("auto" if d == "auto" else "not_checked" if verdict is None
                           else "llm_same" if verdict else "llm_different", why)
    cfg = overrides()
    decided.update(after_check_pairs(names, cfg))
    root = clusters(names, [p for p, (d, _) in decided.items() if d in ("auto", "llm_same", "manual")])
    ents = entities(names, root)
    checked = {e["canonical_key"]: said.get(e["canonical_key"]) for e in entities(
        names, clusters(names, [p for p, (d, _) in pairs.items() if d == "auto"]))}
    sizes = {e["canonical_key"]: e["mentions"] for e in entities(
        names, clusters(names, [p for p, (d, _) in pairs.items() if d == "auto"]))}
    for e in ents:                                  # the check was asked on the rule-merged entities;
        votes = Counter()                           # after the pair merges, mentions decide
        for k in e["keys"]:
            if k in checked:
                votes[checked[k]] += sizes[k]
        e["check"] = ("not_checked" if votes[None] or not votes else
                      "specific" if votes[True] >= votes[False] else "not_an_entity")
        e["check_by"] = "llm"
        e["version"] = VERSION
    finish(ents, cfg)
    write_jsonl(Paths.organizations(), ents)
    folder = checks_dir(STEP)
    write_csv(folder / "entities.csv", [{**{k: e[k] for k in ("org_id", "name", "entity_type", "kind", "owner",
                                                                "check", "mentions")},
                                         "example": e["examples"][0] if e["examples"] else "",
                                         "companies": len(e["tickers"]), "tickers": " ".join(e["tickers"]),
                                         "roles": "; ".join(f"{r} {n}" for r, n in list(e["roles"].items())[:4]),
                                         "names": " | ".join(e["names"][:8]), "merged_keys": len(e["keys"])}
                                        for e in ents], CHECK_FIELDS)
    write_csv(folder / "pairs.csv", [{"a": a, "b": b, "evidence": why, "decision": d,
                                      "a_mentions": names[a]["n"], "b_mentions": names[b]["n"],
                                      "a_tickers": " ".join(sorted(names[a]["tickers"])),
                                      "b_tickers": " ".join(sorted(names[b]["tickers"]))}
                                     for (a, b), (d, why) in sorted(decided.items())], PAIR_FIELDS)
    write_csv(folder / "dropped.csv", [{"name": n, "type": t, "reason": r, "mentions": c}
                                       for (n, t, r), c in dropped.most_common()], ["name", "type", "reason", "mentions"])
    check = Counter(e["check"] for e in ents)
    log(STEP, f"{len(ents)} entities ({dict(check)}), {sum(len(e['tickers']) > 1 for e in ents if e['check'] == 'specific')} "
              f"specific ones in more than one company; pairs {dict(Counter(d for d, _ in decided.values()))} "
              f"-> {Paths.organizations()}, {folder}")


# ---------- step 10 ----------

def index() -> dict[str, dict]:
    """name key -> the entity (check = specific only), for step 10."""
    if not Paths.organizations().exists():
        return {}
    out = {}
    for e in read_jsonl(Paths.organizations()):
        if e.get("check") == "specific":
            for k in e["keys"]:
                out[k] = e
    return out


def claim_mentions(claim: dict, idx: dict[str, dict], closed: set[str]) -> list[dict]:
    """The entities a Claim names: one per org_id, the first mention's text and role. None for a
    Claim about careers (executive section), nor the filer's own affiliates: the entity's owner,
    or an entity one of whose names the filing's closed catalog covers ("Nuance" when Exhibit 21
    lists "Nuance Communications, Inc.")."""
    from .companies import config as company_config
    if not idx:
        return []
    cfg = company_config()
    prov = claim.get("provenance") or {}
    if cfg["executive_section"].search(prov.get("section_path") or ""):
        return []
    filer = next((t for t, cik in cfg["ciks"].items() if cik == prov.get("cik")), None)
    linked = {m["mention_text"] for m in claim.get("entity_mentions") or []
              if m.get("match_status") in ("matched", "matched_auto")}
    linked |= {m["mention_text"] for m in claim.get("company_mentions") or []}
    out, seen = [], set()
    for m in claim.get("typed_mentions") or []:
        if m.get("mention_text") in linked:
            continue
        key, _ = mention_key(m, closed)
        e = idx.get(key) if key else None
        if e is None or e["org_id"] in seen or (filer and e.get("owner") == filer) or closed & set(e["keys"]):
            continue
        seen.add(e["org_id"])
        out.append({"org_id": e["org_id"], "mention_text": m["mention_text"], "role": m.get("role"),
                    "entity_type": m.get("entity_type")})
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, help="send at most this many new requests")
    parser.add_argument("--model")
    parser.add_argument("--workers", type=int)
    args = parser.parse_args()
    run(dry_run=args.dry_run, limit=args.limit, model=args.model, workers=args.workers)
