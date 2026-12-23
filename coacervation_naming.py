"""Naming standard for %T samples, descriptions and plate files.

  Sample title   <chassis> x <concentration> <polymer>   e.g.  13/2 SLS CAPB x 0.4% JR30M
                 optional ' + <amount> <additive>'          e.g.  BC128M x 0.25% JR30M + 0.1% C980
  Description    Run date | Chassis | Polymer | Additives | Water | Batch ID | Plate file | Previous name
  Plate file     <Study>_Run<n>.txt  (letters, digits, - and _ only)   e.g.  C980-HG_Run1.txt

The title says what was studied; the description holds the details, including the run date.
Existing titles are never changed automatically: check_title only reports, and suggest_title
only proposes a rewrite that the method owner reviews.
"""
from __future__ import annotations

import re

DIVIDER = " x "
MAX_TITLE = 80
_DATE = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
_ARTIFACT = re.compile(r"(\s[\u00b7·]\s*T[12]$|\.(txt|xlsm|xlsx|csv)$|_RawData|converted_to_pctT)", re.I)
_FILE_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-]*_Run\d+\.(txt|xlsm|xlsx|csv)$")
_PLUS_POLYMER = re.compile(r"^(?P<chassis>.*\S)\s*\+\s*(?P<poly>\d*\.?\d+\s*%?\s*[A-Za-z][^+]*)$")


def _clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def percent(value) -> str:
    """'0.4' -> '0.4%', '0.40%' -> '0.40%', '' -> ''."""
    text = _clean(value)
    if not text:
        return ""
    return text if text.endswith("%") or not re.fullmatch(r"\d*\.?\d+", text) else text + "%"


def standard_title(chassis, concentration, polymer, additive="") -> str:
    """<chassis> x <conc> <polymer> [+ <additive>]; missing parts are left out."""
    system = _clean(chassis)
    poly = " ".join(p for p in (percent(concentration), _clean(polymer)) if p)
    title = DIVIDER.join(p for p in (system, poly) if p) if system and poly else (system or poly)
    extra = _clean(additive)
    return f"{title} + {extra}" if title and extra else title


def standard_description(*, run_date="", chassis="", polymer="", additives="", water="7 gpg",
                         batch_id="", plate_file="", previous_name="", notes="") -> str:
    """Pipe-separated details. Empty parts are dropped."""
    parts = [
        f"Run date: {_clean(run_date)}" if _clean(run_date) else "",
        f"Chassis: {_clean(chassis)}" if _clean(chassis) else "",
        f"Polymer: {_clean(polymer)}" if _clean(polymer) else "",
        f"Additives: {_clean(additives)}" if _clean(additives) else "",
        f"Water: {_clean(water)}" if _clean(water) else "",
        f"Batch ID: {_clean(batch_id)}" if _clean(batch_id) else "",
        f"Plate file: {_clean(plate_file)}" if _clean(plate_file) else "",
        _clean(notes),
        f"Previous name: {_clean(previous_name)}" if _clean(previous_name) else "",
    ]
    return " | ".join(p for p in parts if p)


def standard_file_name(study, run_number, ext=".txt") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", _clean(study)).strip("-")
    number = re.sub(r"\D", "", str(run_number or "")) or "1"
    return f"{slug}_Run{int(number)}{ext}" if slug else ""


def check_title(title) -> list[str]:
    """Plain-language problems with a sample title; empty list = follows the standard."""
    text = _clean(title)
    issues = []
    if not text:
        return ["No title yet."]
    if DIVIDER not in f" {text} ":
        issues.append("Missing the ' x ' between the chassis and the polymer.")
    if _DATE.search(text):
        issues.append("Contains a date: put the run date in the description.")
    if _ARTIFACT.search(text):
        issues.append("Looks like a file name or trough label: name the sample instead.")
    if len(text) > MAX_TITLE:
        issues.append(f"Longer than {MAX_TITLE} characters: move details to the description.")
    return issues


def check_file(name) -> list[str]:
    text = str(name or "")
    if _FILE_OK.match(text):
        return []
    issues = []
    if re.search(r"[^A-Za-z0-9._\-]", text):
        issues.append("Has spaces or special characters; use letters, digits, - and _ only.")
    if not re.search(r"_Run\d+\.", text):
        issues.append("Not in the <Study>_Run<n> pattern.")
    return issues or ["Does not follow <Study>_Run<n>."]


_AMOUNT = r"(?:\d*\.?\d+\s*%?\s*|no\s+)"
_EXTRA = r"(?:\s+" + _AMOUNT + r"[A-Za-z][\w\-]*)*"
_LEAD = re.compile(r"^(?P<conc>\d*\.?\d+)\s*%?\s*(?P<poly>[A-Za-z0-9][\w\-]*)\s+(?P<ch>\d+[/.]\d+(?:[/.]\d+)*\s+[A-Za-z][\w/\-]*(?:\s+[A-Za-z][\w/\-]*)*?)(?P<extra>" + _EXTRA + r")$", re.I)
_TRAIL = re.compile(r"^(?P<ch>.*[A-Za-z].*?[^\s+])\s+(?P<conc>\d*\.?\d+)%?\s+(?P<poly>[A-Za-z][\w\-]*)$")
_POLY_FIRST = re.compile(r"^(?P<poly>[A-Za-z][\w\-]*)\s+(?P<conc>\d*\.?\d+)%\s+(?P<ch>\d+[/.]\d+.*)$")
_BC_SPIKE = re.compile(r"^(?P<ch>BC\d+\w*\s+[\d/]+)\s+(?P<poly>[A-Za-z]+)\s+(?P<conc>\d*\.?\d+)%\s+(?:(?P<extra>\d*\.?\d+%\s*\w+)|no\s+(?P<no>\w+))(?:\s*\+\s*(?P<more>.+))?$", re.I)
_GH_CODE = re.compile(r"^(?P<ch>GH\d+)\s+(?P<poly>[A-Za-z]+\d*)(?:-(?P<conc>\d+))?\s+R(?P<rbo>\d+)$")
_GH_DESC = re.compile(r"^(?P<ch>GH\d+)\s*\([^)]*\);\s*(?P<conc>[\d.]+)%\s*(?P<poly>[^;]+?);\s*[\d.]+%\s*rice bran oil")
_TRL = re.compile(r"^tRL\s+(?:(?P<conc>\d*\.?\d+)%\s*)?(?P<poly>[A-Za-z][\w\-]*)$", re.I)


_ALIAS = {"cg17": "CG-17", "j30": "JR30M", "jr-30m": "JR30M", "04dv5-b (sqb, syensqo)": "SQB", "sqb": "SQB"}


def _poly(name: str) -> str:
    name = _clean(name)
    return _ALIAS.get(name.lower(), name)


def _extras(text: str) -> str:
    items = re.findall(_AMOUNT + r"[A-Za-z][\w\-]*", text or "", flags=re.I)
    return " + ".join(re.sub(r"^no\s+", "0% ", _clean(i), flags=re.I) for i in items)


def _rbo(code: str) -> str:
    return "1% RBO" if code == "100" else f"0.{code}% RBO"


def _rule_title(title: str, description: str = "") -> str:
    """Recognised old title shapes -> standard title. Extras (fragrance, salt, carbomer ...) are kept, never dropped."""
    text = _clean(title)
    if m := _BC_SPIKE.match(text):
        extra = _clean(m.group("extra")) if m.group("extra") else f"0% {m.group('no')}"
        more = f" + {_clean(m.group('more'))}" if m.group("more") else ""
        return f"{_clean(m.group('ch'))}{DIVIDER}{percent(m.group('conc'))} {m.group('poly')} + {extra}{more}"
    if m := _GH_DESC.match(_clean(description)):
        rbo = re.search(r"([\d.]+)%\s*rice bran oil", description)
        extra = f" + {rbo.group(1)}% RBO" if rbo else ""
        return f"{m.group('ch')}{DIVIDER}{percent(m.group('conc'))} {_poly(m.group('poly'))}{extra}"
    if m := _GH_CODE.match(text):
        conc = f"0.{m.group('conc')}" if m.group("conc") else ""
        poly = (percent(conc) + " " if conc else "") + _poly(m.group("poly"))
        return f"{m.group('ch')}{DIVIDER}{poly} + {_rbo(m.group('rbo'))}"
    if m := _TRL.match(text):
        poly = (percent(m.group("conc")) + " " if m.group("conc") else "") + m.group("poly")
        return f"tRL{DIVIDER}{poly}"
    if m := _LEAD.match(text):
        extra = _extras(m.group("extra"))
        return f"{_clean(m.group('ch'))}{DIVIDER}{percent(m.group('conc'))} {m.group('poly')}" + (f" + {extra}" if extra else "")
    if m := _POLY_FIRST.match(text):
        return f"{_clean(m.group('ch'))}{DIVIDER}{percent(m.group('conc'))} {m.group('poly')}"
    return ""


def suggest_title(title, chassis="", concentration="", polymer="", description="") -> str:
    """A proposed standard title, or '' when it cannot be worked out safely.

    Known old shapes are rewritten by rule; otherwise 'chassis + 0.4% polymer' or 'chassis 0.4 polymer' becomes
    'chassis x 0.4% polymer'. Stored chassis fields are only a last resort because they are sometimes out of
    step with the title.
    """
    if not check_title(title):
        return ""
    ruled = _rule_title(title, description)
    if ruled and not check_title(ruled):
        return ruled
    text = _clean(title)
    if re.match(r"^\d+C980\b", text):  # carbomer-dose codes carry no chassis: needs the owner
        return ""
    match = _PLUS_POLYMER.match(text)
    if match and match.group("chassis") and not match.group("chassis").endswith("+"):
        return f"{_clean(match.group('chassis'))}{DIVIDER}{_clean(match.group('poly'))}"
    match = _TRAIL.match(text)
    if match and ("/" in match.group("ch") or len(match.group("ch")) > 4) and not re.search(r"C980|[,\u2013\u2014]| with ", text, re.I):
        return f"{_clean(match.group('ch'))}{DIVIDER}{percent(match.group('conc'))} {match.group('poly')}"
    if _clean(chassis) and _clean(polymer) and _clean(concentration) and len(_clean(chassis)) <= 40:
        poly = _clean(polymer).lower()
        parts = [p for p in re.split(r"\s*(?:,|\+|\u2014|\u2013)\s*", text) if p]
        if any(poly in p.lower() for p in parts):
            extras = [p for p in parts if poly not in p.lower() and _clean(chassis).lower() not in p.lower()]
            return standard_title(chassis, concentration, polymer, " + ".join(extras))
    return ""
