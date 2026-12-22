"""Lines that must stop ib-gateway, shared by the supervisor and its log guard — OPS-1127."""

import re

TWOFA_RE = re.compile(
    r"\b2FA\b|second factor|two[- ]factor|TWOFA",
    re.IGNORECASE,
)
# IBC logs these before each start of the Java process.
TOKEN_RESUME_RE = re.compile(r"autorestart file found", re.IGNORECASE)
FULL_AUTH_RE = re.compile(r"autorestart file not found: full authentication", re.IGNORECASE)
# IBC answers its "Login failed" and "Login Error" dialogs with a cold restart
# inside the container, which submits the password again.
LOGIN_REJECTED_RE = re.compile(
    r"Unrecognized Username or Password|invalid (?:username|password|credentials)|"
    r"incorrect password|authentication failed|login failed|Login error message|"
    r"Cold restart in progress",
    re.IGNORECASE,
)
LOGIN_LOCKED_RE = re.compile(
    r"too many failed login|locked out|\b(?:account|user(?:name)?|login)\b.{0,40}\blocked\b",
    re.IGNORECASE,
)
# One such line stops the gateway and latches the halt.
HALT_PATTERNS = (
    (LOGIN_REJECTED_RE, "the login was rejected"),
    (LOGIN_LOCKED_RE, "the login is locked or had too many failed attempts"),
    (TWOFA_RE, "the login asks for a second factor"),
    (TOKEN_RESUME_RE, "the gateway resumed a saved login token instead of a full login"),
)


def halt_reason(text: str) -> str | None:
    """Value-free reason to stop, or None."""
    return next((reason for regex, reason in HALT_PATTERNS if regex.search(text)), None)
