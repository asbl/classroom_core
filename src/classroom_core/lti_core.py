"""LTI-1.3-Primitive — Port aus miniworlds-lti/app (state, keys, pseudonym, verify).

Der Launch-Zustand reist verschlüsselt im `state`-Parameter; geprüft wird gegen die
JWKS der Plattform. Pseudonym = HMAC-SHA256(Salz des Schuljahres, iss|deployment|context|sub) —
der Server speichert weder `sub` noch Name/E-Mail.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, field

import jwt
from cryptography.exceptions import InvalidTag

from .config import school_year as current_school_year
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

IV_BYTES = 12

CLAIM_MESSAGE_TYPE = "https://purl.imsglobal.org/spec/lti/claim/message_type"
CLAIM_VERSION = "https://purl.imsglobal.org/spec/lti/claim/version"
CLAIM_DEPLOYMENT_ID = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
CLAIM_TARGET_LINK_URI = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
CLAIM_ROLES = "https://purl.imsglobal.org/spec/lti/claim/roles"
CLAIM_CONTEXT = "https://purl.imsglobal.org/spec/lti/claim/context"
CLAIM_RESOURCE_LINK = "https://purl.imsglobal.org/spec/lti/claim/resource_link"
CLAIM_CUSTOM = "https://purl.imsglobal.org/spec/lti/claim/custom"
CLAIM_DEEP_LINK_SETTINGS = "https://purl.imsglobal.org/spec/lti/claim/deep_linking_settings"
CLAIM_MEMBERSHIPS_URL = "https://purl.imsglobal.org/spec/lti/claim/context_memberships_url"

MESSAGE_RESOURCE_LINK = "LtiResourceLinkRequest"
MESSAGE_DEEP_LINKING = "LtiDeepLinkingRequest"
MESSAGE_DEEP_LINKING_RESPONSE = "LtiDeepLinkingResponse"
ERLAUBTE_MESSAGE_TYPES = (MESSAGE_RESOURCE_LINK, MESSAGE_DEEP_LINKING)
LTI_VERSION = "1.3.0"

LEARNER = "learner"
TEACHER = "teacher"
ANONYMOUS = "anonymous"

STAFF_MARKERS = ("#Instructor", "Instructor#", "#Administrator", "#ContentDeveloper", "#Manager")


class LaunchError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class SealedState:
    nonce: str
    issuer: str
    target: str
    hint: str | None
    expires_at: float
    deployment: str | None = None   # nur Deep-Linking-Ticket: deployment_id für die signierte Antwort


def seal(*, key: bytes, nonce: str, issuer: str, target: str, hint: str | None = None,
         now: float | None = None, ttl_seconds: int = 300, deployment: str | None = None) -> str:
    expires_at = (now if now is not None else time.time()) + ttl_seconds
    payload = json.dumps({"n": nonce, "i": issuer, "t": target, "h": hint, "e": expires_at,
                          "d": deployment}).encode()
    iv = os.urandom(IV_BYTES)
    return _encode(iv + AESGCM(key).encrypt(iv, payload, None))


def open_sealed(key: bytes, token: str, now: float | None = None) -> SealedState | None:
    try:
        raw = _decode(token)
        data = json.loads(AESGCM(key).decrypt(raw[:IV_BYTES], raw[IV_BYTES:], None))
        state = SealedState(nonce=str(data["n"]), issuer=str(data["i"]), target=str(data["t"]),
                            hint=(str(data["h"]) if data.get("h") else None), expires_at=float(data["e"]),
                            deployment=(str(data["d"]) if data.get("d") else None))
    except (InvalidTag, KeyError, TypeError, ValueError):
        return None
    if state.expires_at < (now if now is not None else time.time()):
        return None
    return state


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class NonceStore:
    """Einmalige LTI-Nonces (nur im Arbeitsspeicher, TTL-bereinigt).

    LTI 1.3 verlangt, dass jede `nonce` nur einmal angenommen wird: ein abgefangenes
    (state, id_token)-Paar darf nicht innerhalb der State-TTL erneut eingespielt werden.
    """

    def __init__(self, ttl_seconds: int = 300):
        self._ttl = ttl_seconds
        self._used: dict[str, float] = {}

    def consume(self, nonce: str, now: float | None = None) -> bool:
        """True, wenn die Nonce neu ist (und jetzt als verbraucht gilt), sonst False."""
        now = now if now is not None else time.time()
        self._used = {n: exp for n, exp in self._used.items() if exp > now}
        if nonce in self._used:
            return False
        self._used[nonce] = now + self._ttl
        return True


def _decode(token: str) -> bytes:
    return base64.urlsafe_b64decode(token.encode() + b"=" * (-len(token) % 4))


def pseudonym(*, salt: str, issuer: str, deployment_id: str, context_id: str, subject: str) -> str:
    """HMAC-SHA256 über Plattform, Einsatz, Kurs und sub — stabil über Geräte und Tage,
    mit dem Schuljahres-Salz vergessen."""
    message = "\x1f".join(["1", issuer, deployment_id, context_id, subject]).encode()
    return hmac.new(salt.encode(), message, hashlib.sha256).hexdigest()


def load_private_key(pem: str) -> RSAPrivateKey:
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    if not isinstance(key, RSAPrivateKey):
        raise ValueError("LTI_TOOL_KEY muss ein RSA-Schlüssel im PEM-Format sein.")
    return key


def public_jwks(private_key: RSAPrivateKey, kid: str) -> dict:
    numbers = private_key.public_key().public_numbers()
    return {"keys": [{"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid,
                      "n": _b64(numbers.n), "e": _b64(numbers.e)}]}


def generate_private_pem() -> str:
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(encoding=serialization.Encoding.PEM,
                             format=serialization.PrivateFormat.PKCS8,
                             encryption_algorithm=serialization.NoEncryption()).decode()


def _b64(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@dataclass(frozen=True)
class Launch:
    mode: str
    target: str
    issuer: str
    client_id: str
    deployment_id: str
    context_id: str | None
    resource_link_id: str | None
    custom: dict = field(default_factory=dict)
    pseudonym: str | None = None
    message_type: str = MESSAGE_RESOURCE_LINK
    deep_link_return_url: str | None = None   # nur bei LtiDeepLinkingRequest
    memberships_url: str | None = None         # NRPS-Endpunkt des Kurses (nur URL)


class StaticKeys:
    """Tests/eigene Plattform: fester öffentlicher Schlüssel statt JWKS-Abruf."""

    def __init__(self, key):
        self.key = key

    async def public_key(self, platform, kid):
        return self.key


class JwksCache:
    """Öffentliche Schlüssel der Plattformen — nur im Arbeitsspeicher."""

    def __init__(self, ttl_seconds: float = 600.0, min_refetch_seconds: float = 10.0, client=None):
        self.ttl_seconds = ttl_seconds
        self.min_refetch_seconds = min_refetch_seconds
        self._client = client
        self._entries: dict = {}

    async def public_key(self, platform, kid):
        fetched_at, known = self._entries.get(platform.issuer, (0.0, {}))
        fresh = fetched_at and (time.time() - fetched_at) < self.ttl_seconds
        if kid in known:
            return known[kid]
        if fresh and (time.time() - fetched_at) < self.min_refetch_seconds:
            raise LaunchError(401, "unknown_key")
        response = await self._client.get(platform.jwks_url) if self._client else await self._fetch(platform)
        if response.status_code != 200:
            raise LaunchError(401, "keys_unreachable")
        keys = {}
        for entry in (response.json().get("keys") or []):
            try:
                keys[str(entry["kid"])] = jwt.algorithms.RSAAlgorithm.from_jwk(entry)
            except (KeyError, ValueError):
                continue
        self._entries[platform.issuer] = (time.time(), keys)
        if kid not in keys:
            raise LaunchError(401, "unknown_key")
        return keys[kid]

    async def _fetch(self, platform):
        import httpx
        async with httpx.AsyncClient(timeout=5.0) as client:
            return await client.get(platform.jwks_url)


async def verify_launch(*, id_token: str, state: SealedState, settings, keys, now: float | None = None) -> Launch:
    """Signatur, Empfänger, Ablauf, Nonce, Einsatz, Nachrichtenart — und nichts davon bleibt gespeichert."""
    platform = settings.platform(state.issuer)
    if platform is None:
        raise LaunchError(400, "unknown_issuer")
    try:
        kid = jwt.get_unverified_header(id_token).get("kid")
        public_key = await keys.public_key(platform, kid)
        claims = jwt.decode(id_token, key=public_key, algorithms=["RS256"],
                            audience=platform.client_id, issuer=platform.issuer,
                            leeway=60, options={"require": ["exp", "iat", "iss", "aud", "nonce"]})
    except LaunchError:
        raise
    except Exception:
        raise LaunchError(401, "bad_token") from None
    azp = claims.get("azp")
    if azp and azp != platform.client_id:
        raise LaunchError(401, "bad_azp")
    if claims.get("nonce") != state.nonce:
        raise LaunchError(401, "bad_nonce")
    deployment_id = str(claims.get(CLAIM_DEPLOYMENT_ID) or "")
    if deployment_id not in platform.deployment_ids:
        raise LaunchError(401, "bad_deployment")
    message_type = str(claims.get(CLAIM_MESSAGE_TYPE) or "")
    if message_type not in ERLAUBTE_MESSAGE_TYPES:
        raise LaunchError(400, "bad_message_type")
    if claims.get(CLAIM_VERSION) != LTI_VERSION:
        raise LaunchError(400, "bad_version")
    target = str(claims.get(CLAIM_TARGET_LINK_URI) or "")
    if not target or target != state.target:
        raise LaunchError(400, "bad_target")
    deep_link_return_url = None
    if message_type == MESSAGE_DEEP_LINKING:
        settings_claim = claims.get(CLAIM_DEEP_LINK_SETTINGS) or {}
        url = str(settings_claim.get("deep_link_return_url") or "")
        if not url.startswith("https://"):
            raise LaunchError(400, "bad_deep_link_return_url")
        deep_link_return_url = url
    memberships_url = claims.get(CLAIM_MEMBERSHIPS_URL)
    if memberships_url is not None:
        memberships_url = str(memberships_url)
        if not memberships_url.startswith("https://"):
            memberships_url = None
    roles = [str(r) for r in (claims.get(CLAIM_ROLES) or [])]
    subject = claims.get("sub")
    if subject is None:
        mode = ANONYMOUS
    elif any(m in r for r in roles for m in STAFF_MARKERS):
        mode = TEACHER
    else:
        mode = LEARNER
    context = claims.get(CLAIM_CONTEXT) or {}
    resource_link = claims.get(CLAIM_RESOURCE_LINK) or {}
    binding = None
    if mode == LEARNER:
        salt = settings.lti_salt(current_school_year())
        if not salt:
            raise LaunchError(503, "salt_missing")
        binding = pseudonym(salt=salt, issuer=platform.issuer, deployment_id=deployment_id,
                            context_id=str(context.get("id") or ""), subject=str(subject))
    return Launch(mode=mode, target=target, issuer=platform.issuer, client_id=platform.client_id,
                  deployment_id=deployment_id,
                  context_id=(str(context["id"]) if context.get("id") else None),
                  resource_link_id=(str(resource_link["id"]) if resource_link.get("id") else None),
                  custom={str(k): str(v) for k, v in (claims.get(CLAIM_CUSTOM) or {}).items()},
                  pseudonym=binding,
                  message_type=message_type,
                  deep_link_return_url=deep_link_return_url,
                  memberships_url=memberships_url)
