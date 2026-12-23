"""Redaction before storage: secrets go, ordinary text stays, in linear time (ADR-056)."""

from __future__ import annotations

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from koku.redact import Redactor, redact
from koku.redact.patterns import PYPI_PREFIX
from koku.sources.base import program_of
from tests.support import SECRETS

_PW = "hunter2" + "hunter2"
_AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY"  # gitleaks:allow

#: ``(text, the part that must not survive)``. Values are split so no scanner sees a literal.
SECRET_TEXTS = [
    (f"token {SECRETS['SECRET_GITHUB']} here", SECRETS["SECRET_GITHUB"]),
    (f"key {SECRETS['SECRET_AWS']}", SECRETS["SECRET_AWS"]),
    ("export ANTHROPIC=sk-ant-api03-" + "x" * 30, "x" * 30),
    ("password=" + "s3cr3t-value!", "s3cr3t-value!"),
    ("postgres://admin:" + "pw12345@db.internal/x", "pw12345"),
    ("Authorization: Bearer " + "a" * 32, "a" * 32),
    (
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop",  # gitleaks:allow
        "abcdefghijklmnop",
    ),
    ("https://hooks.slack.com/services/T000/B000/XXXX", "T000/B000/XXXX"),
    (SECRETS["SECRET_PRIVATE_KEY"].replace("\\n", "\n"), "MIIEfakefakefake"),
    ('{"password":"' + _PW + '"}', _PW),
    ('{"api_key": "9f8e7d6c5b4a' + '39281706a0"}', "39281706a0"),  # gitleaks:allow
    ("{'client_secret': 'abcdef" + "ghijkl'}", "ghijkl"),
    ('{"SecretAccessKey": "' + _AWS_SECRET + '"}', _AWS_SECRET),
    ("aws_secret_access_key " + _AWS_SECRET, _AWS_SECRET),
    ("DB_PASS=" + _PW + " ./deploy", _PW),
    ("TWILIO_AUTH=abcdef" + "0123456789", "0123456789"),
    ("AccountName=acme;AccountKey=bm90LWEtcmVh" + "bC1rZXk9PQ==;Suffix=x", "bC1rZXk9PQ=="),
    ("SG." + "a" * 22 + "." + "b" * 43, "b" * 43),
    ("hf_" + "abcdefghij" * 3 + "ABCD", "abcdefghij" * 3),
    ("ya29." + "a0AfH6SMB" + "abcdefghijklmnop", "abcdefghijklmnop"),
    ("xapp-1-A0123-" + "4567-abcdef", "4567-abcdef"),
    ("-----BEGIN PGP PRIV" + "ATE KEY BLOCK-----\nlQOYBFzzz\n-----END PGP", "lQOYBFzzz"),
    ("-----BEGIN RSA\nPRIV" + "ATE KEY-----\nMIIEowzzz\n", "MIIEowzzz"),
    ('"private_key":"MIIEvQIBADANBg' + "kqhkiG9w0BAQEFAASC" * 5 + '"', "kqhkiG9w0BAQEFAASC"),
    ("mysql -u root -p" + _PW + " ledger", _PW),
    ("psql --password " + "s3cretpw", "s3cretpw"),
    ('password = "correct horse ' + 'battery staple"', "battery staple"),
    ('{"env": "DB_PASSWORD=' + _PW + ' ./run"}', _PW),
]
#: Personal data: redacted and the turn labelled ``personal``.
PERSONAL_TEXTS = [
    (f"mail {SECRETS['SECRET_EMAIL']}", SECRETS["SECRET_EMAIL"]),
    (f"card {SECRETS['SECRET_CARD']}", SECRETS["SECRET_CARD"]),
    ("call me at +1 415-555-0134 tomorrow", "415-555-0134"),
    ("ssn 123-45-6789", "123-45-6789"),
]
ORDINARY_TEXTS = [
    "Release 1.2.3 on 2026-11-12 fixed issue #4512 in commit 3f2a1b9c (42 files).",
    "order 4111111111111112 shipped",  # fails the Luhn check: not a card
    "max_tokens: 4000",
    "author: Daniel",
    "token: null",
    "password: ${DB_PASSWORD}",
    "ls -pla",
    "sort_key = 'created_at'",
]


def test_secrets_and_personal_data_are_redacted() -> None:
    missed = [text for text, secret in SECRET_TEXTS if secret in redact(text).text]
    missed += [text for text, value in PERSONAL_TEXTS if value in redact(text).text]
    assert not missed
    assert all(redact(text).credential for text, _ in SECRET_TEXTS)
    assert all(redact(text).personal for text, _ in PERSONAL_TEXTS)


def test_ordinary_text_is_kept() -> None:
    changed = [text for text in ORDINARY_TEXTS if redact(text).text != text]
    assert not changed


def test_redaction_is_linear_on_hostile_input() -> None:
    units = ["token.", "a.", "a:", "password", '"a":"', "a@", "-", "x=", "aws_secret ", "MII"]
    slow = []
    for unit in units:
        start = time.perf_counter()
        Redactor().redact(unit * (200_000 // len(unit)))
        if time.perf_counter() - start > 1.0:
            slow.append(unit)
    assert not slow


def test_redactor_options() -> None:
    homes = Redactor(home_names=("drestx",)).redact("/Users/drestx/code/a.py by drestx")
    assert homes.text == "~/code/a.py by [REDACTED:user_name]"
    cut = Redactor(max_chars=20).redact("word " * 20)
    assert cut.cut
    assert cut.text.endswith("[CUT]")
    assert (
        Redactor(extra=lambda _t: [(0, 4, "PERSON")])
        .redact("Jane went home")
        .text.startswith("[REDACTED:person]")
    )

    def broken(_text: str) -> list[tuple[int, int, str]]:
        raise RuntimeError("scanner down")

    assert Redactor(extra=broken).redact("Jane went home").text == "Jane went home"


def test_shell_commands_keep_the_program_not_env_assignments() -> None:
    assert program_of("DB_PASS=" + _PW + " FOO=bar ./deploy --prod") == "./deploy"
    assert program_of("git status") == "git"
    assert program_of("A=1") == ""


@given(
    st.text(max_size=300),
    st.sampled_from([SECRETS[k] for k in ("SECRET_GITHUB", "SECRET_AWS", "SECRET_EMAIL")]),
    st.text(max_size=300),
)
def test_a_planted_secret_never_survives(before: str, secret: str, after: str) -> None:
    assert secret not in redact(f"{before} {secret} {after}").text


@given(st.text(max_size=500))
def test_redaction_is_idempotent(text: str) -> None:
    once = redact(text).text
    assert redact(once).text == once


# -- extra vendor token formats (ADR-072 D3) -----------------------------------------------------

_HEX = "0123456789abcdef"
#: Built at run time, so no token-shaped literal sits in the repository for a scanner to flag.
_EXTRA_SAMPLES = {
    "atlassian_token": "ATATT3" + "xFfGF0" * 30,
    "databricks_token": "dapi" + _HEX * 2,
    "digitalocean_token": "dop_v1_" + _HEX * 4,
    "shopify_token": "shpat_" + _HEX * 2,
    "pypi_token": PYPI_PREFIX + "A" * 60,
    "docker_token": "dckr_pat_" + "a1B2" * 8,
    "linear_key": "lin_api_" + "aB3" * 13 + "x",
    "postman_key": "PMAK-" + _HEX + "01234567-" + _HEX * 2 + "ab",
    "doppler_token": "dp.pt." + "aB3" * 14 + "x",
    "grafana_token": "glsa_" + "aB3d" * 8 + "_0a1b2c3d",
    "newrelic_key": "NRAK-" + "A1B2C3" * 4 + "XYZ",
    "mailgun_key": "key-" + _HEX * 2,
    "twilio_key": "SK" + _HEX * 2,
    "square_token": "sq0atp-" + "aB3" * 7 + "x",
    "launchdarkly_key": "sdk-12345678-1234-1234-1234-" + _HEX[:12],
    "sentry_dsn": _HEX * 2,
    "age_secret_key": "AGE-SECRET-KEY-1" + "Q" * 58,
}


@pytest.mark.parametrize(("kind", "token"), sorted(_EXTRA_SAMPLES.items()))
def test_extra_vendor_tokens_are_redacted(kind: str, token: str) -> None:
    text = f"https://{token}@o12.ingest.us.sentry.io/4" if kind == "sentry_dsn" else f"use {token}"
    out = Redactor().redact(text)
    assert token not in out.text
    assert out.counts.get(kind) == 1
    assert out.credential


@pytest.mark.parametrize(
    "text",
    ["SKU-1234 shipped", "a key-value store", "sdk-version 3", "the api-gateway is down", "dapi"],
)
def test_extra_vendor_tokens_leave_ordinary_words(text: str) -> None:
    assert Redactor().redact(text).text == text


def test_extra_vendor_tokens_stay_linear_on_hostile_input() -> None:
    started = time.perf_counter()
    Redactor().redact("ATATT3" * 2000 + "dapi" * 2000 + "glc_" * 3000 + "key-" * 2000)
    assert time.perf_counter() - started < 1.0
