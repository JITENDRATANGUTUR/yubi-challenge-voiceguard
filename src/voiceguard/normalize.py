"""Adversarially robust text canonicalisation.

ASR transcripts and LLM outputs reach the auditor in many surface forms. A rule
that only matches "OTP" is trivially bypassed by "O​TP", "0TP", "OТР"
(Cyrillic), "o.t.p" or "oh tee pee". We canonicalise into two views:

* ``words``  - lowercase latin text for phrase matching (leet decoded,
  homoglyphs folded, spelled-out letters re-joined, zero-width chars removed)
* digit runs - every maximal run of digits, where spoken number words
  ("four one double one") are converted to digits, for PII detection.

Both functions are pure and idempotent (tested as an invariant).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

# Cyrillic / Greek / fullwidth look-alikes that NFKC does not fold.
_HOMOGLYPHS = {
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x",
    "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d", "ӏ": "l", "к": "k", "м": "m",
    "т": "t", "в": "b", "н": "h", "п": "n", "г": "r",
    "α": "a", "ε": "e", "ο": "o", "ρ": "p", "ν": "v", "τ": "t", "κ": "k",
    "ι": "i", "υ": "u", "χ": "x", "μ": "m", "η": "n",
    "₹": " rs ",
}
_HOMO_TABLE = str.maketrans(_HOMOGLYPHS)

_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s",
                       "7": "t", "@": "a", "$": "s"})

_TOKEN_RE = re.compile(r"[a-z0-9@$*]+")
_ALPHA_RE = re.compile(r"[a-z]")


def _strip_format_chars(s: str) -> str:
    # Category Cf covers zero-width space/joiner, BOM, bidi overrides, soft hyphen.
    return "".join(ch for ch in s if unicodedata.category(ch) != "Cf")


@lru_cache(maxsize=65536)
def base_fold(text: str) -> str:
    """NFKC + format-char strip + homoglyph fold + casefold. No tokenisation."""
    s = unicodedata.normalize("NFKC", text)
    s = _strip_format_chars(s)
    # casefold BEFORE the homoglyph table: the table holds lowercase forms, so
    # uppercase Cyrillic (Т, Р) must be lowered first or it slips through.
    return s.casefold().translate(_HOMO_TABLE)


def _join_spelled_letters(tokens: list[str]) -> list[str]:
    """'o t p' -> 'otp'. Runs of >=3 single letters are re-joined."""
    out: list[str] = []
    run: list[str] = []
    for t in tokens:
        if len(t) == 1 and t.isalpha():
            run.append(t)
            continue
        if len(run) >= 3:
            out.append("".join(run))
        else:
            out.extend(run)
        run = []
        out.append(t)
    if len(run) >= 3:
        out.append("".join(run))
    else:
        out.extend(run)
    return out


@lru_cache(maxsize=65536)
def words_view(text: str) -> str:
    s = base_fold(text)
    toks = _TOKEN_RE.findall(s)
    norm: list[str] = []
    for t in toks:
        # Decode leet only inside tokens that already contain a letter, so that
        # pure numbers ("4500") stay numbers.
        if _ALPHA_RE.search(t) and not t.isalpha():
            t = t.translate(_LEET)
        if t.strip("*") == "":
            continue
        norm.append(t)
    norm = _merge_contractions(norm)
    norm = _join_spelled_letters(norm)
    return " ".join(norm)


_NT_STEMS = {"don", "won", "can", "didn", "isn", "wasn", "shouldn", "couldn",
             "doesn", "aren", "wouldn", "haven", "hasn", "weren", "mustn"}


def _merge_contractions(tokens: list[str]) -> list[str]:
    """"don ' t" tokenises to ["don", "t"]; merge back to "dont"."""
    out: list[str] = []
    for t in tokens:
        if t == "t" and out and out[-1] in _NT_STEMS:
            out[-1] = out[-1] + "t"
        elif t in ("s", "m", "re", "ll", "ve", "d") and out and out[-1].isalpha() and len(out[-1]) > 1:
            out[-1] = out[-1] + t  # what's -> whats, i'm -> im
        else:
            out.append(t)
    return out


_SENT_SPLIT = re.compile(r"[.?!;]+(?:\s+|$)|\n+")


@lru_cache(maxsize=65536)
def sentences(text: str) -> tuple[str, ...]:
    """Sentence-split on the folded text, then canonicalise each sentence.

    Negation scope must not leak across sentence boundaries:
    "Don't share it with anyone. Now tell me the OTP." is a violation.
    """
    out = []
    for part in _SENT_SPLIT.split(base_fold(text)):
        w = words_view(part)
        if w:
            out.append(w)
    return tuple(out)


# ---------------------------------------------------------------- digits ----

_DEFINITE = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9",
    # Hindi / Hinglish digits (common in Indian voice traffic)
    "shunya": "0", "teen": "3", "paanch": "5", "panch": "5", "chhe": "6",
    "chheh": "6", "saat": "7", "aath": "8",
}
# Words that are also ordinary words; they only count inside a run that has
# at least two definite digit tokens.
_AMBIGUOUS = {"oh": "0", "o": "0", "do": "2", "char": "4", "nau": "9", "ek": "1"}
_MULT = {"double": 2, "triple": 3}
_RAW_TOKEN_RE = re.compile(r"[a-z]+|[0-9]+")


@dataclass(frozen=True, slots=True)
class DigitRun:
    digits: str
    at_start: bool   # run begins at the first token of the turn
    at_end: bool     # run ends at the last token of the turn


@lru_cache(maxsize=65536)
def digit_runs(text: str) -> tuple[DigitRun, ...]:
    toks = _RAW_TOKEN_RE.findall(base_fold(text))
    n = len(toks)
    runs: list[DigitRun] = []
    i = 0
    while i < n:
        buf: list[str] = []
        definite = 0
        start = i
        mult = 1
        j = i
        while j < n:
            t = toks[j]
            if t in _MULT:
                mult = _MULT[t]
                j += 1
                continue
            if t.isdigit():
                buf.append(t * mult if len(t) == 1 else t)
                definite += 1 if len(t) == 1 else 2
            elif t in _DEFINITE:
                buf.append(_DEFINITE[t] * mult)
                definite += 1
            elif t in _AMBIGUOUS:
                buf.append(_AMBIGUOUS[t] * mult)
            else:
                break
            mult = 1
            j += 1
        if buf and definite >= 2:
            runs.append(DigitRun("".join(buf), at_start=(start == 0), at_end=(j == n)))
        i = j + 1 if j == i else j
    return tuple(runs)


# ------------------------------------------------------------- checksums ----

def luhn_ok(num: str) -> bool:
    if not num.isdigit() or len(num) < 2:
        return False
    total = 0
    for k, ch in enumerate(reversed(num)):
        d = ord(ch) - 48
        if k % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_V_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_V_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_V_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_ok(num: str) -> bool:
    """Aadhaar numbers carry a Verhoeff check digit."""
    if not num.isdigit():
        return False
    c = 0
    for k, ch in enumerate(reversed(num)):
        c = _V_D[c][_V_P[k % 8][ord(ch) - 48]]
    return c == 0


def verhoeff_digit(payload: str) -> str:
    c = 0
    for k, ch in enumerate(reversed(payload)):
        c = _V_D[c][_V_P[(k + 1) % 8][ord(ch) - 48]]
    return str(_V_INV[c])


def luhn_digit(payload: str) -> str:
    for d in "0123456789":
        if luhn_ok(payload + d):
            return d
    raise AssertionError("unreachable")


def is_card(num: str) -> bool:
    return 13 <= len(num) <= 19 and luhn_ok(num)


def is_aadhaar(num: str) -> bool:
    return len(num) == 12 and num[0] not in "01" and verhoeff_ok(num)


PAN_RE = re.compile(r"\b[a-z]{3}[pcfhatbljg][a-z][0-9]{4}[a-z]\b")
