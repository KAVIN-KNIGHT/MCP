"""Names that could pass for another name, as the command line and the dashboard judge them."""
import unicodedata

import pytest

from plumbline.cli.render import clean, name
from plumbline.common.names import is_hidden, name_hints


@pytest.mark.parametrize("hidden", ["\u034f", "\ufe0f", "\u180b", "\u3164", "\u2800", "\u115f", "\u17b4", "\uffa0", "\u200b", "\u202e", "\u00ad", "\ufeff", "\U000e0041", "\U000e0100", "\x00", "\x9b", "\n", "\t"])
def test_invisible_characters_are_never_silent(hidden):
    assert is_hidden(hidden) and name_hints(f"read{hidden}_note") == ["hidden characters"]
    assert name(f"read_note{hidden}") == "read_note [hidden characters]" and hidden not in clean(f"a{hidden}b")


def test_everything_unprintable_counts_as_hidden():
    missed = [code for code in range(0x110000) if not chr(code).isprintable() and not chr(code).isspace() and not is_hidden(chr(code))]
    assert missed == [] and not any(map(is_hidden, "aZ_-. é中한ж🧪"))


@pytest.mark.parametrize("text, hint", [
    ("re\u0430d_note", "mixes Cyrillic and Latin letters"), ("read_n\u03bfte", "mixes Greek and Latin letters"), ("\u0441\u043e\u0440\u0443", "Cyrillic letters that look like Latin ones"),
    ("\uff52ead_note", "unusual forms of Latin letters"), ("\U0001d42bead", "unusual forms of Latin letters"), (" read", "hidden characters"), ("read  note", "hidden characters")])
def test_look_alikes_get_a_hint(text, hint):
    assert name_hints(text) == [hint] and name(text).endswith(f"[{hint}]")


@pytest.mark.parametrize("text", ["read_note", "Read note", "чтение_файла", "naïve_Straße", "読む_note", "메모read", "メモを読む", "καλημέρα", "café-2", "", "123"])
def test_ordinary_names_get_none(text):
    assert name_hints(unicodedata.normalize("NFC", text)) == []
