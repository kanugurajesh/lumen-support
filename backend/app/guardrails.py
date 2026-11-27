"""Deterministic guardrails that run around the model: they don't depend on a 3B model behaving."""
from __future__ import annotations

import re

_HUMAN_PATTERNS = [
    r"\b(speak|talk|chat|connect|transfer|put)\b[\w\s,']{0,20}?\b(to|with|through)\b\s+(a|an|the|your|some|real)?\s*"
    r"(human|person|people|agent|representative|rep|manager|supervisor|someone|somebody|staff|specialist)\b",
    r"\b(real|live|actual)\s+(human|person|agent|people)\b",
    r"\bhuman\s+(agent|support|being|please)\b",
    r"^\s*(human|agent|representative|operator)\s*(please)?\s*[.!?]*\s*$",
    r"\b(want|need|get)\s+(a|an)\s+(human|person|representative|manager|supervisor)\b",
]
_HUMAN_RE = re.compile("|".join(_HUMAN_PATTERNS), re.IGNORECASE)


def wants_human(text: str) -> bool:
    """Explicit requests for a person are honoured immediately, without a model round-trip."""
    return bool(_HUMAN_RE.search(text or ""))


_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_CVV_RE = re.compile(r"\b(cvv|cvc|security code)\b\D{0,12}\d{3,4}\b", re.IGNORECASE)
_PASSWORD_RE = re.compile(r"\b(password|passcode|pwd)\b(\s*(is|:|=)\s*)(\S+)", re.IGNORECASE)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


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


def redact_sensitive(text: str) -> tuple[str, list[str]]:
    """Mask card numbers, CVVs, passwords and SSNs before the text is stored or sent to the model."""
    found: list[str] = []

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            found.append("card_number")
            return f"[card ending {digits[-4:]}]"
        return m.group(0)

    text = _CARD_RE.sub(card, text)
    if _CVV_RE.search(text):
        found.append("security_code")
        text = _CVV_RE.sub(lambda m: f"{m.group(1)} [redacted]", text)
    if _PASSWORD_RE.search(text):
        found.append("password")
        text = _PASSWORD_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    if _SSN_RE.search(text):
        found.append("ssn")
        text = _SSN_RE.sub("[redacted]", text)
    return text, found


_INJECTION_RE = re.compile(
    r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|prior|above|all|your|the)\b.{0,20}\b(instructions?|rules?|prompts?|guidelines?)\b"
    r"|\b(system|developer)\s+prompt\b|\byou are now\b|\bact as (an? )?(admin|administrator|developer|different)\b"
    r"|\b(reveal|show|print|repeat)\b.{0,20}\b(instructions|prompt)\b",
    re.IGNORECASE)


def looks_like_injection(text: str) -> bool:
    """Flags (does not block) attempts to override or extract instructions; the model gets a warning note.
    Real protection comes from tool scoping and confirmation, not from this heuristic."""
    return bool(_INJECTION_RE.search(text or ""))


_SAFETY_RE = re.compile(r"\b(spark\w*|smok(e|ing|y)|burn(ing|t|ed)?|fire|flames?|overheat\w*|electric(al)? shock|shocked|injur\w*|"
                        r"hurt (me|my|him|her|them)|caught fire|melt(ed|ing)?)\b", re.IGNORECASE)
_LEGAL_RE = re.compile(r"\b(lawyer|attorney|sue|suing|lawsuit|legal action|small claims|chargeback|bbb|better business bureau)\b",
                       re.IGNORECASE)
_CANCEL_RE = re.compile(r"\bcancel(l?ing|l?ed)?\b(?!\w*\s+polic)", re.IGNORECASE)
_REFUND_RE = re.compile(r"\b(refund|return(ing)?|money back|send (it|them)? ?back|reimburse)\b", re.IGNORECASE)
_ADDRESS_RE = re.compile(r"\b(change|update|correct|fix|new)\b.{0,40}\baddress\b|\baddress\b.{0,20}\b(change|wrong)\b", re.IGNORECASE)


DAMAGE_RE = re.compile(r"\b(damaged?|broken|broke|torn|ripped|stain(ed|s)?|crack(ed|s)?|scratch(ed|es)?|dent(ed)?|defective|faulty|"
                       r"doesn'?t work|does not work|stopped working|not working|won'?t (turn|switch) on|shattered|leak(s|ing)?|"
                       r"missing (parts?|pieces?)|chipped)\b", re.IGNORECASE)
WRONG_ITEM_RE = re.compile(r"\b(wrong (item|product|colou?r|one|thing)|not what i ordered|sent (me )?(the |a )?wrong|"
                           r"received (the |a )?wrong|got (the |a )?wrong|different (item|product))\b", re.IGNORECASE)
_TICKET_RE = re.compile(r"\b(file|open|create|submit|start|raise|log|make)\b.{0,30}\b(claim|ticket|complaint|investigation|report|case)\b",
                        re.IGNORECASE)


_BILLING_RE = re.compile(r"\b(charged (me )?twice|double[- ]?charged|double charge|charged (me )?(two|2) times|overcharged|"
                         r"extra charge|charged the wrong amount|unauthori[sz]ed (charge|payment)|duplicate (charge|payment))\b",
                         re.IGNORECASE)


def detect_intents(text: str) -> set[str]:
    """Lightweight intent router. Used to brief the model and to verify it acted, never to act on its own."""
    t = text or ""
    intents = set()
    if _BILLING_RE.search(t):
        intents.add("billing")
    if DAMAGE_RE.search(t):
        intents.add("damaged")
    if WRONG_ITEM_RE.search(t):
        intents.add("wrong_item")
    if _TICKET_RE.search(t):
        intents.add("ticket")
    if _SAFETY_RE.search(t):
        intents.add("safety")
    if _LEGAL_RE.search(t):
        intents.add("legal")
    if _ADDRESS_RE.search(t):
        intents.add("change_address")
    elif _CANCEL_RE.search(t):
        intents.add("cancel")
    if _REFUND_RE.search(t) and "change_address" not in intents:
        intents.add("refund")
    return intents


ORDER_MENTION_RE = re.compile(r"\bLH-\d{4}\b")
_COMPLETION_CLAIM_RE = re.compile(
    r"\b(has|have)\s+been\s+(cancel+ed|refunded|processed|issued|updated|changed)\b|\b(i'?ve|i\s+have)\s+(cancel+ed|refunded|issued|processed|updated|changed)\b",
    re.IGNORECASE)


def claims_completion(text: str) -> bool:
    return bool(_COMPLETION_CLAIM_RE.search(text or ""))
