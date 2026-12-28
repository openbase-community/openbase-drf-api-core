"""Find credentials in what a person sent, and mask them.

A request may be kept to find a bug; what lets somebody sign in or act for
the person who sent it may not. That is passwords, one-time codes, tokens,
keys, cookies and the values of settings, wherever they are in the request.

A field is masked for its name, so a new kind of field that holds a credential
needs a name this module knows. Three things are masked whatever they are
called: a value that looks like a token, the word after ``Bearer``, and a
password in an address.
"""

import re

REMOVED = "[removed]"

# Compared with a field's name in lower case, without separators.
_PART_OF_A_NAME = (
    "accesskey",
    "apikey",
    "assertion",
    "authkey",
    "authorization",
    "cookie",
    "credential",
    "csrf",
    "encryptionkey",
    "jwt",
    "passcode",
    "passphrase",
    "passwd",
    "password",
    "privatekey",
    "recoverycode",
    "secret",
    "sessionkey",
    "signature",
    "signingkey",
    "ticket",
    "token",
    "verifier",
    "webhookurl",
    "xsrf",
)
# ``key`` is also a one-time key from an email, and ``value`` the value of a
# setting somebody stores.
_WHOLE_NAME = frozenset(
    {
        "auth",
        "code",
        "connectionuri",
        "connectionuris",
        "databaseurl",
        "dsn",
        "key",
        "otp",
        "pass",
        "pin",
        "proof",
        "pwd",
        "session",
        "sessionid",
        "sid",
        "value",
    }
)
# Names whose value is a set of settings: every value in it is masked.
_SETTINGS = ("env", "environment", "vars")

_SEPARATORS = re.compile(r"[^a-z0-9]")
_SCHEME = re.compile(r"\b(Bearer|Basic|Token)\s+[^\s\"',;]+", re.IGNORECASE)
_PASSWORD_IN_ADDRESS = re.compile(r"(?<=://)[^/\s\"'@]{1,500}@")
_WORD = re.compile(r"[A-Za-z0-9_-]{32,}(?:\.[A-Za-z0-9_-]+)*")
# ``"name": "value"`` or ``name='value'`` inside a text: a body in a body, or
# one so deep that the SDK rendered it.
_PAIR = re.compile(
    r"(?P<name>[A-Za-z0-9_-]{1,80})(?P<between>\\?[\"']?\s{0,5}[:=]\s{0,5})"
    r"(?P<quote>\\?[\"'])(?P<value>(?:(?!(?P=quote))(?:\\.|[^\\])|\\(?=\Z))*)",
    re.DOTALL,
)


def is_credential(name):
    """Whether a field with this name holds something that lets a person in."""
    name = _SEPARATORS.sub("", str(name).lower())
    return name in _WHOLE_NAME or any(part in name for part in _PART_OF_A_NAME)


def without_credentials(value):
    """Return ``value``, a text or a structure of texts, without credentials."""
    if isinstance(value, dict):
        return {name: _field(name, item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [without_credentials(item) for item in value]
    if isinstance(value, str):
        return _text(value)
    return value


def _field(name, value):
    if value is None or isinstance(value, bool) or value in ("", [], {}):
        return value
    if is_credential(name):
        # A count, such as max_tokens, is not a token.
        counted = isinstance(value, (int, float)) and str(name).lower().endswith("s")
        return value if counted else REMOVED
    if isinstance(value, dict) and str(name).lower().endswith(_SETTINGS):
        return dict.fromkeys(value, REMOVED)
    return without_credentials(value)


def _text(text):
    text = _PAIR.sub(_pair, text)
    text = _SCHEME.sub(rf"\1 {REMOVED}", text)
    text = _PASSWORD_IN_ADDRESS.sub(f"{REMOVED}@", text)
    return _WORD.sub(_word, text)


def _pair(match):
    if not match["value"] or not is_credential(match["name"]):
        return match[0]
    return f"{match['name']}{match['between']}{match['quote']}{REMOVED}"


def _word(match):
    # Tokens mix cases and digits. A UUID, a hash and a long name do not.
    word = match[0]
    looks_random = (
        any(char.isdigit() for char in word)
        and any(char.islower() for char in word)
        and any(char.isupper() for char in word)
    )
    return REMOVED if looks_random else word
