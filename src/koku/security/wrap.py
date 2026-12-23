"""Key wrapping for ``keys.wrapped`` and the recovery key (ADR-025; docs/v1/04 §5; docs/v1/31).

The registry key is wrapped with AES-256-GCM under a key derived from the keychain master, and
sealed to the recovery key's X25519 public key, so a new registry key can be sealed for
recovery without the recovery key itself. The recovery key is 32 random bytes shown once as
56 Crockford base32 characters: the key followed by a three-byte check that catches a typo
before anything is decrypted.

Sensitivity handling: keys pass through these functions and are never logged. Errors name the
check that failed and carry no key material.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from collections.abc import Mapping
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from koku.security.keys import KEY_BYTES, DataKey, validate_data_key

_MASTER_INFO: Final = b"koku keys.wrapped master v1"
_RECOVERY_INFO: Final = b"koku keys.wrapped recovery v1"
_CHECK_INFO: Final = b"koku recovery key v1"
_ALPHABET: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
#: Crockford's reading rules: I and L are 1, O is 0.
_FORGIVEN: Final = str.maketrans("ILO", "110")
_CHECK_BYTES: Final = 3
#: 32 key bytes and 3 check bytes are 280 bits: exactly 56 base32 characters.
_CODE_CHARS: Final = (KEY_BYTES + _CHECK_BYTES) * 8 // 5
_NONCE_BYTES: Final = 12
_SEALED_BYTES: Final = KEY_BYTES + 16


class WrapError(ValueError):
    """A box does not open with this key, or a recovery key is not well formed."""


def wrap(secret: str, key: DataKey, context: bytes) -> dict[str, str]:
    """``key`` encrypted under ``secret`` (a 64-hex master); ``context`` is bound as AAD."""
    nonce = secrets.token_bytes(_NONCE_BYTES)
    cipher = AESGCM(_derive(bytes.fromhex(validate_data_key(secret)), None, _MASTER_INFO))
    data = cipher.encrypt(nonce, bytes.fromhex(validate_data_key(key)), context)
    return {"nonce": _encode(nonce), "data": _encode(data)}


def unwrap(secret: str, box: Mapping[str, object], context: bytes) -> DataKey:
    """The key in a :func:`wrap` box. Raises :class:`WrapError` for another secret or context."""
    nonce = _field(box, "nonce", _NONCE_BYTES)
    data = _field(box, "data", _SEALED_BYTES)
    cipher = AESGCM(_derive(bytes.fromhex(validate_data_key(secret)), None, _MASTER_INFO))
    try:
        return DataKey(cipher.decrypt(nonce, data, context).hex())
    except InvalidTag:
        raise WrapError("the box does not open with this key") from None


def new_recovery_key() -> bytes:
    """A fresh recovery key: 32 random bytes, used as an X25519 private key."""
    return secrets.token_bytes(KEY_BYTES)


def recovery_public(private: bytes) -> bytes:
    """The X25519 public key of a recovery key. Only this is stored."""
    key = X25519PrivateKey.from_private_bytes(private)
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def seal(public: bytes, key: DataKey, context: bytes) -> dict[str, str]:
    """``key`` sealed to a recovery public key: X25519 with a fresh ephemeral key, then AES-GCM."""
    ephemeral = X25519PrivateKey.generate()
    shared_public = ephemeral.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(public))
    cipher = AESGCM(_derive(shared, shared_public + public, _RECOVERY_INFO))
    nonce = secrets.token_bytes(_NONCE_BYTES)
    data = cipher.encrypt(nonce, bytes.fromhex(validate_data_key(key)), context)
    return {
        "public": _encode(public),
        "ephemeral": _encode(shared_public),
        "nonce": _encode(nonce),
        "data": _encode(data),
    }


def sealed_to(box: Mapping[str, object]) -> bytes:
    """The recovery public key a :func:`seal` box was sealed to."""
    return _field(box, "public", KEY_BYTES)


def unseal(private: bytes, box: Mapping[str, object], context: bytes) -> DataKey:
    """The key in a :func:`seal` box. Raises :class:`WrapError` for another recovery key."""
    public = recovery_public(private)
    if not hmac.compare_digest(sealed_to(box), public):
        raise WrapError("the box was sealed to another recovery key")
    shared_public = _field(box, "ephemeral", KEY_BYTES)
    nonce = _field(box, "nonce", _NONCE_BYTES)
    data = _field(box, "data", _SEALED_BYTES)
    shared = X25519PrivateKey.from_private_bytes(private).exchange(
        X25519PublicKey.from_public_bytes(shared_public)
    )
    cipher = AESGCM(_derive(shared, shared_public + public, _RECOVERY_INFO))
    try:
        return DataKey(cipher.decrypt(nonce, data, context).hex())
    except InvalidTag:
        raise WrapError("the box does not open with this key") from None


def encode_recovery_key(private: bytes) -> str:
    """The code shown to the user: 14 groups of 4 Crockford base32 characters."""
    if len(private) != KEY_BYTES:
        raise WrapError("a recovery key is 32 bytes")
    number = int.from_bytes(private + _check(private), "big")
    chars: list[str] = []
    for _ in range(_CODE_CHARS):
        chars.append(_ALPHABET[number & 31])
        number >>= 5
    text = "".join(reversed(chars))
    return "-".join(text[i : i + 4] for i in range(0, len(text), 4))


def decode_recovery_key(code: str) -> bytes:
    """The key in a typed or pasted code. Case, spaces, dashes, I, L and O are forgiven."""
    text = "".join(code.split()).replace("-", "").upper().translate(_FORGIVEN)
    if len(text) != _CODE_CHARS or any(char not in _ALPHABET for char in text):
        raise WrapError("a recovery key is 56 base32 characters")
    number = 0
    for char in text:
        number = number * 32 + _ALPHABET.index(char)
    raw = number.to_bytes(KEY_BYTES + _CHECK_BYTES, "big")
    private, check = raw[:KEY_BYTES], raw[KEY_BYTES:]
    if not hmac.compare_digest(check, _check(private)):
        raise WrapError("the recovery key has a typo")
    return private


def _derive(material: bytes, salt: bytes | None, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt, info=info).derive(material)


def _check(private: bytes) -> bytes:
    return hashlib.sha256(_CHECK_INFO + private).digest()[:_CHECK_BYTES]


def _encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _field(box: Mapping[str, object], name: str, size: int) -> bytes:
    value = box.get(name)
    if not isinstance(value, str):
        raise WrapError(f"the box has no {name}")
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
    except (UnicodeError, binascii.Error):
        raise WrapError(f"the box's {name} is not base64") from None
    if len(raw) != size:
        raise WrapError(f"the box's {name} has the wrong length")
    return raw
