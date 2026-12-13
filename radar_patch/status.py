"""Deterministic lifecycle. LLM never decides status."""
import re
from dataclasses import dataclass
from datetime import date

_MON = {m: i for i, m in enumerate(
    ["jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"], 1)}
_NAME = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_P_TEXT = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s\-/.,]*(?:of\s+)?{_NAME}\.?,?[\s\-/.]*(\d{{4}})\b", re.I)
_P_DMY  = re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\b")
_P_ISO  = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")

def find_dates(text):
    """[(start, date)] in order of position. DMY convention for numeric dates."""
    out = []
    def add(m, y, mo, d):
        try: out.append((m.start(), date(int(y), int(mo), int(d))))
        except ValueError: pass
    for m in _P_ISO.finditer(text or ""):  add(m, m[1], m[2], m[3])
    for m in _P_DMY.finditer(text or ""):  add(m, m[3], m[2], m[1])
    for m in _P_TEXT.finditer(text or ""): add(m, m[3], _MON[m[2][:3].lower()], m[1])
    return sorted(out)

def parse_date(s):
    d = find_dates(s or ""); return d[0][1] if d else None

_EXT_TRIGGER = re.compile(r"\b(extended|extension|revised|postponed|rescheduled|re-?opened)\b", re.I)
_NEG_CTX = re.compile(r"\b(from|earlier|previous(?:ly)?|original(?:ly)?|instead of|formerly|was|old)\b[\s:,\-(]*$", re.I)
_POS_CTX = re.compile(r"(?:\bto|\btill|\buntil|\bupto|\bup to|\bby|\bnow|\bis|:)\s*$", re.I)
_WITHDRAWN = re.compile(r"\b(call|scheme|notice|advertisement|invitation)\b[^.\n]{0,40}\b(withdrawn|cancel+ed)\b"
                        r"|\bhas been (withdrawn|cancel+ed)\b|\b(withdrawn|cancel+ed) (call|notice)\b", re.I)
_CLOSED = re.compile(r"\b(applications?|portal|call|window)\b[^.\n]{0,25}\b(is|are|has|have|stands?)?\s*(now\s+)?closed\b"
                     r"|\bno longer (accepting|open)\b|\bclosed for (new )?applications?\b", re.I)
_ROLLING = re.compile(r"\b(rolling basis|open throughout|no (fixed )?deadline|accepted (year[- ]round|throughout))\b", re.I)

def latest_extension(text):
    """Returns (date|None, uncertain). A date counts as the revised deadline ONLY when an explicit
    connector (to/till/until/up to/by/is/:) precedes it and no 'from/earlier/original' cue does.
    'extended from 15 Sep to 31 Dec' -> 31 Dec. Dates with no connector never change status;
    they only set uncertain=True so a human reviews them."""
    text, positives, uncertain = text or "", [], False
    for t in _EXT_TRIGGER.finditer(text):
        window = text[t.end(): t.end() + 120]
        for pos, d in find_dates(window):
            pre = window[max(0, pos - 22):pos]
            if _NEG_CTX.search(pre): continue
            if _POS_CTX.search(pre): positives.append(d)
            else: uncertain = True
    return (max(positives) if positives else None), (uncertain and not positives)

def effective_date_quote(text, effective_deadline):
    """Return source text supporting the effective date (including an explicit extension)."""
    if not effective_deadline: return None
    text = text or ""
    target = parse_date(effective_deadline)
    if not target: return None
    ext, _ = latest_extension(text)
    if ext and ext == target:
        for trigger in _EXT_TRIGGER.finditer(text):
            end = min(len(text), trigger.end() + 140)
            clause = re.split(r"[.\n]", text[trigger.start():end], maxsplit=1)[0].strip()
            dates = find_dates(clause)
            if any(d == target for _, d in dates): return clause
    for pos, found in find_dates(text):
        if found == target:
            return text[max(0, pos - 18):pos + 20].strip()
    return None

@dataclass
class StatusResult:
    status: str            # open|upcoming|closed|withdrawn|rolling|unverified
    reason: str
    effective_deadline: str | None
    uncertain: bool = False   # extension wording found but no confident revised date

def resolve(deadline, open_date, page_text, today=None):
    today = today or date.today()
    head = (page_text or "")[:4000]
    dl = parse_date(deadline) if isinstance(deadline, str) else deadline
    od = parse_date(open_date) if isinstance(open_date, str) else open_date

    if _WITHDRAWN.search(head):                      # explicit lifecycle beats any date
        return StatusResult("withdrawn", "page states call withdrawn/cancelled", None)

    ext, unc = latest_extension(page_text)
    if ext and (dl is None or ext > dl): dl = ext
    iso = dl.isoformat() if dl else None

    if _CLOSED.search(head) and not (ext and ext >= today):
        return StatusResult("closed", "page states applications closed", iso, unc)
    if dl:
        if dl < today:           return StatusResult("closed", f"deadline {dl} passed", iso, unc)
        if od and od > today:    return StatusResult("upcoming", f"opens {od}", iso, unc)
        return StatusResult("open", f"deadline {dl}", iso, unc)
    if _ROLLING.search(page_text or ""): return StatusResult("rolling", "rolling wording found", None, unc)
    if od and od > today:        return StatusResult("upcoming", f"opens {od}", None, unc)
    return StatusResult("unverified", "no deadline stated", None, unc)

def recheck_by_date(status, effective_deadline, today=None):
    """Re-evaluation without page text. Only date-driven open/upcoming -> closed. Terminal states are sticky."""
    today = today or date.today()
    if status in ("open", "upcoming") and effective_deadline:
        if date.fromisoformat(effective_deadline) < today:
            return "closed", f"deadline {effective_deadline} passed"
    return status, None
