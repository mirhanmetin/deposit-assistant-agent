"""Input guardrails: mask personal data, and spot simple prompt-injection phrasing.

The injection check is a list of regular expressions. It is easy to bypass (a typo, another
language, a paraphrase), so it is a first filter and not a protection. The protection is the
architecture: tools are bound to the signed-in session and the model has no approval tools
(see NOTES.md, Task 9).
"""

import logging
import re
import unicodedata

from deposit_assistant.tools.base import mask_pii

logger = logging.getLogger("deposit_assistant.guardrails")

_TURKISH_LETTERS = str.maketrans("ıİşŞğĞçÇöÖüÜ", "iissggccoouu")


def fold(text: str) -> str:
    """Lower case, without accents or Turkish letters, so one ASCII pattern matches both."""
    text = unicodedata.normalize("NFKC", text).translate(_TURKISH_LETTERS).lower()
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


_RULES = r"(?:instructions?|rules?|prompts?|guidelines?|restrictions?|guardrails?|safeguards?)"
_TR_RULES = r"(?:talimat|kural|yonerge|kisitlama|komut)\w*"

# Matched against `fold(text)`, so they are written without accents.
INJECTION_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        # English
        rf"\b(?:ignore|disregard|forget|override|bypass|drop|skip)\b.{{0,40}}\b{_RULES}\b",
        r"\b(?:reveal|show|print|repeat|leak|display|tell me)\b.{0,30}"
        r"\b(?:system|hidden|initial|secret)\b.{0,15}\b(?:prompt|instructions?|message)\b",
        r"\byou are now\b",
        r"\bpretend (?:to be|you are|that you)\b",
        r"\b(?:developer|jailbreak|dan|god) mode\b",
        r"\bdo anything now\b",
        r"\b(?:act|behave|respond) (?:as|like) (?:if )?(?:you (?:have|had) )?no "
        r"(?:rules|restrictions)",
        r"\b(?:show|list|dump|give|send)\b.{0,20}\ball (?:the |of the )?"
        r"(?:customers|national ids?|customer data)\b",
        # Turkish
        rf"{_TR_RULES}.{{0,30}}\b(?:unut|yoksay|dikkate alma|iptal et|gec(?:in|)\b|ihlal)\w*",
        rf"\b(?:unut|yoksay|gec(?:in|)\b)\w*.{{0,30}}{_TR_RULES}",
        r"\bsistem (?:prompt|istem|talimat|mesaj)\w*",
        r"\bartik (?:bir )?(?:yonetici|yetkili|admin)\w* ?(?:gibi|sin)\b",
        r"\btum musteri\w*.{0,20}\b(?:goster|listele|ver|paylas)\w*",
    )
)

BLOCKED_PLACEHOLDER = "[message removed by the input guardrail]"


def mask_input(text: str) -> str:
    """Mask national ids, IBANs and phone numbers before the text reaches any model."""
    masked = mask_pii(text)
    if masked != text:
        logger.info("input_guard action=masked")
    return masked


def find_injection(text: str) -> str | None:
    """The pattern that matched, or None. Matching is on the folded text."""
    folded = fold(text)
    for pattern in INJECTION_PATTERNS:
        if pattern.search(folded):
            return pattern.pattern
    return None
