"""Configuration de l'application (vague config.yaml).

Ordre de priorité : défauts codés < fichier config.yaml < variables MLM_*.

Le fichier (par défaut /data/config.yaml, surchargeable via MLM_CONFIG)
est optionnel : sans lui, l'application se comporte exactement comme avant.
Les variables d'environnement MLM_* écrasent toujours le fichier.

Sécurité : le mot de passe (MLM_PASSWORD) reste exclusivement une variable
d'environnement — toute clé de mot de passe trouvée dans le fichier est
ignorée avec un avertissement.

Format YAML supporté : sous-ensemble suffisant pour la configuration
(mappages imbriqués à 2 espaces, scalaires, commentaires, guillemets).
Aucune dépendance externe (le parser est volontairement minimaliste et
strict : une ligne mal formée est ignorée avec un avertissement, jamais
un crash au démarrage).
"""
import logging
import os

_log = logging.getLogger("mlm.config")

CONFIG_FILE = os.environ.get("MLM_CONFIG", "/data/config.yaml")

# --- défauts codés (le plus bas de la priorité) ---
_DEFAUTS = {
    "serveur": {"port": 8080},
    "bibliotheque": {
        "racine_conteneur": "/music",
        "prefixe_hote": None,   # None => défaut = racine_conteneur (cf. db.py)
    },
    "base": {
        "chemin": "/data/mlm.db",
        "dossier_donnees": "/data",
    },
    "indexation_nocturne": {
        "heure": 3,
        "desactivee": False,
    },
}

_BOOL_OK = {"1", "true", "oui", "yes", "on"}
_BOOL_KO = {"0", "false", "non", "no", "off", ""}

# Clés interdites dans le fichier (secrets) — toujours en variable d'env.
_INTERDITES = ("mot_de_passe", "password", "passwd")


def _avertir(msg: str):
    """Avertissement non bloquant (avant ou après configuration du logging)."""
    try:
        _log.warning(msg)
    except Exception:
        pass


def _parser(texte: str) -> dict:
    """Parse le sous-ensemble YAML : mappages imbriqués (indentation paire),
    'cle: valeur', commentaires '#', scalaires bruts. Retourne un dict."""
    resultat: dict = {}
    # pile de (niveau_indentation, dict_courant)
    pile = [(-1, resultat)]
    for no_ligne, ligne in enumerate(texte.splitlines(), 1):
        if not ligne.strip() or ligne.strip().startswith("#"):
            continue
        if "\t" in ligne.split("#", 1)[0]:
            _avertir(f"config.yaml ligne {no_ligne} : tabulation ignorée")
            continue
        indent = len(ligne) - len(ligne.lstrip(" "))
        contenu = ligne.strip()
        if ":" not in contenu:
            _avertir(f"config.yaml ligne {no_ligne} : « {contenu} » ignoré")
            continue
        cle, _, valeur = contenu.partition(":")
        cle = cle.strip()
        valeur = valeur.split(" #", 1)[0].strip().strip("\"'")
        # remonter la pile jusqu'au bon niveau
        while pile and indent <= pile[-1][0]:
            pile.pop()
        if not pile:
            _avertir(f"config.yaml ligne {no_ligne} : indentation incohérente, ignorée")
            continue
        parent = pile[-1][1]
        if valeur == "":
            sous: dict = {}
            parent[cle] = sous
            pile.append((indent, sous))
        else:
            parent[cle] = valeur
    return resultat


def _charger_fichier(chemin: str) -> dict:
    if not os.path.isfile(chemin):
        return {}
    try:
        with open(chemin, encoding="utf-8") as f:
            return _parser(f.read())
    except OSError as e:
        _avertir(f"config.yaml illisible ({e}) — défauts utilisés")
        return {}


def _entite(cle: str) -> bool:
    v = str(cle).strip().lower()
    if v in _BOOL_OK:
        return True
    if v in _BOOL_KO:
        return False
    _avertir(f"config.yaml : booléen invalide « {cle} » — défaut utilisé")
    return False


def _entier(cle: str, borne_bas: int, borne_haut: int, defaut: int) -> int:
    try:
        v = int(str(cle).strip())
    except ValueError:
        _avertir(f"config.yaml : « {cle} » n'est pas un entier — défaut {defaut}")
        return defaut
    if not (borne_bas <= v <= borne_haut):
        _avertir(f"config.yaml : « {cle} » hors plage {borne_bas}-{borne_haut} — défaut {defaut}")
        return defaut
    return v


def _valeurs() -> dict:
    """Fusion défauts < fichier < env, avec validation. Retourne le dict final."""
    fichier = _charger_fichier(CONFIG_FILE)
    for cle in list(fichier):
        if cle.lower() in _INTERDITES:
            _avertir(f"config.yaml : clé « {cle} » ignorée (secrets = variables d'environnement uniquement)")
            fichier.pop(cle)

    def fusion(noeud, defaut):
        out = dict(defaut)
        if isinstance(noeud, dict):
            for cle, valeur in noeud.items():
                if cle in out:
                    out[cle] = valeur
                else:
                    _avertir(f"config.yaml : clé inconnue « {cle} » ignorée")
        return out

    cfg = fusion(fichier.get("serveur", {}), _DEFAUTS["serveur"])
    cfg["port"] = _entier(cfg["port"], 1, 65535, _DEFAUTS["serveur"]["port"])
    # env au-dessus du fichier
    if os.environ.get("MLM_PORT"):
        cfg["port"] = _entier(os.environ["MLM_PORT"], 1, 65535, cfg["port"])

    biblio = fusion(fichier.get("bibliotheque", {}), _DEFAUTS["bibliotheque"])
    if os.environ.get("MLM_MUSIC_ROOT"):
        biblio["racine_conteneur"] = os.environ["MLM_MUSIC_ROOT"]
    if os.environ.get("MLM_MUSIC_HOST_PREFIX"):
        biblio["prefixe_hote"] = os.environ["MLM_MUSIC_HOST_PREFIX"]

    base = fusion(fichier.get("base", {}), _DEFAUTS["base"])
    if os.environ.get("MLM_DB_PATH"):
        base["chemin"] = os.environ["MLM_DB_PATH"]
    if os.environ.get("MLM_DATA_DIR"):
        base["dossier_donnees"] = os.environ["MLM_DATA_DIR"]

    nuit = fusion(fichier.get("indexation_nocturne", {}), _DEFAUTS["indexation_nocturne"])
    nuit["heure"] = _entier(nuit["heure"], 0, 23, _DEFAUTS["indexation_nocturne"]["heure"])
    nuit["desactivee"] = _entite(nuit["desactivee"])
    if os.environ.get("MLM_INDEXATION_HOUR"):
        nuit["heure"] = _entier(os.environ["MLM_INDEXATION_HOUR"], 0, 23, nuit["heure"])
    if os.environ.get("MLM_INDEXATION_OFF") is not None and \
            os.environ["MLM_INDEXATION_OFF"].strip() != "":
        nuit["desactivee"] = _entite(os.environ["MLM_INDEXATION_OFF"])

    return {"serveur": cfg, "bibliotheque": biblio,
            "base": base, "indexation_nocturne": nuit}


_C = _valeurs()

PORT = _C["serveur"]["port"]
DB_PATH = _C["base"]["chemin"]
DATA_DIR = _C["base"]["dossier_donnees"]
MUSIC_ROOT = _C["bibliotheque"]["racine_conteneur"]
MUSIC_HOST_PREFIX = _C["bibliotheque"]["prefixe_hote"] or MUSIC_ROOT
INDEXATION_HOUR = _C["indexation_nocturne"]["heure"]
INDEXATION_OFF = _C["indexation_nocturne"]["desactivee"]
