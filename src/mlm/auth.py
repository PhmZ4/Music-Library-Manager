"""Authentification par mot de passe — accès LAN (docs/rapports/lan-access.md).

Token signé sans état : <expiration_hex>.<hmac_sha256(secret, expiration_hex)>
Le secret est dérivé du mot de passe (variable MLM_PASSWORD) par PBKDF2.
Aucune donnée de session n'est stockée (pas de table, pas de fichier).

Si MLM_PASSWORD n'est pas défini, l'authentification est désactivée :
comportement historique (boucle locale + tunnel SSH).
"""
import hashlib
import hmac
import os
import secrets
import time

COOKIE = "mlm_session"
DUREE_SESSION_S = 7 * 24 * 3600  # 7 jours

_SALT = b"music-library-manager-session-v1"


def actif() -> bool:
    """L'authentification est-elle activée (mot de passe défini) ?"""
    return bool(os.environ.get("MLM_PASSWORD"))


def _secret() -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", os.environ["MLM_PASSWORD"].encode("utf-8"), _SALT, 100_000)


def creer_token() -> str:
    exp = format(int(time.time()) + DUREE_SESSION_S, "x")
    sig = hmac.new(_secret(), exp.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def token_valide(token: str | None) -> bool:
    if not token:
        return False
    parts = token.split(".", 1)
    if len(parts) != 2:
        return False
    exp, sig = parts
    try:
        if int(exp, 16) < time.time():
            return False
    except ValueError:
        return False
    attendu = hmac.new(_secret(), exp.encode("ascii"), hashlib.sha256).hexdigest()
    return secrets.compare_digest(sig, attendu)


def verifier_mot_de_pass(entree: str) -> bool:
    return secrets.compare_digest(
        entree.encode("utf-8"), os.environ["MLM_PASSWORD"].encode("utf-8"))
