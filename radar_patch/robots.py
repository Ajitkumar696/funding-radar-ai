"""Per-URL robots + host allow-list. Unknown never means allowed."""
import urllib.robotparser as rp
import re
from urllib.parse import urlparse, urlsplit, urlunsplit

UA = "FundingRadarBot/1.0"

def _default_fetch(base, verify=True):
    import requests
    try:
        r = requests.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=10, verify=verify)
        return r.status_code, r.text
    except requests.exceptions.SSLError: return "ssl_error", ""
    except Exception: return "error", ""

def host_of(url): return (urlparse(url).hostname or "").lower()

def host_allowed(url, listing_url, extra_hosts=()):
    h = host_of(url)
    allowed = {host_of(listing_url), *[x.lower() for x in extra_hosts]} - {""}
    return any(h == a or h.endswith("." + a) for a in allowed)

def robots_can_fetch(parser, useragent, url):
    """Combine matching user-agent groups and honor the most specific path rule."""
    if parser.disallow_all:
        return False
    if parser.allow_all:
        return True
    if not parser.last_checked:
        return False

    product = str(useragent).split("/", 1)[0].casefold()
    matched_entries = []
    for entry in parser.entries:
        if any(str(agent).casefold() != "*" and str(agent).casefold() in product
               for agent in entry.useragents):
            matched_entries.append(entry)
    if not matched_entries:
        matched_entries = [parser.default_entry] if parser.default_entry else []
    rules = [rule for entry in matched_entries for rule in entry.rulelines]

    parts = urlsplit(url)
    resource = urlunsplit(("", "", parts.path or "/", parts.query, ""))
    resource = rp.normalize_path(resource)
    matches = []
    for rule in rules:
        pattern = rule.path
        terminal = pattern.endswith("$")
        if terminal:
            pattern = pattern[:-1]
        expression = re.escape(pattern).replace(r"\*", ".*")
        if re.match("^" + expression + ("$" if terminal else ""), resource):
            specificity = len(pattern.replace("*", ""))
            matches.append((specificity, bool(rule.allowance)))
    if not matches:
        return True
    most_specific = max(length for length, _allowed in matches)
    return any(allowed for length, allowed in matches if length == most_specific)

class RobotsGate:
    def __init__(self, fetch=_default_fetch, ca_bundles=None):
        self.fetch, self.cache, self.ca = fetch, {}, ca_bundles or {}

    def check(self, url):
        """'allow' | 'deny' | 'unknown'"""
        u = urlparse(url); base = f"{u.scheme}://{u.netloc}"
        if base not in self.cache:
            status, body = self.fetch(base) if base not in self.ca else self.fetch(base, self.ca[base])
            if status in (404, 410):    self.cache[base] = "allow_all"
            elif status == 200:
                p = rp.RobotFileParser(); p.parse(body.splitlines()); self.cache[base] = p
            else:                        self.cache[base] = "unknown"
        c = self.cache[base]
        if c == "allow_all": return "allow"
        if c == "unknown":   return "unknown"
        return "allow" if robots_can_fetch(c, UA, url) else "deny"

def preflight(gate, url, listing_url, extra_hosts=()):
    """Call BEFORE fetching any discovered URL (including external ones)."""
    if not host_allowed(url, listing_url, extra_hosts):
        return "external", "requested_host_not_in_provider_allowlist"
    diagnose = getattr(gate, "diagnose", None)
    if callable(diagnose):
        result = diagnose(url)
        return result["decision"], result["reason"]
    d = gate.check(url)
    return d, {"allow": "robots_rule_allowed", "deny": "robots_rule_disallowed",
               "unknown": "robots_policy_unavailable"}.get(d, "robots_policy_unavailable")
