"""Credential and personal-data patterns for the redaction stage (ADR-056).

Each pattern has a kind name; a match is replaced by ``[REDACTED:<kind>]``. Patterns are ordered:
multi-line blocks first, then specific token formats, then generic ``key = value`` assignments,
then personal data. The list errs on the side of redacting: a false positive costs a word of
context, a false negative stores a secret.

Sensitivity handling: this module holds no user content; it only compiles expressions.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Pattern:
    """One redaction rule: ``kind`` names it, ``regex`` finds it, ``group`` is what is replaced."""

    kind: str
    regex: re.Pattern[str]
    group: int | str = 0
    personal: bool = False
    check: str = ""


def _p(
    kind: str, pattern: str, *, group: int | str = 0, personal: bool = False, check: str = ""
) -> Pattern:
    return Pattern(kind, re.compile(pattern), group, personal, check)


def _lit(kind: str, prefix: str, rest: str) -> Pattern:
    """A token with a fixed ``prefix``, written so the regex engine searches for the literal.

    The word boundary is checked behind the prefix, not before it: a leading boundary makes the
    engine try every position.
    """
    literal = re.escape(prefix)
    return _p(kind, rf"{literal}(?<=\b{literal}){rest}")


#: A PyPI API token starts with "pypi-" and the base64 of its macaroon header for pypi.org. Built
#: here rather than written out, so a secret scanner does not read the literal as a token.
PYPI_PREFIX = "pypi-" + base64.b64encode(b"\x02\x01\x08pypi.org").decode().rstrip("=")


#: Vendor token formats beyond the core set, after the gitleaks rule set (MIT) and each vendor's
#: published prefix (ADR-072 D3). Each has a fixed prefix, so a false match is rare; they run
#: with the credential patterns, before ``key = value`` assignments.
EXTRA_TOKENS: tuple[Pattern, ...] = (
    _lit("atlassian_token", "ATATT3", r"[A-Za-z0-9_\-=]{100,300}+"),
    _lit("databricks_token", "dapi", r"[a-f0-9]{32}(?:-\d)?\b"),
    _lit("digitalocean_token", "do", r"[opr]_v1_[a-f0-9]{64}\b"),
    _lit("shopify_token", "shp", r"(?:at|ca|pa|ss)_[a-fA-F0-9]{32}\b"),
    _lit("pypi_token", PYPI_PREFIX, r"[A-Za-z0-9_\-]{50,255}+"),
    _lit("docker_token", "dckr_pat_", r"[A-Za-z0-9_\-]{27,64}+"),
    _lit("linear_key", "lin_api_", r"[A-Za-z0-9]{40}\b"),
    _lit("postman_key", "PMAK-", r"[a-f0-9]{24}-[a-f0-9]{34}\b"),
    _lit("doppler_token", "dp.", r"(?:pt|st|sa|ct|scim|audit)\.[A-Za-z0-9]{40,44}\b"),
    _lit("grafana_token", "glsa_", r"[A-Za-z0-9]{32}_[A-Fa-f0-9]{8}"),
    _lit("grafana_token", "glc_", r"[A-Za-z0-9+/]{32,400}+={0,2}"),
    _lit("newrelic_key", "NR", r"(?:AK|II|JS)-[A-Za-z0-9]{19,32}\b"),
    _lit("mailgun_key", "key-", r"[0-9a-f]{32}\b"),
    _lit("twilio_key", "SK", r"[0-9a-f]{32}\b"),
    _lit("square_token", "sq0atp-", r"[0-9A-Za-z_\-]{22}\b"),
    _lit("square_token", "sq0csp-", r"[0-9A-Za-z_\-]{43}\b"),
    _lit("square_token", "EAAA", r"[A-Za-z0-9_\-]{60}\b"),
    *(
        _lit(
            "launchdarkly_key",
            f"{kind}-",
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        )
        for kind in ("sdk", "mob", "api")
    ),
    _p("sentry_dsn", r"https://([0-9a-f]{32})@[a-z0-9.\-]{1,100}?\.sentry\.io\b", group=1),
    _lit("age_secret_key", "AGE-SECRET-KEY-1", r"[0-9A-Z]{58}\b"),
)


# Every quantifier that can meet a long run of the same characters is bounded or possessive, so
# each pattern costs O(n) whatever the input (S3: an unbounded ``[\w.]*`` around a keyword took
# 36 s on 6,000 characters of ``token.token.``). tests/unit/test_redact.py times hostile inputs.
CREDENTIALS: tuple[Pattern, ...] = (
    _p(
        "private_key",
        r"-----BEGIN[A-Z0-9\s]{0,40}?PRIVATE\s{1,4}+KEY(?:\s{1,4}+BLOCK)?-----[\s\S]*?"
        r"(?:-----END[A-Z0-9\s]{0,40}?PRIVATE\s{1,4}+KEY(?:\s{1,4}+BLOCK)?-----|\Z)",
    ),
    # A DER key body without its PEM header (e.g. a JSON "private_key" cut mid-way).
    _p("private_key", r"\bMII[A-Za-z0-9+/]{4}(?:[A-Za-z0-9+/=]|\\n){60,}+"),
    _p("aws_access_key", r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[A-Z0-9]{16}\b"),
    _p(
        "aws_secret_key",
        r"(?i)\baws[\w\-]{0,24}?secret[\w\-]{0,24}?[\s\"':=]{1,6}+"
        r"([A-Za-z0-9/+]{40})(?![A-Za-z0-9/+])",
        group=1,
    ),
    _p("github_token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,255}|github_pat_[A-Za-z0-9_]{40,255})\b"),
    _p("gitlab_token", r"\bglpat-[A-Za-z0-9_\-]{20,255}\b"),
    _p("slack_token", r"\b(?:xox[abposre]|xapp)-[A-Za-z0-9-]{10,255}+"),
    _p("slack_webhook", r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]{1,255}+"),
    _p("anthropic_key", r"\bsk-ant-[A-Za-z0-9_\-]{20,255}+"),
    _p("openai_key", r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,255}+"),
    _p("google_api_key", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    _p("google_oauth_token", r"\bya29\.[0-9A-Za-z_\-]{20,2048}+"),
    _p("stripe_key", r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,255}+"),
    _p("npm_token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    _p("huggingface_token", r"\bhf_[A-Za-z0-9]{30,64}+"),
    _p("sendgrid_key", r"\bSG\.[A-Za-z0-9_\-]{16,32}+\.[A-Za-z0-9_\-]{30,64}+"),
    *EXTRA_TOKENS,
    _p(
        "jwt",
        r"\beyJ[A-Za-z0-9_\-]{8,4096}+\.eyJ[A-Za-z0-9_\-]{8,8192}+\.[A-Za-z0-9_\-]{8,4096}+",
    ),
    _p("bearer_token", r"(?i)\b(?:bearer|token)\s{1,4}+([A-Za-z0-9_\-\.=+/]{20,4096}+)", group=1),
    _p(
        "url_credentials",
        r"\b[a-z][a-z0-9+.\-]{0,30}+://[^\s:/@]{1,256}+:([^\s@/]{1,256}+)@",
        group=1,
    ),
    # ``mysql -pSECRET`` and ``--password SECRET`` / ``--token=SECRET`` on a command line.
    _p(
        "cli_secret",
        r"(?i)\b(?:mysql|mariadb|mysqldump|mysqladmin)\b[^\n]{0,200}?\s-p([^\s\-]\S{2,255}+)",
        group=1,
    ),
    _p(
        "cli_secret",
        r"(?i)(?<![\w-])--(?:password|passwd|pass|token|secret|api-key|apikey)(?:=|\s{1,4}+)"
        r"([^\s\-][^\s]{3,255}+)",
        group=1,
    ),
    # ``key = value`` in code, configs, .env files, JSON, YAML and Python dicts: the key is any
    # identifier (quoted or not) and :func:`secret_key_ok` decides whether it names a secret.
    # The value sits in a lookahead so a non-secret value is not consumed: a secret assigned
    # inside it (``"env": "DB_PASS=..."``) is still found. The redactor splices these spans.
    _p(
        "assigned_secret",
        r"""(?P<q>["']?+)(?<![\w.])(?P<key>[^\W\d][\w.\-]{0,63}+)(?P=q)\s{0,8}+"""
        r"""(?:=>|:=|[:=])\s{0,8}+"""
        r"""(?=(?P<val>"[^"\n]{4,8192}+"|'[^'\n]{4,8192}+'|[^\s"',;}\])]{4,512}+))""",
        group="val",
        check="secret_key",
    ),
    _p(
        "basic_auth_header",
        r"(?i)\bauthorization:\s{0,4}+basic\s{1,4}+([A-Za-z0-9+/=]{12,4096}+)",
        group=1,
    ),
)

#: Normalized key names (lower case, no ``_``, ``-`` or ``.``) that hold a secret anywhere in them.
_SECRET_IN = (
    "password",
    "passwd",
    "passwort",
    "contrasena",
    "contraseña",
    "secret",
    "token",
    "apikey",
    "accesskey",
    "privatekey",
    "sessionkey",
    "accountkey",
    "signingkey",
    "encryptionkey",
    "masterkey",
    "credential",
    "connectionstring",
    "connstr",
)
#: ... and names that hold one only as their ending (``DB_PASS``, ``TWILIO_AUTH``, ``sig``).
_SECRET_END = ("pass", "pwd", "auth", "dsn", "sig", "signature", "clave")
#: Names that contain a keyword but count things (``max_tokens``, ``tokenizer``).
_NOT_SECRET = ("tokens", "tokenizer", "tokencount", "tokentype", "tokenlimit", "author")
_PLACEHOLDER = frozenset({"null", "none", "true", "false", "undefined", "nil", "redacted"})


def secret_key_ok(key: str, value: str) -> bool:
    """Whether ``key = value`` looks like a secret.

    The key must name a secret, and the value must not be a placeholder, a variable reference
    or a small number.
    """
    norm = re.sub(r"[_\-.]", "", key.lower())
    if any(norm.endswith(word) or word in norm for word in _NOT_SECRET):
        return False
    if not (any(word in norm for word in _SECRET_IN) or norm.endswith(_SECRET_END)):
        return False
    bare = value.strip("\"'").strip()
    if len(bare) < 4 or bare.lower() in _PLACEHOLDER:
        return False
    if bare.startswith(("$", "<", "{{", "%(", "process.env", "os.environ", "env(", "!")):
        return False
    if bare.isdigit() and len(bare) < 12:
        return False
    return set(bare) - set("*xX.") != set()


PERSONAL: tuple[Pattern, ...] = (
    _p(
        "email",
        r"\b[A-Za-z0-9._%+\-]{1,64}+@[A-Za-z0-9\-]{1,63}+(?:\.[A-Za-z0-9\-]{1,63}){0,8}"
        r"\.[A-Za-z]{2,24}\b",
        personal=True,
    ),
    _p("card_number", r"\b\d(?:[ \-]?\d){12,18}\b", personal=True, check="luhn"),
    _p("iban", r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b", personal=True),
    _p("us_ssn", r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b", personal=True),
    _p(
        "phone",
        r"(?<![\w.])(?:\+\d{1,3}[ .\-]?)?(?:\(\d{2,4}\)[ .\-]?)?\d{3}[ .\-]\d{3,4}[ .\-]?\d{0,4}"
        r"(?![\w.])",
        personal=True,
        check="phone",
    ),
)

#: Home directories carry the account name, which is personal data.
HOME_PATH = re.compile(r"(?:/Users|/home)/([A-Za-z0-9._\-]+)(?=/|\b)")
WINDOWS_HOME = re.compile(r"(?i)[A-Z]:\\Users\\([A-Za-z0-9._\-]+)")


def luhn_ok(digits: str) -> bool:
    """Whether ``digits`` (only 0-9) passes the Luhn checksum."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = ord(char) - 48
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def phone_ok(text: str) -> bool:
    """A phone-shaped match with 10 to 15 digits that is not a date or a version."""
    digits = re.sub(r"\D", "", text)
    if not 10 <= len(digits) <= 15:
        return False
    return not re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", text.strip())
