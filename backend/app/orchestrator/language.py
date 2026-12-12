"""Deterministic language detection for AgentDesk customer messages."""

import re
from typing import List, Optional

from app.orchestrator.schemas import LanguageCode


# Arabic/Urdu Unicode ranges:
# U+0600..U+06FF : Arabic (standard Urdu letters)
# U+0750..U+077F : Arabic Supplement (extended Urdu letters)
# U+FB50..U+FDFF : Arabic Presentation Forms-A
# U+FE70..U+FEFF : Arabic Presentation Forms-B
URDU_SCRIPT_REGEX = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]"
)

# Devanagari Unicode range (U+0900..U+097F), e.g. when external STT detects spoken Urdu as Hindi
DEVANAGARI_SCRIPT_REGEX = re.compile(r"[\u0900-\u097F]")

# Standard Latin alphabetic characters
LATIN_REGEX = re.compile(r"[a-zA-Z]")

# Neutral short acknowledgements / digits that should preserve an active session language
_NEUTRAL_SHORT_ACK_WORDS = frozenset(
    {
        "ok",
        "okay",
        "yes",
        "no",
        "yeah",
        "yep",
        "nope",
        "sure",
        "fine",
        "alright",
        "hi",
        "hello",
        "hey",
        "thanks",
        "thank",
        "you",
        "please",
        "done",
        "good",
        "great",
        "hmm",
    }
)

# Roman Urdu grammatical particles, question words, auxiliaries, and common vocabulary
# Distinct from standard English words to avoid false positives.
ROMAN_URDU_WORDS_REGEX = re.compile(
    r"\b(?:"
    r"kya|kyun|kyu|kyoon|kab|kahan|kaha|kidhar|kaise|kese|kesay|kaun|kon|konsa|konsi|kaunsa|kaunsi|"
    r"kitna|kitne|kitni|kis|kisi|kisko|kiske|"
    r"hai|hain|hein|hoon|hun|hoga|hogi|hoge|honge|hota|hoti|hote|hona|hone|"
    r"aap|aapka|aapki|aapke|aapko|aapne|apka|apki|apke|apko|apne|"
    r"hum|ham|humara|hamara|humari|hamari|humare|hamare|humein|humen|humne|"
    r"mera|meri|mere|mujhe|mujh|mujhko|maine|tujhe|tumhara|tumhari|woh|yeh|"
    r"nahi|nahin|theek|thik|accha|acha|shukriya|shukria|mehrbani|maazrat|"
    r"chahiye|chaheye|chahye|chahie|chaiye|chahiyay|"
    r"sakta|sakti|sakte|saktey|karwa|karna|karo|karein|karen|karta|karti|karte|kiya|"
    r"karunga|karoonga|karungi|karenge|"
    r"batayein|bataen|batao|btao|btayen|btaiye|bataiye|bataye|batana|samjhao|samjhaein|"
    r"dijiye|bhejo|bhejein|bhejen|dikhao|dikhaein|dikhayein|"
    r"khulta|khulti|khulte|khulega|khulna|chahta|chahti|chahte|"
    r"milna|milta|milti|milte|milega|milegi|milenge|lena|leni|lene|lenge|dena|deni|dene|denge|"
    r"parhna|padhna|kitaab|kitab|kitaabein|kitaben|qeemat|keemat|daam|paisay|paise|rupay|rupaye|"
    r"bhai|sahab|janaab|janab|yaar|kuch|sab|bohat|bahut|zyada|thora|thori|abhi|phir|lekin|magar|agar|warna|yaani|yani|"
    r"baje|kal|aaj|parso|subah|shaam|dopahar|auqat|rabta|pasandeeda|madad|zariye|shamil|khidmaat|pata|"
    r"ji|jee|haan|hanji|bilkul|zaroor|zarur|pakka|manzoor|waqt|mulaqat|mulaqaat|tarikh|tareekh|"
    r"karwaein|karwayein|kijiye|mangal|budh|jumerat|jumma|hafta|itwar|"
    r"assalam|walaikum|waalaikum|alaikum|salam|khuda|allah|hafiz|aur|bhi"
    r")\b",
    re.IGNORECASE,
)

# Roman Urdu common collocations and phrases
ROMAN_URDU_PHRASES_REGEX = re.compile(
    r"(?:"
    r"\bap\s+(?:ka|ki|ke|ko|se|ne)\b|"
    r"\b(?:ap|aap|hum|ham)\s+(?:ke|ki|ka|ko|se|ne|bhi|log)\b|"
    r"\b(?:mein|main)\s+(?:chahiye|chahta|chahti|hoon|hun|na|se|ko|ne|par|pe)\b|"
    r"\b(?:ki|ke|ka|ko)\s+(?:book|books|class|price|fees|timing|timings|details|information|location|address|appointment|kitab|kitaab|qeemat|keemat)\b|"
    r"\b(?:kitab|kitaab|book|books|price|class|timing)\s+(?:chahiye|chahye|hai|hain|mil|milegi|milega|bata|batao|batayein|kitni|kitne|ka|ki|ke)\b|"
    r"\bmil\s+(?:sakta|sakti|sakte|gaya|raha|rahi|jae|jayega|jayegi)\b|"
    r"\bbarah[- ]?e[- ]?karam\b|"
    r"\bkar\s+(?:dein|den|do)\b|"
    r"\bke\s+(?:sath|baad|liye|liyay|baare|bare|paas|pas)\b|"
    r"\bki\s+(?:waja|taraf)\b"
    r")",
    re.IGNORECASE,
)


def contains_devanagari(text: str) -> bool:
    """Returns True if text contains Devanagari characters (e.g. Hindi STT output for Urdu speech)."""
    return bool(text and DEVANAGARI_SCRIPT_REGEX.search(text))


def has_explicit_roman_urdu(text: str) -> bool:
    """Returns True if Latin text contains explicit Roman Urdu words or phrases."""
    if not text:
        return False
    return bool(ROMAN_URDU_WORDS_REGEX.search(text) or ROMAN_URDU_PHRASES_REGEX.search(text))


def is_neutral_or_short_ack(text: str) -> bool:
    """Returns True for digits/punctuation or short acknowledgements that lack clear language switch signals."""
    if not text or not text.strip():
        return True
    if URDU_SCRIPT_REGEX.search(text) or DEVANAGARI_SCRIPT_REGEX.search(text) or has_explicit_roman_urdu(text):
        return False
    latin_words = [w.lower() for w in re.findall(r"[a-zA-Z]+", text)]
    if not latin_words:
        return True
    if len(latin_words) <= 2 and all(w in _NEUTRAL_SHORT_ACK_WORDS for w in latin_words):
        return True
    return False


def _resolve_priority_fallback(
    language_priority: Optional[List[str]] = None,
) -> LanguageCode:
    """Resolves language code from the configured priority list or defaults to EN."""
    if language_priority:
        for item in language_priority:
            normalized = str(item).lower().strip()
            if normalized in (LanguageCode.EN.value, "english"):
                return LanguageCode.EN
            if normalized in (LanguageCode.UR.value, "urdu"):
                return LanguageCode.UR
            if normalized in (
                LanguageCode.MIXED.value,
                "roman_ur",
                "roman_urdu",
                "roman-urdu",
            ):
                return LanguageCode.MIXED
    return LanguageCode.EN


def detect_language(
    text: str,
    language_priority: Optional[List[str]] = None,
) -> LanguageCode:
    """Deterministically detects customer interaction language.

    Detection strategy:
    1. If the text contains native Urdu/Arabic script:
       - If predominantly Urdu script (isolated Latin terms/acronyms like 'AgentDesk' or 'RAG'), returns `LanguageCode.UR`.
       - If both scripts are substantially present (multi-word code-switching), returns `LanguageCode.MIXED`.
    2. If the text contains Latin characters:
       - Checks for distinct Roman Urdu tokens and collocations.
       - If matched, returns `LanguageCode.MIXED`.
       - Otherwise, returns `LanguageCode.EN`.
    3. If the text contains no recognizable linguistic script (e.g. whitespace, numbers, symbols):
       - Falls back to the first supported language in `language_priority`.
       - Defaults to `LanguageCode.EN` if no priority matches.

    Args:
        text: Customer message string.
        language_priority: Optional ordered list of preferred language codes (e.g. ["ur", "en"]).

    Returns:
        LanguageCode (EN, UR, or MIXED).
    """
    if not text:
        return _resolve_priority_fallback(language_priority)

    urdu_chars = len(URDU_SCRIPT_REGEX.findall(text))
    latin_chars = len(LATIN_REGEX.findall(text))
    total_linguistic = urdu_chars + latin_chars

    # Case 1: No linguistic characters (only numbers, whitespace, or punctuation)
    if total_linguistic == 0:
        return _resolve_priority_fallback(language_priority)

    # Case 2: Urdu script characters detected
    if urdu_chars > 0:
        if latin_chars == 0:
            return LanguageCode.UR
        # Both scripts present: check if Latin is just isolated terms/brand names vs multi-word code-switching
        latin_words = re.findall(r"[a-zA-Z]+", text)
        if len(latin_words) > 2 or (len(latin_words) >= 2 and latin_chars >= 10):
            return LanguageCode.MIXED
        if urdu_chars >= latin_chars:
            return LanguageCode.UR
        return LanguageCode.MIXED

    # Case 3: Pure Latin script — distinguish Roman Urdu / Mixed from English
    if ROMAN_URDU_WORDS_REGEX.search(text) or ROMAN_URDU_PHRASES_REGEX.search(text):
        return LanguageCode.MIXED

    return LanguageCode.EN
