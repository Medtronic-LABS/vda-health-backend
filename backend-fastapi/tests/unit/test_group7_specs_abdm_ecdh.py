"""src/abdm/abdm-auth-ecdh.spec.ts (ABDM Auth & ECDH Services (Phase 7)), plus a differential test of
AbdmEcdhService.decryptPayload against the old compiled code.

Differential fixture `tests/fixtures/abdm_ecdh_old_backend.json` was produced by
a Node script (gen_ecdh_fixture.js, kept outside this repo)
(run with `node gen_ecdh_fixture.js py_keys.json <fixture>`; py_keys.json comes from gen_py_keys.py in the same folder,
run with this repo's venv). It loads the NestJS build (bd54f35) dist/abdm/services/abdm-ecdh.service.js read-only, encrypts real FHIR
JSON the way an HIP would (X25519 against the HIU public key, HKDF-SHA256 with salt = hiuNonce || senderNonce, empty
info, AES-256-GCM, iv || ciphertext || tag) with Node- and Python-generated keys in every combination, and records
what the old `decryptPayload` returns or throws for those and for the fallback paths (short buffers, bad tag, wrong
keys/nonces, foreign key types, low-order points, junk base64, non-string inputs). Only node:crypto is used; no
network.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives import serialization

from app.core.jsjson import UNDEFINED
from app.modules.clinical.abdm_gateway import AbdmEcdhService, AbdmGatewayAuthService

FIXTURE = json.loads((Path(__file__).parent.parent / "fixtures" / "abdm_ecdh_old_backend.json").read_text())


# ---- src/abdm/abdm-auth-ecdh.spec.ts ------------------------------------------------------------------------------


def _spec_auth() -> AbdmGatewayAuthService:
    return AbdmGatewayAuthService(
        cast(
            Any,
            SimpleNamespace(
                abdm_base_url="https://dev.abdm.gov.in",
                abdm_client_id="SBX_CLIENT_123",
                abdm_client_secret="SECRET_456",
                abdm_x_cm_id="sbx",
                abdm_timeout_ms=5000,
            ),
        )
    )


def test_1_ecdh_generates_valid_curve25519_keypair_and_dh_key_material() -> None:
    key_pair = AbdmEcdhService().generate_key_pair(24)
    assert key_pair
    assert key_pair["privateKeyBase64"]
    assert key_pair["publicKeyBase64"]
    assert key_pair["nonceBase64"]
    assert key_pair["keyMaterial"]["cryptoAlg"] == "ECDH"
    assert key_pair["keyMaterial"]["curve"] == "Curve25519"
    assert key_pair["keyMaterial"]["dhPublicKey"]["keyValue"] == key_pair["publicKeyBase64"]


def test_2_ecdh_decrypts_payload_with_fallback_when_gcm_is_not_present() -> None:
    raw_payload = json.dumps(
        {"resourceType": "MedicationRequest", "medicationName": "Paracetamol"}, separators=(",", ":")
    )
    base64_content = base64.b64encode(raw_payload.encode()).decode()
    ecdh = AbdmEcdhService()
    key_pair, sender_key_pair = ecdh.generate_key_pair(), ecdh.generate_key_pair()
    decrypted = ecdh.decrypt_payload(
        encrypted_content_base64=base64_content,
        hiu_private_key_base64=key_pair["privateKeyBase64"],
        sender_public_key_base64=sender_key_pair["publicKeyBase64"],
        hiu_nonce_base64=key_pair["nonceBase64"],
        sender_nonce_base64=sender_key_pair["nonceBase64"],
    )
    assert decrypted == raw_payload


def test_3_gateway_auth_clears_cache_cleanly() -> None:
    _spec_auth().clear_cache()  # does not raise


async def test_4_gateway_auth_throws_clear_error_if_config_credentials_missing() -> None:
    custom = AbdmGatewayAuthService(
        cast(Any, SimpleNamespace(abdm_base_url=None, abdm_client_id=None, abdm_client_secret=None))
    )
    with pytest.raises(Exception, match="ABDM gateway authentication parameters"):
        await custom.authenticate()


# ---- differential: decryptPayload vs the old code -----------------------------------------------------------------


def _arg(value: Any) -> Any:
    return UNDEFINED if isinstance(value, dict) and value.get("$undefined") else value


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=[c["name"] for c in FIXTURE["cases"]])
def test_decrypt_payload_matches_old_backend(case: dict[str, Any]) -> None:
    a = case["args"]
    call = lambda: AbdmEcdhService().decrypt_payload(  # noqa: E731
        encrypted_content_base64=_arg(a["encryptedContentBase64"]),
        hiu_private_key_base64=_arg(a["hiuPrivateKeyBase64"]),
        sender_public_key_base64=_arg(a["senderPublicKeyBase64"]),
        hiu_nonce_base64=_arg(a["hiuNonceBase64"]),
        sender_nonce_base64=_arg(a["senderNonceBase64"]),
    )
    if "throws" in case:
        with pytest.raises(TypeError) as err:
            call()
        assert str(err.value) == case["throws"]
    else:
        assert call() == case["result"]


def test_key_pair_shape_matches_old_backend() -> None:
    shape = FIXTURE["keyPairShape"]
    kp = AbdmEcdhService().generate_key_pair(24)
    priv, pub, nonce = (base64.b64decode(kp[k]) for k in ("privateKeyBase64", "publicKeyBase64", "nonceBase64"))  # type: ignore[literal-required]
    assert priv[:16].hex() == shape["privateKeyDerHexPrefix"] and len(priv) == shape["privateKeyLength"]
    assert pub[:12].hex() == shape["publicKeyDerHexPrefix"] and len(pub) == shape["publicKeyLength"]
    assert len(nonce) == shape["nonceLength"]
    assert list(kp) == shape["keys"]
    assert list(kp["keyMaterial"]) == shape["keyMaterialKeys"]
    assert list(kp["keyMaterial"]["dhPublicKey"]) == shape["dhPublicKeyKeys"]
    assert kp["keyMaterial"]["cryptoAlg"] == shape["cryptoAlg"] and kp["keyMaterial"]["curve"] == shape["curve"]
    assert kp["keyMaterial"]["dhPublicKey"]["parameters"] == shape["parameters"]
    assert kp["keyMaterial"]["nonce"] == kp["nonceBase64"]
    # the public key belongs to the private key
    key = serialization.load_der_private_key(priv, None)
    assert (
        key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        == pub
    )


def test_python_keys_imported_by_old_backend() -> None:
    assert FIXTURE["pythonKeysImportedByNode"] == [{"type": "x25519", "publicMatches": True}] * 6


def test_key_pair_expiry_is_now_plus_hours(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.clinical import abdm_gateway

    monkeypatch.setattr(abdm_gateway, "now_ms", lambda: 1_765_000_000_123)
    assert AbdmEcdhService().generate_key_pair(24)["keyMaterial"]["dhPublicKey"]["expiry"] == "2025-12-07T05:46:40.123Z"
    assert AbdmEcdhService().generate_key_pair()["keyMaterial"]["dhPublicKey"]["expiry"] == "2025-12-07T05:46:40.123Z"
    assert AbdmEcdhService().generate_key_pair(1)["keyMaterial"]["dhPublicKey"]["expiry"] == "2025-12-06T06:46:40.123Z"
