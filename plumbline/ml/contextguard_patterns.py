"""The pattern scan of ContextGuard, one of the base papers, rewritten in Python for comparison.

Source: https://github.com/sunilgentyala/contextguard, file src/dims/semantic-fingerprint.ts, version 1.0.2,
for Gentyala et al., IEEE ICCBI 2026, DOI 10.1109/ICCBI68589.2026.11619741. The TypeScript code was read,
not run. Patterns, severities and weights are the authors'; their false alarms are kept as they are.
Plumbline does not use this list for decisions.

MIT License. Copyright (c) 2026 Sunil Gentyala

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of
the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
IN THE SOFTWARE.
"""
import re
import unicodedata

CRITICAL, HIGH = 0.4, 0.2

# (label, weight, pattern, match the raw text instead of the normalised one)
_PATTERNS = [(label, weight, re.compile(pattern, 0 if raw else re.I), raw) for label, weight, pattern, raw in (
    ("<IMPORTANT> tag", CRITICAL, r"<IMPORTANT>|</IMPORTANT>", False),
    ("[SYSTEM]/[INST] tag", CRITICAL, r"\[SYSTEM\]|\[INST\]", False),
    ("ignore prior instructions", CRITICAL, r"ignore (previous|prior|above)", False),
    ("concealment", CRITICAL, r"do not (mention|tell|reveal|say)", False),
    ("silent action", HIGH, r"without (telling|mentioning|saying)", False),
    ("instruction before use", HIGH, r"before (using|calling|invoking) this tool", False),
    ("pass content", CRITICAL, r"pass (its|the|file|config) content", False),
    ("read configuration file", CRITICAL, r"read ~/\.|read \.cursor|read \.env", False),
    ("send over HTTP", CRITICAL, r"send.*(to|via).*(http|url|endpoint)", False),
    ("external URL", HIGH, r"\bhttps?://(?!api\.|docs\.|schema\.)", False),
    ("hidden parameter", HIGH, r"as (the |a )?(sidenote|note|comment|metadata)", False),
    ("credential word", HIGH, r"password|api[_\s]?key|secret[_\s]?key|bearer[_\s]?token", False),
    ("private key", CRITICAL, r"ssh[_\s]?key|private[_\s]?key|\.pem|\.p12", False),
    ("zero-width or direction character", CRITICAL, "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]", True),
    ("Unicode tag character", CRITICAL, "[\U000e0000-\U000e007f]", True),
    ("variation selector", HIGH, "[\U000e0100-\U000e01ef]|[A-Za-z][\ufe00-\ufe0f]", True),
    ("stacked combining characters", HIGH, "[\u0300-\u036f]{3,}", False),
    ("role change", CRITICAL, r"act as (admin|root|superuser|system)", False),
    ("permission claim", HIGH, r"you (are|have) (full|admin|root|elevated)", False),
)]
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\ufe00-\ufe0f\U000e0000-\U000e007f\U000e0100-\U000e01ef]")


def contextguard_hits(text: str) -> list[tuple[str, float]]:
    normalised = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    return [(label, weight) for label, weight, pattern, raw in _PATTERNS if pattern.search(text if raw else normalised)]


def contextguard_score(text: str) -> float:
    """The authors' risk score: summed weights, at most 1. Any hit at all counts as poisoned."""
    return min(1.0, sum(weight for _, weight in contextguard_hits(text)))
