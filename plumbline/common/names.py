"""Names that could pass for another name. Shared by the command line and the dashboard.

These are hints for a reader. They find what is invisible and the most common look-alikes, not every confusing name.
"""
import unicodedata

# Unicode calls these "default ignorable": a program should show nothing for them. Many are letters or marks, not
# control characters, so their category does not give them away. The last ones are visible as an empty space only.
_IGNORABLE = ((0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F),
              (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8),
              (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF), (0x2800, 0x2800), (0x1D159, 0x1D159))
_CONTROL = {"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"}
# Scripts that are normally written together, also with Latin letters.
_EAST_ASIAN = {"CJK", "HIRAGANA", "KATAKANA", "HANGUL", "BOPOMOFO", "IDEOGRAPHIC", "KATAKANA-HIRAGANA"}
# Cyrillic and Greek letters that cannot be told from a Latin one in most fonts.
_TWINS = frozenset("аеіјорсԁһԛѕԝхуӏАВЕЅІЈКМНОРСТХҮ" "οαντρυΑΒΕΖΗΙΚΜΝΟΡΤΥΧ")


def is_hidden(char: str) -> bool:
    """A character that a reader does not see, or that changes how the text around it is shown. Line breaks count too."""
    if " " <= char <= "~":
        return False
    code = ord(char)
    return any(first <= code <= last for first, last in _IGNORABLE) or unicodedata.category(char) in _CONTROL


def name_hints(name: str) -> list[str]:
    """Why this name may not be what it looks like, in a few plain words each. Empty for an ordinary name."""
    if name.isascii() and name.isprintable() and name == " ".join(name.split()):
        return []
    hints = []
    if any(map(is_hidden, name)) or name != " ".join(name.split()):
        hints.append("hidden characters")
    letters = [char for char in name if char.isalpha() and not is_hidden(char)]
    if any(unicodedata.normalize("NFKC", char).isascii() for char in letters if not char.isascii()):
        hints.append("unusual forms of Latin letters")
        letters = list(unicodedata.normalize("NFKC", "".join(letters)))
    scripts = sorted({_script(char) for char in letters} - {""})
    if len(scripts) > 1:
        hints.append(f"mixes {' and '.join(scripts)} letters")
    elif scripts not in ([], ["Latin"]) and all(char in _TWINS for char in letters):
        hints.append(f"{scripts[0]} letters that look like Latin ones")
    return hints


def _script(char: str) -> str:
    """The alphabet a letter belongs to, taken from its Unicode name. Empty where mixing is normal."""
    first = unicodedata.name(char, "").partition(" ")[0]
    return "" if not first or first in _EAST_ASIAN or first in ("MODIFIER", "HALFWIDTH") else first.capitalize()
