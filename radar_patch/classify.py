"""Conservative rule gate before the LLM. False negatives go to review; dates are optional."""
import re
from dataclasses import dataclass

STRONG = re.compile(
    r"(call for (proposals?|applications?|nominations?)|"
    r"invites? (applications?|proposals?)|"
    r"applications? (are |is )?invited|"
    r"invited to submit (a |an )?(letter of intent|loi|concept note|proposals?|applications?)|"
    r"(letter of intent|loi) (is |are )?invited|"
    r"expression of interest|last date (for|of|to)|"
    r"closing date|submission deadline|apply (by|before)|"
    r"submit (your )?(application|proposal))", re.I)
GUIDE = re.compile(
    r"(guidelines?|\bfaqs?\b|user manual|manual|terms and conditions|annual report|"
    r"how to apply|\bsop\b|template|checklist|privacy policy|frequently asked questions|"
    r"applicant handbook|operational procedure)", re.I)
PROG = re.compile(
    r"(about the (scheme|programme|program)|objectives?|salient features|scheme overview|"
    r"eligibility criteria|programme overview|components of the scheme|programme guidelines)", re.I)

@dataclass
class Classification:
    kind: str
    strong: int
    reason: str

def classify(title, text):
    title = title or ""
    body = (text or "")[:6000]
    combined = title + " " + body
    strong = len(STRONG.findall(combined))
    guide_title = bool(GUIDE.search(title))
    guide = len(GUIDE.findall(title + " " + body[:1200]))
    prog = len(PROG.findall(combined))

    # A guidance document must not become a call merely because it mentions a call once.
    if guide_title or (guide >= 1 and strong < 2):
        return Classification("guidance", strong, "guidance wording dominates call signals")
    # A named programme overview is not itself an individual funding call.
    if ("scheme" in title.lower() or "programme" in title.lower()) and strong < 2:
        return Classification("programme_page", strong, "programme title without multiple call signals")
    if strong >= 1:
        return Classification("individual_call", strong, f"{strong} call signal(s)")
    if prog >= 2:
        return Classification("programme_page", strong, "programme overview wording")
    return Classification("other", strong, "no sufficient individual-call signal")
