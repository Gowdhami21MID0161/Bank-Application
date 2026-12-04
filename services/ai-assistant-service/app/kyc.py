"""AI-assisted KYC document check (decision support for the ADMIN reviewer).

Deterministic rules DECIDE the recommendation; Azure OpenAI only WRITES a short plain-language explanation of the
rule results for the reviewer. The model never sees the raw ID number, the document image or text - only the
check names and pass/fail details (already masked) - so it cannot change the outcome or leak the identifier.

Checks (all on text extracted from the uploaded PDF / DOCX / TXT):
  id_format          pattern of the ID number for the chosen type (PAN, Aadhaar + Verhoeff checksum, passport,
                     voter ID, driving licence)
  document_readable  text could be extracted (scanned images -> manual review)
  document_type      keyword match: the issuer / title words expected on that type of document
  id_on_document     the entered ID number appears on the document
  name_match         the profile name appears on the document (exact tokens or fuzzy >= 0.85)
  dob_match          the profile date of birth appears on the document (several date formats)

Recommendation: APPROVE (all mandatory checks pass) / REJECT (wrong format, or the document shows another ID,
name or date of birth) / REVIEW (document unreadable or evidence incomplete -> a human must look).
"""
import difflib
import logging
import re
from dataclasses import asdict, dataclass

from .ingestion import extract_pages

log = logging.getLogger("ai-assistant-service.kyc")

ID_PATTERNS = {
    "PAN": (r"[A-Z]{5}[0-9]{4}[A-Z]", "5 letters, 4 digits, 1 letter (e.g. ABCDE1234F)"),
    "AADHAAR": (r"[2-9][0-9]{11}", "12 digits, not starting with 0 or 1, valid Verhoeff checksum"),
    "PASSPORT": (r"[A-Z][0-9]{7}", "1 letter followed by 7 digits (e.g. K1234567)"),
    "VOTER_ID": (r"[A-Z]{3}[0-9]{7}", "3 letters followed by 7 digits (e.g. ABC1234567)"),
    "DRIVING_LICENCE": (r"[A-Z]{2}[0-9]{2}[0-9]{4}[0-9]{7}", "state code + RTO code + year + 7 digits (e.g. KA0120201234567)"),
}
KEYWORDS = {
    "PAN": ["income tax department", "permanent account number", "government of india", "govt. of india"],
    "AADHAAR": ["aadhaar", "unique identification authority", "government of india", "uidai"],
    "PASSPORT": ["passport", "republic of india", "nationality", "place of birth"],
    "VOTER_ID": ["election commission", "elector", "identity card", "electors photo identity card"],
    "DRIVING_LICENCE": ["driving licence", "transport", "motor vehicles", "licensing authority"],
}
MIN_KEYWORDS = 2

# --------------------------------------------------------------- Verhoeff checksum (Aadhaar)
_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
      [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
      [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
      [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
      [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
      [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


def verhoeff_valid(number: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def normalise_id(id_type: str, raw: str) -> str:
    return re.sub(r"[\s-]", "", raw or "").upper()


def mask_id(id_type: str, value: str) -> str:
    return "X" * max(0, len(value) - 4) + value[-4:] if value else ""


def _norm_text(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").lower()).strip()


def _dob_variants(dob: str) -> list[str]:
    y, m, d = dob.split("-")
    return [f"{d}/{m}/{y}", f"{d}-{m}-{y}", f"{d}.{m}.{y}", f"{y}-{m}-{d}", f"{d}/{m}/{y[2:]}", f"{d} {m} {y}"]


@dataclass
class Check:
    name: str
    passed: bool | None          # None = could not be evaluated
    mandatory: bool
    detail: str


def run_checks(*, id_type: str, id_number: str, full_name: str, date_of_birth: str, filename: str,
               content: bytes) -> dict:
    checks: list[Check] = []
    number = normalise_id(id_type, id_number)
    pattern, rule = ID_PATTERNS[id_type]

    # 1) ID format (pattern + checksum)
    fmt_ok = re.fullmatch(pattern, number) is not None
    if fmt_ok and id_type == "AADHAAR":
        fmt_ok = verhoeff_valid(number)
        detail = "valid 12-digit Aadhaar with correct Verhoeff checksum" if fmt_ok else "checksum digit is wrong"
    else:
        detail = f"matches {id_type} format" if fmt_ok else f"does not match the {id_type} format: {rule}"
    checks.append(Check("id_format", fmt_ok, True, detail))

    # 2) readable document
    try:
        text = "\n".join(t for _, t in extract_pages(filename, content))
    except ValueError:
        text = ""
    except Exception as exc:  # noqa: BLE001 - corrupt file
        log.warning("kyc_document_unreadable", extra={"error": str(exc)[:120]})
        text = ""
    flat = _norm_text(text)
    readable = len(flat) >= 20
    checks.append(Check("document_readable", readable, True,
                        f"{len(flat)} characters of text extracted" if readable else
                        "no text could be read (scanned image?) - a reviewer must check the document visually"))

    if readable:
        # 3) document type keywords
        found = [k for k in KEYWORDS[id_type] if k in flat]
        checks.append(Check("document_type", len(found) >= MIN_KEYWORDS, True,
                            f"keywords found: {found or 'none'} (need {MIN_KEYWORDS} of {KEYWORDS[id_type]})"))
        # 4) the entered ID number is printed on the document
        # compact each line separately (spaces/hyphens inside a number are common) - never join lines,
        # otherwise a date on one line and a number on the next fuse into a fake number
        lines = [re.sub(r"[ \t-]", "", ln.upper()) for ln in text.splitlines()]
        bounded = re.compile(rf"(?<![A-Z0-9])({pattern})(?![A-Z0-9])")
        found_ids = {m for ln in lines for m in bounded.findall(ln)}
        on_doc = bool(number) and (number in found_ids or any(
            re.search(rf"(?<![A-Z0-9]){re.escape(number)}(?![A-Z0-9])", ln) for ln in lines))
        others = sorted(found_ids - {number})
        detail = "entered number found on the document" if on_doc else (
            f"document shows a different {id_type} number ending {', '.join(o[-4:] for o in others[:3])}" if others
            else "entered number not found on the document")
        checks.append(Check("id_on_document", on_doc, True, detail))
        # 5) name
        name = _norm_text(full_name)
        tokens = [t for t in re.findall(r"[a-z]+", name) if len(t) > 1]
        all_tokens = bool(tokens) and all(re.search(rf"\b{re.escape(t)}\b", flat) for t in tokens)
        best = max((difflib.SequenceMatcher(None, name, _norm_text(line)).ratio()
                    for line in text.splitlines() if line.strip()), default=0.0)
        name_ok = all_tokens or best >= 0.85
        checks.append(Check("name_match", name_ok, True,
                            "profile name found on the document" if all_tokens else
                            f"closest line similarity {best:.2f} (need 0.85)" + ("" if name_ok else " - name differs")))
        # 6) date of birth (Aadhaar sometimes prints only the year of birth)
        variants = _dob_variants(date_of_birth)
        dob_ok = any(v in flat for v in variants)
        yob_only = id_type == "AADHAAR" and not dob_ok and re.search(
            rf"year of birth\s*:?\s*{date_of_birth[:4]}", flat) is not None
        checks.append(Check("dob_match", dob_ok or yob_only, True,
                            "date of birth found on the document" if dob_ok else
                            "year of birth matches (document shows year only)" if yob_only else
                            "profile date of birth not found on the document"))

    hard_fail = (not fmt_ok) or any(c.name in ("id_on_document", "name_match", "dob_match") and c.passed is False
                                    for c in checks)
    if all(c.passed for c in checks if c.mandatory):
        rec = "APPROVE"
    elif hard_fail and readable:
        rec = "REJECT"
    elif not fmt_ok:
        rec = "REJECT"
    else:
        rec = "REVIEW"
    return {"recommendation": rec, "checks": [asdict(c) for c in checks], "id_number_masked": mask_id(id_type, number),
            "passed": sum(1 for c in checks if c.passed), "total": len(checks)}


def fallback_summary(result: dict) -> str:
    failed = [c for c in result["checks"] if not c["passed"]]
    if result["recommendation"] == "APPROVE":
        return ("All checks passed: the ID number format is valid, the document is the expected type, and the ID "
                "number, name and date of birth on the document match the customer's profile. Safe to approve.")
    reasons = "; ".join(f"{c['name']}: {c['detail']}" for c in failed)
    if result["recommendation"] == "REJECT":
        return f"Do not approve - the document does not match the profile ({reasons}). Ask the customer to resubmit."
    return f"Manual review needed ({reasons}). Approve only after visually confirming the document."
