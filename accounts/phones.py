"""Phone numbers are stored in full, "+9779811111111". People from the same
country may type them without the country code."""
import re

# Country codes are 1 digit (1 and 7), one of these 2-digit ones, or 3 digits.
TWO_DIGIT_CODES = set(
    "20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 "
    "58 60 61 62 63 64 65 66 81 82 84 86 90 91 92 93 94 95 98".split()
)


def country_code(phone):
    """"+9779811111111" → "977". Empty if the number has no country code."""
    match = re.fullmatch(r"\+([1-9]\d{6,14})", phone or "")
    if not match:
        return ""
    digits = match[1]
    if digits[0] in "17":
        return digits[0]
    return digits[:2] if digits[:2] in TWO_DIGIT_CODES else digits[:3]


def possible_numbers(typed, my_phone):
    """Full numbers `typed` can mean for the person with `my_phone`, best first."""
    typed = re.sub(r"[\s().-]", "", str(typed or ""))
    if typed.startswith("00"):              # 00977… is another way to write +977…
        typed = "+" + typed[2:]
    if typed.startswith("+"):
        return [typed]                      # country given: never guess another
    if not re.fullmatch(r"[0-9]+", typed):
        return []
    numbers = []
    code = country_code(my_phone)
    if code:
        if typed.startswith("0"):           # 098… at home is +977 98…
            numbers.append(f"+{code}{typed[1:]}")
        numbers.append(f"+{code}{typed}")
    return numbers + [f"+{typed}", typed]   # country code typed without the +
