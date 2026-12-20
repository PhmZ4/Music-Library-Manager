"""Vague 3 — régime de logs unique (audit P4).

Avant : messages non structurés (iso.log / doublons.log texte brut,
prints au démarrage, échecs d'écriture perdus dans les réponses HTTP).
Maintenant :
- un seul logger « mlm » (enfants : mlm.iso, mlm.doublons, mlm.auth,
  mlm.edition, mlm.enrich, mlm.caa, mlm.quarantaine, mlm.corbeille,
  mlm.job, mlm.main, mlm.scan, mlm.taches, mlm.cue)
- format : horodatage UTC | NIVEAU | module | message
- stdout (docker logs) + fichier <data>/mlm.log avec rotation (10 Mo × 5)
- tag_writes (D7) reste la source de vérité du *quoi* a été écrit ;
  les logs traçent les *événements* et les *échecs*.

Événements logués au minimum (audit P4) :
- login succès / échec / verrouillage (avec IP)
- échecs d'écriture de tags (fichier + erreur)
- démarrage / fin / erreur de chaque job (hash, mesure, ISO)
- tout déplacement disque (corbeille, purge, quarantaine, ISO)
- téléchargements de pochettes Cover Art Archive
"""
import logging
import time
from logging.handlers import RotatingFileHandler

_FMT = "%(asctime)sZ | %(levelname)-7s | %(name)s | %(message)s"
_INIT = False


def setup(data_dir=None, level=logging.INFO):
    """Configure le logger « mlm » (idempotent, à appeler une fois au boot)."""
    global _INIT
    if _INIT:
        return
    log = logging.getLogger("mlm")
    log.setLevel(level)
    fmt = logging.Formatter(_FMT, datefmt="%Y-%m-%dT%H:%M:%S")
    fmt.converter = time.gmtime  # horodatages UTC systématiques
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    log.addHandler(sh)
    try:
        if data_dir is None:
            from . import db
            data_dir = db.data_dir()
        fh = RotatingFileHandler(
            f"{data_dir.rstrip('/')}/mlm.log",
            maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except Exception:
        pass  # data_dir non accessible → stdout uniquement (pas de crash)
    _INIT = True


def get(nom=None) -> logging.Logger:
    """Renvoie le logger « mlm » ou un enfant « mlm.<nom> »."""
    return logging.getLogger("mlm" + (f".{nom}" if nom else ""))
