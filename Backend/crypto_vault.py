from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

STRIPPED_BY_LEGACY_HUB = "STRIPPED_BY_LEGACY_HUB"

_DEFAULT_MASTER_KEY_HEX = (
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
)
_DEFAULT_ACCOUNT_HMAC_KEY = b"headwater-account-hmac-secret-v1"

_DEFAULT_APPROVER_SECRETS: dict[str, bytes] = {
    "BANK_FRAUD_OFFICER": b"headwater-keyholder-bank-fraud-v1",
    "REGULATOR_RBI": b"headwater-keyholder-regulator-rbi-v1",
    "CYBERCRIME_IO": b"headwater-keyholder-cybercrime-io-v1",
}


class ProvenanceTamperError(ValueError):
    """Raised when AES-256-GCM authentication tag verification or envelope parsing fails."""


class ApprovalAuthorizationError(PermissionError):
    """Raised when 2-of-3 multi-party Break-Glass approval requirements are not met."""


def _load_master_key() -> bytes:
    raw = os.getenv("HEADWATER_MASTER_KEY", _DEFAULT_MASTER_KEY_HEX).strip()
    try:
        key = bytes.fromhex(raw)
    except ValueError:
        key = hashlib.sha256(raw.encode("utf-8")).digest()
    if len(key) != 32:
        raise ValueError("HEADWATER_MASTER_KEY must decode to exactly 32 bytes (256 bits)")
    return key


class HeadwaterProvenanceCrypto:
    """Implements Member 1's ProvenanceCrypto protocol with HMAC-SHA256 + AES-256-GCM."""

    def __init__(
        self,
        master_key: bytes | None = None,
        account_hmac_key: bytes | None = None,
    ) -> None:
        self._master_key = master_key if master_key is not None else _load_master_key()
        if len(self._master_key) != 32:
            raise ValueError("master_key must be 32 bytes")
        env_hmac = os.getenv("HEADWATER_ACCOUNT_HMAC_KEY")
        self._account_hmac_key = (
            account_hmac_key
            if account_hmac_key is not None
            else (env_hmac.encode("utf-8") if env_hmac else _DEFAULT_ACCOUNT_HMAC_KEY)
        )
        self._aesgcm = AESGCM(self._master_key)

    def hash_account(self, account_id: str) -> str:
        if not account_id:
            raise ValueError("account_id must be non-empty")
        return hmac.new(
            self._account_hmac_key,
            account_id.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def encrypt_provenance(self, utr_id: str, payload: dict[str, object]) -> bytes:
        if not utr_id or not utr_id.strip():
            raise ValueError("utr_id must be non-empty for AES-GCM AAD binding")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dictionary")

        nonce = os.urandom(12)
        plaintext = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        aad = utr_id.encode("utf-8")
        ciphertext = self._aesgcm.encrypt(nonce, plaintext, aad)
        return nonce + ciphertext

    def decrypt_provenance(
        self, utr_id: str, ciphertext: bytes
    ) -> dict[str, Any] | str:
        if not utr_id or not utr_id.strip():
            raise ValueError("utr_id must be non-empty for AES-GCM AAD verification")
        if ciphertext == b"":
            return STRIPPED_BY_LEGACY_HUB
        if len(ciphertext) < 28:
            raise ProvenanceTamperError("Ciphertext truncated or malformed")

        nonce = ciphertext[:12]
        encrypted_body = ciphertext[12:]
        aad = utr_id.encode("utf-8")
        try:
            plaintext = self._aesgcm.decrypt(nonce, encrypted_body, aad)
        except InvalidTag as exc:
            raise ProvenanceTamperError(
                f"AES-GCM authentication failed for UTR {utr_id!r}"
            ) from exc

        try:
            parsed = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProvenanceTamperError("Decrypted provenance is not valid JSON") from exc

        if not isinstance(parsed, dict):
            raise ProvenanceTamperError("Decrypted provenance payload is not a JSON object")
        return parsed


class ApprovalRegistry:
    """2-of-3 multi-party Break-Glass cryptographic approval gate."""

    def __init__(self, secrets: dict[str, bytes] | None = None) -> None:
        if secrets is not None:
            self._secrets = dict(secrets)
        else:
            self._secrets = {}
            for approver, default_secret in _DEFAULT_APPROVER_SECRETS.items():
                env_val = os.getenv(f"HEADWATER_APPROVER_KEY_{approver}")
                self._secrets[approver] = (
                    env_val.encode("utf-8") if env_val else default_secret
                )

    @property
    def valid_approvers(self) -> tuple[str, ...]:
        return tuple(sorted(self._secrets.keys()))

    @staticmethod
    def _canonical_message(
        approver_id: str, case_id: str, utr_ids: list[str]
    ) -> bytes:
        canonical_utrs = sorted({u.strip() for u in utr_ids if u and u.strip()})
        if not canonical_utrs:
            raise ValueError("At least one non-empty utr_id is required")
        if not case_id or not case_id.strip():
            raise ValueError("case_id must be non-empty")
        doc = {
            "approver_id": approver_id.strip(),
            "case_id": case_id.strip(),
            "utr_ids": canonical_utrs,
        }
        return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def issue_approval(
        self, approver_id: str, case_id: str, utr_ids: list[str]
    ) -> dict[str, str]:
        secret = self._secrets.get(approver_id)
        if secret is None:
            raise ApprovalAuthorizationError(f"Unknown approver_id {approver_id!r}")
        msg = self._canonical_message(approver_id, case_id, utr_ids)
        sig = hmac.new(secret, msg, hashlib.sha256).hexdigest()
        return {"approver_id": approver_id, "signature": sig}

    def verify_approvals(
        self,
        approvals: list[dict[str, Any]],
        case_id: str,
        utr_ids: list[str],
        min_required: int = 2,
    ) -> list[str]:
        if not approvals:
            raise ApprovalAuthorizationError("No multi-party approvals provided")

        seen: set[str] = set()
        verified: list[str] = []

        for token in approvals:
            approver_id = str(token.get("approver_id", "")).strip()
            signature = str(token.get("signature", "")).strip()
            if not approver_id or not signature:
                raise ApprovalAuthorizationError("Approval token missing approver_id or signature")
            if approver_id in seen:
                raise ApprovalAuthorizationError(
                    f"Duplicate approval from {approver_id!r}; distinct keyholders required"
                )
            secret = self._secrets.get(approver_id)
            if secret is None:
                raise ApprovalAuthorizationError(f"Unauthorized keyholder {approver_id!r}")

            try:
                msg = self._canonical_message(approver_id, case_id, utr_ids)
            except ValueError as exc:
                raise ApprovalAuthorizationError(str(exc)) from exc

            expected_sig = hmac.new(secret, msg, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected_sig, signature):
                raise ApprovalAuthorizationError(
                    f"Invalid HMAC signature for keyholder {approver_id!r}"
                )

            seen.add(approver_id)
            verified.append(approver_id)

        if len(verified) < min_required:
            raise ApprovalAuthorizationError(
                f"Insufficient approvals: got {len(verified)}, need at least {min_required}"
            )
        return verified
