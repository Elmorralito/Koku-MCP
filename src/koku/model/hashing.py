"""Normalization and hashing (``docs/v1/03-data-model.md`` §12, §3, docs/v1/04 §2.1 step 4).

Sensitivity handling: these functions receive user content and return only digests or the
normalized text itself; nothing is logged or retained.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata


def normalize_text(text: str) -> str:
    """Return the canonical form hashed everywhere in koku.

    §12: NFC normalization, line endings unified to LF, trailing whitespace stripped from
    every line and from the end of the text. The function is idempotent (property-tested).
    """
    nfc = unicodedata.normalize("NFC", text)
    unified = nfc.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in unified.split("\n")]
    return "\n".join(lines).rstrip()


def sha256_hex(text: str) -> str:
    """SHA-256 (hex) of the normalized UTF-8 text. All content hashes in koku use this.

    Encodes with ``errors="surrogatepass"`` so a lone (unpaired) UTF-16 surrogate code point —
    which can reach here from a mis-decoded document or malformed model output — still hashes
    deterministically instead of crashing the pipeline with ``UnicodeEncodeError``. Well-formed
    text encodes identically either way; this only changes behaviour for already-malformed input.
    """
    return hashlib.sha256(normalize_text(text).encode("utf-8", errors="surrogatepass")).hexdigest()


def sha256_bytes_hex(data: bytes) -> str:
    """SHA-256 (hex) of raw bytes; used for ``asset_hash`` of binary assets."""
    return hashlib.sha256(data).hexdigest()


def statement_hash(
    *,
    type_: str,
    text: str,
    asserted_by: str,
    certainty: str,
) -> str:
    """§3 ``statement_hash``: SHA-256 of the normalized identity fields, used for dedup.

    Evidence locators and hashes are excluded on purpose: identity resolution (§11 step 2)
    must match a re-extracted statement whose evidence moved within the asset.
    """
    canonical = json.dumps(
        {
            "type": type_,
            "text": normalize_text(text),
            "asserted_by": asserted_by.strip(),
            "certainty": certainty,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    # See sha256_hex: surrogatepass keeps a lone surrogate code point from crashing this.
    return hashlib.sha256(canonical.encode("utf-8", errors="surrogatepass")).hexdigest()


def memo_key(
    *,
    span_hash: str,
    rule_version: str,
    model_digest: str,
    prompt_version: str,
) -> str:
    """Extraction cache key (docs/v1/04 §2.1 step 4): ``(span, rule, model, prompt)``."""
    canonical = "\x1f".join((span_hash, rule_version, model_digest, prompt_version))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
