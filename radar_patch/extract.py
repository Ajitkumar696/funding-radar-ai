"""Strict extraction. llm(prompt) -> str | (str, usage_meta). Plug in your Groq client."""
import json, re

PROMPT = """Extract ONE funding call from the text. Return ONLY JSON:
{"title":str|null,"agency":str|null,"deadline":"YYYY-MM-DD"|null,"open_date":"YYYY-MM-DD"|null,
 "amount_text":str|null,"eligibility":str|null,"application_url":str|null,"research_area":str|null,
 "instrument":"grant|fellowship|loan|equity|in_kind"|null,
 "quotes":{"title":str|null,"deadline":str|null,"open_date":str|null,"amount_text":str|null,"eligibility":str|null,"application_url":str|null}}
Use null when not stated. Every non-null field in title/deadline/open_date/amount_text/eligibility needs a
verbatim quote from the text in "quotes". Do not infer. If there is no specific call, return {"title":null}.
TEXT:
"""
REPAIR = "Previous output was invalid. Return ONLY valid JSON matching the schema.\n"
FIELDS = ("title", "deadline", "open_date", "amount_text", "eligibility", "application_url")

def _norm(s): return re.sub(r"\s+", " ", s or "").strip().lower()
def _parse(raw): return json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip())

def validate(obj, source):
    if not isinstance(obj, dict) or not obj.get("title"): return None
    src, q, out, dropped = _norm(source), obj.get("quotes") or {}, {}, []
    for f in FIELDS:
        v, quote = obj.get(f), q.get(f)
        if v and quote and _norm(quote) in src:
            if f == "application_url":
                from urllib.parse import urlsplit
                parsed, quoted = urlsplit(str(v)), urlsplit(str(quote))
                source_urls = re.findall(r"https?://[^\s<>\"']+", source or "", re.I)
                if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                        or not any(str(v).rstrip(".,);]") == item.rstrip(".,);]") for item in source_urls)):
                    out[f] = None; dropped.append(f); continue
            out[f] = v; out[f + "_quote"] = quote
        else:
            out[f] = None
            if v: dropped.append(f)
    for f in ("agency", "research_area", "instrument"): out[f] = obj.get(f)
    out["dropped_fields"], out["needs_review"] = dropped, int(bool(dropped))
    return out if out["title"] else None

class BudgetExceeded(Exception):
    """Raised by safety.BudgetedLLM; never swallowed by retry logic."""

def est_tokens(s): return max(1, len(s or "") // 4)

def extract_call(llm, text, on_usage=None, max_chars=12000):
    """Returns (record|None, error|None). on_usage(prompt, completion, meta, outcome) fires on EVERY attempt."""
    err, text = None, (text or "")[:max_chars]
    for attempt in range(2):
        prompt = (REPAIR if attempt else "") + PROMPT + text
        try:
            out = llm(prompt); raw, meta = out if isinstance(out, tuple) else (out, None)
        except BudgetExceeded: raise
        except Exception as e:
            err = f"llm_error:{e}"
            if on_usage: on_usage(prompt, "", None, "error")
            continue
        try:
            obj = _parse(raw)
        except Exception as e:
            err = f"json_error:{e}"
            if on_usage: on_usage(prompt, raw, meta, "invalid_json")
            continue
        if on_usage: on_usage(prompt, raw, meta, "ok")
        if isinstance(obj, dict) and not obj.get("title"): return None, "not_a_call"
        rec = validate(obj, text)
        return (rec, None) if rec else (None, "no_supported_title")
    return None, err
