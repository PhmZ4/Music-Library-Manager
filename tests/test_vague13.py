"""Batterie vague 13 — détection cue sheets : cache disque persistant +
re-walk en arrière-plan (stale-while-revalidate). Sans réseau, sans ffmpeg.

Exécution (depuis la racine du dépôt) : python3 tests/test_vague13.py
"""
import json
import os
import sys
import tempfile
import time
import types

# ----------------------------------------------------------------------
# 1. Environnement de test (avant tout import mlm.*)
# ----------------------------------------------------------------------
TESTDIR = tempfile.mkdtemp(prefix="mlm-v13-")
os.environ["MLM_DATA_DIR"] = TESTDIR
os.environ["MLM_DB_PATH"] = os.path.join(TESTDIR, "test.db")
os.environ["MLM_MUSIC_ROOT"] = os.path.join(TESTDIR, "music")
os.environ["MLM_MUSIC_HOST_PREFIX"] = "/host/music"
os.makedirs(os.environ["MLM_MUSIC_ROOT"], exist_ok=True)

# Dépôt : tests/ -> ../src. Sinon (copie hors dépôt), chemin absolu.
_ICI = os.path.dirname(os.path.abspath(__file__))
_POUR_SRC = os.path.join(_ICI, "..", "src")
if os.path.isdir(os.path.join(_POUR_SRC, "mlm")):
    sys.path.insert(0, _POUR_SRC)
else:
    sys.path.insert(0, "/data/hermes-depots/Music-Library-Manager/src")

# Stub mutagen : tags.py l'importe au niveau module ; absent du bac à sable.
try:
    import mutagen  # noqa: F401
except ImportError:
    for _nom, _attrs in (("mutagen", {}),
                         ("mutagen.flac", {"FLAC": object}),
                         ("mutagen.dsf", {"DSF": object}),
                         ("mutagen.wave", {"WAVE": object})):
        _mod = types.ModuleType(_nom)
        for _k, _v in _attrs.items():
            setattr(_mod, _k, _v)
        sys.modules[_nom] = _mod

from mlm import cues  # noqa: E402

MUSIC = os.environ["MLM_MUSIC_ROOT"]

CUE_VALIDE = """REM DATE 2001
TITLE {album}
PERFORMER {artiste}
FILE "{fichier}" FLAC
  TRACK 01 AUDIO
    TITLE Piste 1
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE Piste 2
    INDEX 01 05:00:00
"""

_N_OK = [0]


def OK(msg):
    _N_OK[0] += 1
    print(f"  ok {_N_OK[0]:02d} — {msg}")


def creer_album(rel, album, artiste="Artiste", fichier="album.flac", n_cues=1):
    d = os.path.join(MUSIC, rel)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, fichier), "wb") as f:
        f.write(b"\0" * 1024)
    for i in range(n_cues):
        with open(os.path.join(d, f"cue{i}.cue"), "w", encoding="utf-8") as f:
            f.write(CUE_VALIDE.format(album=album, artiste=artiste, fichier=fichier))
    return d


def lire_cache_disque():
    with open(cues._chemin_cache_disque(), encoding="utf-8") as f:
        return json.load(f)


def attendre_refresh(timeout=10.0):
    """Attend la fin du re-walk arrière-plan (flag libéré)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not cues._refresh_en_cours:
            return True
        time.sleep(0.02)
    return False


# ----------------------------------------------------------------------
print("Batterie vague 13 — cache disque + re-walk arrière-plan")

# T1 : première détection — walk synchrone, résultat écrit sur disque.
creer_album("Classique/Artiste A/Album1", "Album1")
creer_album("Jazz/Artiste B/Album2", "Album2", n_cues=2)  # ignoré : 2 cues
det = cues.detecter()
assert len(det["eclatables"]) == 1, det
assert det["eclatables"][0]["rel"] == "Classique/Artiste A/Album1"
assert det["eclatables"][0]["n_pistes"] == 2
assert len(det["ignores"]) == 1, det
assert "ts" in det
assert cues._chemin_cache_disque().is_file()
assert len(lire_cache_disque()["eclatables"]) == 1
OK("première détection : 1 éclatable + 1 ignoré, cache disque écrit")

# T2 : cache périmé — valeur connue servie immédiatement, re-walk en
# arrière-plan ; mémoire ET disque mis à jour.
creer_album("Jazz/Artiste C/Album3", "Album3")
cues._detect_cache["ts"] = 0.0  # simule > 60 s depuis la dernière détection
t0 = time.time()
det = cues.detecter()
assert time.time() - t0 < 1.0, "detecter() ne doit plus bloquer"
assert len(det["eclatables"]) == 1, "doit servir la dernière valeur connue"
assert attendre_refresh(), "re-walk arrière-plan non terminé"
det2 = cues.detecter()
assert len(det2["eclatables"]) == 2, det2
assert {a["rel"] for a in det2["eclatables"]} == {
    "Classique/Artiste A/Album1", "Jazz/Artiste C/Album3"}
assert len(lire_cache_disque()["eclatables"]) == 2
OK("cache périmé : réponse immédiate (valeur connue) + re-walk en "
   "arrière-plan, mémoire et disque actualisés")

# T3 : redémarrage simulé (mémoire vide) — valeur lue sur DISQUE sans walk ;
# un re-walk qui échoue (bibliothèque indisponible) n'écrase rien.
cues._detect_cache.update(ts=0.0, valeur=None)
_scan_reel = cues._detecter_scan
appels = []


def _scan_indisponible():
    appels.append(1)
    return None


cues._detecter_scan = _scan_indisponible
try:
    det = cues.detecter()
    assert len(det["eclatables"]) == 2, "valeur disque non servie"
    assert attendre_refresh()
finally:
    cues._detecter_scan = _scan_reel
assert len(appels) >= 1, "le re-walk arrière-plan aurait dû être lancé"
assert len(lire_cache_disque()["eclatables"]) == 2, "disque écrasé à tort"
OK("redémarrage : cache disque servi sans walk ; re-walk échoué = rien "
   "écrasé")

# T4 : force=True (lancement du job d'éclatement) — scan synchrone ; si la
# bibliothèque est indisponible, liste vide (pas de liste périmée).
cues._detect_cache.update(ts=0.0, valeur=None)
cues._detecter_scan = lambda: None
try:
    det = cues.detecter(force=True)
finally:
    cues._detecter_scan = _scan_reel
assert det["eclatables"] == [] and det["ignores"] == []
OK("force=True : re-walk synchrone, résultat vide si bibliothèque absente")

# T5 : cache disque corrompu — ignoré, walk synchrone qui le réécrit.
with open(cues._chemin_cache_disque(), "w", encoding="utf-8") as f:
    f.write("{corrompu")
cues._detect_cache.update(ts=0.0, valeur=None)
det = cues.detecter()
assert len(det["eclatables"]) == 2, det
assert len(lire_cache_disque()["eclatables"]) == 2
OK("cache disque corrompu : ignoré, réécrit par le walk synchrone")

# T6 : garde-concurrence — au plus un re-walk arrière-plan à la fois.
cues._detect_cache["ts"] = 0.0
compte = []


def _scan_lent():
    compte.append(time.time())
    time.sleep(0.3)
    return None


cues._detecter_scan = _scan_lent
try:
    cues.detecter()
    cues.detecter()
    cues.detecter()
    time.sleep(0.5)
finally:
    cues._detecter_scan = _scan_reel
assert len(compte) == 1, f"{len(compte)} re-walks lancés (1 attendu)"
OK("garde-concurrence : 3 appels en cache périmé = 1 seul re-walk")

print(f"Batterie vague 13 : {_N_OK[0]} tests OK")