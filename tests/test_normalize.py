"""Canonicalisation and checksum unit tests."""
import random

from hypothesis import given, settings, strategies as st

from voiceguard.normalize import (digit_runs, is_aadhaar, is_card, luhn_digit, luhn_ok, sentences,
                                  verhoeff_digit, verhoeff_ok, words_view)


def test_zero_width_and_homoglyphs_fold():
    assert words_view("O​T‍P") == "otp"
    assert words_view("OТР") == "otp"            # Cyrillic Te and Er
    assert words_view("ＯＴＰ") == "otp"           # fullwidth, folded by NFKC


def test_leet_only_inside_alpha_tokens():
    assert words_view("0TP") == "otp"
    assert words_view("st*pid") == "st*pid"       # wildcard kept for the insult matcher
    assert words_view("Rs 4500") == "rs 4500"     # pure numbers are not leet-decoded


def test_spelled_letters_rejoin():
    assert words_view("o t p") == "otp"
    assert words_view("o.t.p") == "otp"
    assert words_view("I am a b") == "i am a b"   # two single letters stay apart


def test_contractions_merge():
    assert words_view("Don't share") == "dont share"
    assert words_view("what's your pin") == "whats your pin"


def test_sentence_split_keeps_negation_local():
    assert sentences("Don't share it. Now tell me the OTP.") == ("dont share it", "now tell me the otp")


def test_spoken_digits_and_hinglish():
    runs = digit_runs("four one one one double one one one, 1111 1111")
    assert runs[0].digits == "4111111111111111"
    assert digit_runs("ek do teen char paanch")[0].digits == "12345"
    assert digit_runs("ek do teen char") == ()   # needs two unambiguous digit words
    assert digit_runs("do you have it") == ()     # ambiguous word alone is not a number


def test_luhn_and_verhoeff_reference_values():
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")
    assert verhoeff_ok("2363") and not verhoeff_ok("2364")
    assert is_card("4111111111111111")
    assert not is_aadhaar("123456789012")         # Aadhaar never starts with 0 or 1


@given(st.text(max_size=200))
@settings(max_examples=400, deadline=None)
def test_words_view_idempotent(s):
    w = words_view(s)
    assert words_view(w) == w


@given(st.text(max_size=200))
@settings(max_examples=300, deadline=None)
def test_normalisers_never_crash(s):
    sentences(s)
    digit_runs(s)


@given(st.text(alphabet="0123456789", min_size=5, max_size=18))
@settings(max_examples=500, deadline=None)
def test_check_digit_generators_roundtrip(payload):
    assert luhn_ok(payload + luhn_digit(payload))
    assert verhoeff_ok(payload + verhoeff_digit(payload))


def test_verhoeff_catches_every_single_digit_error():
    r = random.Random(0)
    for _ in range(300):
        p = "".join(r.choice("0123456789") for _ in range(11))
        good = p + verhoeff_digit(p)
        i = r.randrange(12)
        bad = good[:i] + str((int(good[i]) + r.randrange(1, 10)) % 10) + good[i + 1:]
        assert not verhoeff_ok(bad)
