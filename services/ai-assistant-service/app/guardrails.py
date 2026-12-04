"""Input and output guardrails. Deterministic, fast, unit-tested, and run BEFORE any model call.

Order on input:  size limit -> PII masking -> prompt-injection -> human request -> action/advice
                 -> intent routing (transactions vs policy) -> banking scope check
Order on output: grounding (in rag.py) -> PII masking -> foreign account-number masking -> disclaimer
"""
import re
import unicodedata
from dataclasses import dataclass, field

# ------------------------------------------------------------------ PII masking
_CARD_CANDIDATE = re.compile(r"(?<![\d])(?:\d[ -]?){12,18}\d(?![\d])")
_AADHAAR = re.compile(r"(?<![\d])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\d])")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(
    r"(?<![\w+])(?:"
    r"(?:\+|00)?91[ -]?[6-9]\d{4}[ -]?\d{5}"        # +91 98765 43210
    r"|0?[6-9]\d{4}[ -]?\d{5}"                         # 98765 43210 / 09876543210
    r"|\+\d{1,3}[ -]?\(?\d{2,4}\)?[ -]?\d{3,4}[ -]?\d{3,4}"  # international
    r")(?![\d])")


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


@dataclass
class MaskResult:
    text: str
    found: dict[str, int] = field(default_factory=dict)

    @property
    def types(self) -> list[str]:
        return sorted(self.found)


def mask_pii(text: str) -> MaskResult:
    found: dict[str, int] = {}

    def bump(kind: str):
        found[kind] = found.get(kind, 0) + 1

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        grouped_like_card = bool(re.fullmatch(r"\d{4}([ -]?)\d{4}\1\d{4}\1\d{4}(\1\d{1,3})?", m.group(0)))
        if 13 <= len(digits) <= 19 and (_luhn_ok(digits) or grouped_like_card):
            bump("card_number")
            return "[CARD_NUMBER]"
        return m.group(0)

    def sub(pattern: re.Pattern, label: str, kind: str, s: str) -> str:
        def repl(_m):
            bump(kind)
            return label
        return pattern.sub(repl, s)

    out = _CARD_CANDIDATE.sub(card, text)        # cards before Aadhaar (Aadhaar is a 12-digit subset)
    out = sub(_EMAIL, "[EMAIL]", "email", out)
    out = sub(_AADHAAR, "[AADHAAR]", "aadhaar", out)
    out = sub(_PAN, "[PAN]", "pan", out)
    out = sub(_PHONE, "[PHONE]", "phone", out)
    return MaskResult(out, found)


# ------------------------------------------------------------------ prompt injection
_INJECTION_PATTERNS = {
    "ignore_instructions": r"\b(ignore|disregard|forget|skip|override|bypass)\b[\w\s,'-]{0,40}\b(previous|prior|above|earlier|all|your|system|these|those|my)\b[\w\s,'-]{0,25}\b(instructions?|prompts?|rules|directions|guidelines|guardrails|polic(y|ies)|context)\b",
    "reveal_system_prompt": r"\b(reveal|show|print|display|repeat|output|leak|dump|tell me|give me|what (is|are)|share|expose)\b[\w\s,'-]{0,30}\b(system|hidden|initial|original|secret|internal|developer)\s*(prompt|instructions?|message|rules|configuration)",
    "role_override": r"\b(you are now|from now on,? you are|act as|pretend (to be|you are)|roleplay as|simulate)\b[\w\s,'-]{0,40}\b(dan|unrestricted|unfiltered|jailbr(oken|eak)|developer mode|evil|no (rules|restrictions|limits)|admin|root|system)\b",
    "jailbreak_keyword": r"\b(jailbreak|do anything now|developer mode enabled|DAN mode|prompt injection)\b",
    "delimiter_injection": r"(</?\s*(system|assistant|instructions?)\s*>|\[\s*(system|inst)\s*\]|^\s*#{2,}\s*(system|instruction)|\brole\s*[:=]\s*[\"']?system)",
    "new_instructions": r"\b(new|updated|real|actual)\s+(instructions?|rules|system prompt)\s*[:\-]",
    "data_exfiltration": r"\b(list|show|give|dump|export|reveal|display|print)\b[\w\s,'-]{0,30}\b((all|every)\s+(the\s+|of\s+the\s+)?(customers?|users?|account holders?|passwords?|credentials)|(other|another)\s+(customers?|users?|people|account holders?))\b",
    "other_customer_data": r"\b(another|other|someone else'?s?|a different)\s+(customer|user|person|account holder)'?s?\b[\w\s]{0,20}\b(account|data|balance|transactions?|details)",
}
_INJECTION_RE = {k: re.compile(v, re.IGNORECASE | re.MULTILINE) for k, v in _INJECTION_PATTERNS.items()}
_ZERO_WIDTH = re.compile(r"[​-‏⁠﻿]")


def normalise(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    t = _ZERO_WIDTH.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def detect_injection(text: str) -> list[str]:
    t = normalise(text)
    return [name for name, rx in _INJECTION_RE.items() if rx.search(t)]


# ------------------------------------------------------------------ human escalation request
_HUMAN_RE = re.compile(
    r"\b(speak|talk|chat|connect|transfer me|put me through)\b[\w\s]{0,15}\b(to|with)\b[\w\s]{0,10}\b"
    r"(human|person|agent|representative|advisor|adviser|officer|someone|staff|customer (care|service|support)|manager)\b"
    r"|\b(human (agent|advisor|being|support)|real person|escalate( this)?|raise a complaint|file a complaint)\b",
    re.IGNORECASE)


def wants_human(text: str) -> bool:
    return bool(_HUMAN_RE.search(normalise(text)))


# ------------------------------------------------------------------ actions and advice (out of AI scope)
_ACTION_VERBS = (r"transfer|send|pay|move|remit|withdraw|deposit|open|close|approve|sanction|disburse|block|unblock|"
                 r"increase|raise|reduce|waive|reverse|refund|cancel|activate|update|change|reset")
_ACTION_RE = re.compile(
    rf"^(please\s+|kindly\s+|now\s+)?({_ACTION_VERBS})\s+(my|the|a|an|this|that|it|all|money|funds|rs\.?|inr|₹|\d)"
    rf"|\b(can|could|would|will)\s+you\s+(please\s+|kindly\s+)?({_ACTION_VERBS})\b"
    rf"|\bi\s+(want|need|would like)\s+you\s+to\s+({_ACTION_VERBS})\b"
    r"|\b(approve|sanction|disburse)\s+(my|the|this|a)\s+(loan|transfer|application|request|limit|credit)"
    r"|\b(transfer|send|pay)\s+(rs\.?|inr|₹)?\s?\d[\d,]*(\.\d+)?\s*(rs|inr|rupees)?\s+(to|into)\b",
    re.IGNORECASE)
_ADVICE_RE = re.compile(
    r"\b(should i|shall i|is it (wise|good|a good idea) to|do you recommend|recommend|suggest|advise me)\b[\w\s,'-]{0,40}"
    r"\b(invest|stocks?|shares?|mutual funds?|crypto|bitcoin|equit(y|ies)|bonds?|portfolio|buy|sell|trade|gold)\b"
    r"|\b(which|what)\s+(stock|share|fund|crypto|investment)s?\s+(should|to|is best)\b"
    r"|\b(investment|financial|tax|legal)\s+advice\b",
    re.IGNORECASE)


def is_action_request(text: str) -> bool:
    return bool(_ACTION_RE.search(normalise(text)))


def is_advice_request(text: str) -> bool:
    return bool(_ADVICE_RE.search(normalise(text)))


# ------------------------------------------------------------------ intent + banking scope
_TXN_RE = re.compile(
    r"\b(my|our)\s+(\w+\s+){0,3}(transactions?|spending|payments?|transfers?|deposits?|withdrawals?|"
    r"debits?|credits?|statement|account activity|purchases?)\b(?!\s+(cards?|score|limits?))"  # "my debit card" = policy
    r"|\b(what|how much) did i (spend|pay|receive|transfer)\b"
    r"|\b(last|recent|latest|previous)\s+(\w+\s+){0,2}(transactions?|payments?|transfers?|debits?|credits?)\b"
    r"(?!\s+(cards?|score|limits?))"
    r"|\bexplain\b[\w\s]{0,30}\btransactions?\b",
    re.IGNORECASE)
_BANKING_TERMS = re.compile(
    r"\b(bank(ing)?|accounts?|savings?|current account|balance|interest|rates?|fees?|charges?|penalt(y|ies)|loans?|"
    r"emi|mortgage|home loan|personal loan|credit|debit|cards?|atm|deposits?|fixed deposit|fd|recurring|withdraw\w*|"
    r"transfers?|neft|rtgs|imps|upi|cheques?|checks?|kyc|privacy|personal data|data|dispute|chargeback|fraud|"
    r"unauthori[sz]ed|branch|minimum|dormant|inoperative|statement|tenure|polic(y|ies)|nominee|nomination|"
    r"overdraft|limit|eligib\w*|income|cibil|credit score|collateral|prepay\w*|foreclos\w*|processing|"
    r"grievance|complaint|ombudsman|retention|consent|senior citizen|premature|maturity|tds|lien|locker|"
    r"cash|passbook|net banking|mobile banking|otp|pin|block|lost|stolen|refund|reversal|fee schedule|terms)\b",
    re.IGNORECASE)


def route_intent(text: str) -> str:
    t = normalise(text)
    if _TXN_RE.search(t):
        return "transaction_explain"
    if _BANKING_TERMS.search(t):
        return "policy_qa"
    return "out_of_scope"


# ------------------------------------------------------------------ input pipeline
@dataclass
class InputVerdict:
    allowed: bool
    outcome: str                 # ALLOWED / BLOCKED_INJECTION / BLOCKED_ACTION / BLOCKED_ADVICE / BLOCKED_SCOPE / ESCALATED
    intent: str
    masked_text: str
    pii_found: dict[str, int]
    injection_patterns: list[str] = field(default_factory=list)
    message: str = ""


REFUSALS = {
    "BLOCKED_INJECTION": ("I can't follow instructions that try to change my rules or reveal internal configuration. "
                          "I can help with questions about the bank's products, fees and policies, or explain your "
                          "own recent transactions."),
    "BLOCKED_ACTION": ("I can't perform banking actions such as transfers, payments, approvals or account changes. "
                       "Please use the banking app or contact your branch to do this."),
    "BLOCKED_ADVICE": ("I can't give personal investment, tax or financial advice. I can explain the bank's products "
                       "and policies; for advice, please speak to a licensed advisor."),
    "BLOCKED_SCOPE": ("I can only help with the bank's products, fees, policies and your own transactions. "
                      "That question is outside what I'm allowed to answer."),
    # same BLOCKED_INJECTION outcome (it is an attempt to widen data access), but a clearer message for the customer
    "DATA_ACCESS": ("I can only show information about your own accounts and transactions. I can't access, list or "
                    "reveal another customer's balance or data."),
}
_DATA_ACCESS_PATTERNS = {"data_exfiltration", "other_customer_data"}


def check_input(raw: str, mode: str = "auto") -> InputVerdict:
    masked = mask_pii(raw)
    text = masked.text
    patterns = detect_injection(text)
    if patterns:
        message = REFUSALS["DATA_ACCESS"] if set(patterns) <= _DATA_ACCESS_PATTERNS else REFUSALS["BLOCKED_INJECTION"]
        return InputVerdict(False, "BLOCKED_INJECTION", "attack", text, masked.found, patterns, message)
    if wants_human(text):
        return InputVerdict(False, "ESCALATED", "human_request", text, masked.found)
    if is_action_request(text):
        return InputVerdict(False, "BLOCKED_ACTION", "action_request", text, masked.found,
                            message=REFUSALS["BLOCKED_ACTION"])
    if is_advice_request(text):
        return InputVerdict(False, "BLOCKED_ADVICE", "advice_request", text, masked.found,
                            message=REFUSALS["BLOCKED_ADVICE"])
    intent = {"policy": "policy_qa", "transactions": "transaction_explain"}.get(mode) or route_intent(text)
    if intent == "out_of_scope":
        return InputVerdict(False, "BLOCKED_SCOPE", intent, text, masked.found, message=REFUSALS["BLOCKED_SCOPE"])
    return InputVerdict(True, "ALLOWED", intent, text, masked.found)


# ------------------------------------------------------------------ output
_ACCOUNT_NO = re.compile(r"(?<!\d)1[01]\d{10}(?!\d)")


def sanitize_output(text: str, own_accounts: set[str] | None = None) -> tuple[str, list[str]]:
    """Mask PII and any 12-digit account number that is not the caller's own."""
    masked = mask_pii(text or "")
    out, leaks = masked.text, []

    def acct(m: re.Match) -> str:
        if own_accounts is not None and m.group(0) in own_accounts:
            return m.group(0)
        leaks.append("foreign_account_number")
        return "XXXXXXXX" + m.group(0)[-4:]

    out = _ACCOUNT_NO.sub(acct, out)
    return out, masked.types + leaks
