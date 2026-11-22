"""Injectable privacy primitives for the Headwater banking simulator.

The clearing switch only depends on the :class:`ProvenanceCrypto` protocol, so
Member 3's real AES-256-GCM implementation can replace :class:`LocalDevCrypto`
without touching switch or seeder code.
"""

from __future__ import annotations

import hashlib
import json
from typing import Protocol, runtime_checkable

DEV_PREFIX: bytes = b"DEV:"
DEFAULT_DEV_SALT: bytes = b"headwater-local-dev-salt-v1"


@runtime_checkable
class ProvenanceCrypto(Protocol):
    """Privacy boundary used by the clearing switch.

    Implementations must be deterministic for a given input so seeded datasets
    and their ground-truth account hashes remain reproducible.
    """

    def hash_account(self, account_id: str) -> str:
        """Return the opaque, stable graph identifier for ``account_id``."""
        ...

    def encrypt_provenance(self, utr_id: str, payload: dict[str, object]) -> bytes:
        """Encrypt the private provenance payload bound to ``utr_id``."""
        ...


class LocalDevCrypto:
    """Deterministic development-only stand-in for Member 3's AES-256-GCM crypto.

    Hashing is salted SHA-256. Provenance "encryption" is compact, key-sorted
    JSON wrapped with :data:`DEV_PREFIX`; it is *not* confidential and must only
    be used by Member 1's standalone simulator tests.
    """

    def __init__(self, salt: str | bytes = DEFAULT_DEV_SALT) -> None:
        if isinstance(salt, str):
            salt_bytes = salt.encode("utf-8")
        else:
            salt_bytes = bytes(salt)
        if not salt_bytes:
            raise ValueError("salt must be non-empty")
        self._salt = salt_bytes

    @property
    def salt(self) -> bytes:
        return self._salt

    def hash_account(self, account_id: str) -> str:
        if not account_id:
            raise ValueError("account_id must be non-empty")
        digest = hashlib.sha256(
            self._salt + b"\x00" + account_id.encode("utf-8")
        ).hexdigest()
        return digest

    def encrypt_provenance(
        self,
        utr_id: str,
        payload: dict[str, object],
    ) -> bytes:
        if not utr_id:
            raise ValueError("utr_id must be non-empty")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dict")
        document = {"utr_id": utr_id, "payload": payload}
        encoded = json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return DEV_PREFIX + encoded

    def decrypt_provenance(
        self,
        utr_id: str,
        ciphertext: bytes,
    ) -> dict[str, object]:
        """Dev-only inverse of :meth:`encrypt_provenance` for test assertions."""
        if not utr_id:
            raise ValueError("utr_id must be non-empty")
        if not ciphertext.startswith(DEV_PREFIX):
            raise ValueError("ciphertext is not a LocalDevCrypto payload")
        try:
            document = json.loads(ciphertext[len(DEV_PREFIX) :].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("malformed LocalDevCrypto payload") from exc
        if (
            not isinstance(document, dict)
            or "utr_id" not in document
            or "payload" not in document
        ):
            raise ValueError("malformed LocalDevCrypto envelope")
        if document["utr_id"] != utr_id:
            raise ValueError("provenance envelope is bound to a different utr_id")
        payload = document["payload"]
        if not isinstance(payload, dict):
            raise ValueError("malformed LocalDevCrypto payload")
        return payload
