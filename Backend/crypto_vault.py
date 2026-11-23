"""
Day 2 Deliverable: AES-GCM Provenance Encryption & Decryption Vault (Member 3)
Packs (12-byte nonce + ciphertext + 16-byte GCM auth tag) into raw `bytes`
for TransactionEdge.encrypted_provenance.
"""

from __future__ import annotations

import json
import os
from typing import Any
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# 32-byte (256-bit) master key.
# In production, load from a KMS or environment variable; fallback is a fixed dev key
# so you, Member 1, and Member 2 can encrypt/decrypt consistently during testing.
_DEFAULT_DEV_KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
MASTER_KEY: bytes = bytes.fromhex(os.getenv("PROVENANCE_AES_KEY_HEX", _DEFAULT_DEV_KEY_HEX))

NONCE_SIZE = 12  # Standard 96-bit nonce for AES-GCM


def encrypt_provenance(payload: dict[str, Any], associated_data: str = "") -> bytes:
    """
    Encrypts a Python dictionary (e.g., sender name, account number, bank origin)
    into raw `bytes` ready for TransactionEdge.encrypted_provenance.

    Parameters:
    - payload: Dictionary containing sensitive customer/provenance metadata.
    - associated_data: Optional context (like `utr_id`) bound to the ciphertext so
      nobody can copy-paste encrypted blobs from one transaction to another!
    """
    aesgcm = AESGCM(MASTER_KEY)
    nonce = os.urandom(NONCE_SIZE)  # Fresh random 12-byte IV per transaction
    plaintext_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    aad_bytes = associated_data.encode("utf-8") if associated_data else None

    # AESGCM.encrypt returns (ciphertext + 16-byte authentication tag)
    ciphertext_and_tag = aesgcm.encrypt(nonce, plaintext_bytes, aad_bytes)

    # Pack everything into one `bytes` object: [12-byte nonce][ciphertext + 16-byte tag]
    return nonce + ciphertext_and_tag


def decrypt_provenance(encrypted_blob: bytes, associated_data: str = "") -> dict[str, Any]:
    """
    Unpacks and decrypts `TransactionEdge.encrypted_provenance` back into a dictionary.
    Raises `cryptography.exceptions.InvalidTag` if the data or `utr_id` was tampered with.
    """
    if len(encrypted_blob) <= NONCE_SIZE + 16:
        raise ValueError("Encrypted provenance blob is empty or corrupted.")

    nonce = encrypted_blob[:NONCE_SIZE]
    ciphertext_and_tag = encrypted_blob[NONCE_SIZE:]
    aad_bytes = associated_data.encode("utf-8") if associated_data else None

    aesgcm = AESGCM(MASTER_KEY)
    plaintext_bytes = aesgcm.decrypt(nonce, ciphertext_and_tag, aad_bytes)
    return json.loads(plaintext_bytes.decode("utf-8"))


# =====================================================================
# Quick Self-Test (Run `python crypto_vault.py` to verify)
# =====================================================================
if __name__ == "__main__":
    sample_utr = "UTR987654321"
    secret_identity = {
        "sender_account_plain": "109283746501",
        "sender_name": "Arjun Mehta",
        "origin_bank_id": "BANK_A",
        "kyc_id": "PAN-ABCDE1234F"
    }

    # 1. Lock the data
    locked_bytes = encrypt_provenance(secret_identity, associated_data=sample_utr)
    print(f"Encrypted BLOB ({len(locked_bytes)} bytes):", locked_bytes.hex()[:60] + "...")

    # 2. Unlock the data
    unlocked_data = decrypt_provenance(locked_bytes, associated_data=sample_utr)
    print("Decrypted Identity:", unlocked_data)

    # 3. Tamper test (changing 1 byte should trigger an alarm)
    tampered = bytearray(locked_bytes)
    tampered[-1] ^= 0xFF
    try:
        decrypt_provenance(bytes(tampered), associated_data=sample_utr)
    except Exception as e:
        print("Tamper Protection Verified! Blocked altered data with:", type(e).__name__)