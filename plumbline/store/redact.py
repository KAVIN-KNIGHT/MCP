"""Keep credentials out of the store. Scans quote code and events quote errors, and both can contain them.

The text is not trusted, so every pattern has to take linear time. Only formats that are unmistakable are recognised. A plain password written into a server's code looks like any other
text and is not found.
"""
import hashlib
import re

from pydantic import BaseModel

_TOKEN = re.compile(r"""
    -----BEGIN\ [A-Z ]*PRIVATE\ KEY(?:[^"\\]|\\.)*          # to the end of the JSON string it stands in
  | \b(?:AKIA|ASIA)[0-9A-Z]{16}\b                           # AWS
  | \bgh[pousr]_[0-9A-Za-z]{30,} | \bgithub_pat_[0-9A-Za-z_]{30,} | \bglpat-[0-9A-Za-z_-]{20,}
  | \b[sr]k[-_][0-9A-Za-z_-]{20,}                           # model providers, Stripe; see _without_token
  | \bxox[abeoprs]-[0-9A-Za-z-]{10,}                        # Slack
  | \bAIza[0-9A-Za-z_-]{35} | \bya29\.[0-9A-Za-z_-]{20,}    # Google
  | \bhf_[0-9A-Za-z]{30,} | \bnpm_[0-9A-Za-z]{36} | \bpypi-[0-9A-Za-z_-]{50,}
  | (?<![0-9A-Za-z_-])eyJ[0-9A-Za-z_-]{10,}\.[0-9A-Za-z_-]{10,}\.[0-9A-Za-z_-]{10,}         # signed web tokens
""", re.X)
_RANDOM_PART = re.compile(r"[0-9A-Za-z]{20}")
_LOGIN_IN_URL = re.compile(r"""(?<=://)[^\s/:@"'\\{}]+:[^\s/@"'\\{}]+(?=@)""")


def _without_token(found: re.Match) -> str:
    # Checked here, because a pattern that looks for a long part among many short ones takes quadratic time.
    if found[0][:3] in ("sk-", "sk_", "rk-", "rk_") and not _RANDOM_PART.search(found[0]):
        return found[0]         # words with hyphens
    return "secret-removed-" + hashlib.sha256(found[0].encode("utf-8", "surrogatepass")).hexdigest()[:12]


def without_secrets(text: str) -> str:
    """Replace credentials in a JSON text. Tokens leave a short digest, so exchanging one still shows as a change."""
    text = _TOKEN.sub(_without_token, text)
    return _LOGIN_IN_URL.sub("secret-removed", text)


def record_json(record: BaseModel) -> str:
    return without_secrets(record.model_dump_json())
