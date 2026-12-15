"""Authentification par mot de passe — accès LAN (docs/rapports/lan-access.md).

Token signé sans état : <expiration_hex>.<hmac_sha256(secret, expiration_hex)>
Le secret est dérivé du mot de passe (variable MLM_PASSWORD) par PBKDF2.
Aucune donnée de session n'est stockée (pas de table, pas de fichier).

Si MLM_PASSWORD n'est pas défini, l'authentification est désactivée :
comportement historique — et l'application n'écoute que sur 127.0.0.1
(vague 2, P2.1).

Vague 2, P3.2 : le secret dérivé (PBKDF2 100 k itérations ≈ 13 ms) est
calculé une seule fois et mis en cache — il était recalculé à chaque
requête (middleware).
Vague 2, P2.5 : verrouillage anti brute-force simple (par IP, en mémoire ;
l'application est mono-processus).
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


# ----------------------------------------------------------------------
# PBKDF2 avec cache (P3.2)
# ----------------------------------------------------------------------
_secret_cache: dict[str, bytes] = {}


def _secret() -> bytes:
    mdp = os.environ["MLM_PASSWORD"]
    s = _secret_cache.get(mdp)
    if s is None:
        s = hashlib.pbkdf2_hmac("sha256", mdp.encode("utf-8"), _SALT, 100_000)
        _secret_cache[mdp] = s
    return s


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


# ----------------------------------------------------------------------
# Anti brute-force (P2.5) — par IP, en mémoire (mono-processus)
# ----------------------------------------------------------------------
SEUIL_ECHECS = 10      # échecs consécutifs avant verrouillage
DUREE_BLOCAGE_S = 600  # 10 minutes
_echecs: dict[str, list] = {}  # ip -> [nb, ts_premier, ts_verrou_jusqua]


def verrouille(ip: str) -> int:
    """Temps restant de verrouillage (secondes), 0 si non verrouillé."""
    e = _echecs.get(ip)
    if not e:
        return 0
    if e[2] > time.time():
        return int(e[2] - time.time())
    return 0


def enregistrer_essai(ip: str, reussi: bool):
    if reussi:
        _echecs.pop(ip, None)
        return
    now = time.time()
    if len(_echecs) > 1000:  # purge des entrées anciennes (liste bornée)
        for k in [k for k, v in _echecs.items()
                  if v[2] and v[2] < now - DUREE_BLOCAGE_S * 2]:
            _echecs.pop(k, None)
    e = _echecs.get(ip)
    if e and e[2] > now:
        return  # déjà verrouillé
    nb = 1 if (e is None or e[2] > 0 and e[2] <= now) else e[0] + 1
    if nb >= SEUIL_ECHECS:
        _echecs[ip] = [nb, now, now + DUREE_BLOCAGE_S]
    else:
        _echecs[ip] = [nb, now, 0]
