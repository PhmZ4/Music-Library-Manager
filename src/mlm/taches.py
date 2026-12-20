"""Tâche nocturne : scan rapide → hash → DR (indexation auto des ajouts).

Objectif : la musique ajoutée hors de l'application (copie sur le disque
USB, synchronisation) est indexée, hashée et mesurée DR chaque nuit, sans
intervention manuelle.

Principes :
- Réutilise les fonctions de job existantes de l'app (scan.demarrer_scan,
  doublons.lancer_hash, doublons.lancer_dr) : aucun chemin de code parallèle,
  les jobs apparaissent sur la page Jobs comme les lancements manuels.
- Strictement séquentiel : le hash ne démarre qu'une fois le job de scan
  terminé, le DR une fois le hash terminé (c'est le scan qui rend les
  nouveaux fichiers visibles aux deux autres).
- Aucune interférence : si un job quelconque est déjà en cours au déclenchement
  (lancement manuel), la nuit est sautée — un job de DR de plusieurs jours
  reporte simplement la tâche.
- Chaque étape est un non-événement quand rien n'est à faire (« toutes les
  pistes sont déjà hashées » / « déjà mesurées ») : une nuit calme ne coûte
  qu'un scan rapide (quelques secondes).
- Échec du scan = chaîne interrompue (catalogue désynchronisé) ; échec du
  hash ne bloque pas le DR (les deux sont indépendants).
- Aucune écriture sur les fichiers audio : scan, hash et DR sont en lecture
  seule sur la bibliothèque ; seule la base SQLite est écrite.

Planification : MLM_INDEXATION_HOUR (défaut 3, heure locale du conteneur),
désactivation par MLM_INDEXATION_OFF=1. Documentation :
docs/taches-nocturnes.md.
"""
import threading
import time
from datetime import datetime, timedelta

from . import config, db, doublons, logs, scan

TIMEOUT_SCAN = 4 * 3600    # s — scan rapide de 28 k pistes : quelques minutes
TIMEOUT_HASH = 12 * 3600   # s — hash des seules pistes nouvelles
TIMEOUT_DR = 72 * 3600     # s — DR des seules pistes nouvelles (DSD lent)
SONDAGE = 10               # s — intervalle entre deux vérifications d'un job


def _log():
    return logs.get("taches")


def _statut_job(job_id: int):
    c = db.connect()
    try:
        row = c.execute("SELECT statut FROM jobs WHERE id=?", (job_id,)).fetchone()
        return row["statut"] if row else None
    finally:
        c.close()


def _attendre_fin(job_id: int, timeout: int) -> bool:
    """Attend que le job ne soit plus « en_cours ». True s'il est « terminee »."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        statut = _statut_job(job_id)
        if statut in ("terminee", "echec"):
            return statut == "terminee"
        time.sleep(SONDAGE)
    _log().error("job %d : timeout après %d h — chaîne interrompue",
                 job_id, timeout // 3600)
    return False


def jobs_en_cours() -> int:
    """Nombre de jobs en cours (tous types) — garde d'interférence."""
    c = db.connect()
    try:
        return c.execute(
            "SELECT COUNT(*) FROM jobs WHERE statut='en_cours'").fetchone()[0]
    finally:
        c.close()


def executer() -> str:
    """Exécute une chaîne complète : scan rapide → hash → DR. Retourne un résumé."""
    log = _log()
    resume = []

    # 1/3 — scan rapide : indexe les fichiers nouveaux ou modifiés
    # (comparaison mtime + taille — cf. scan.py).
    r = scan.demarrer_scan("rapide")
    if "job_id" not in r:
        msg = f"scan non lancé : {r.get('erreur')}"
        log.warning(msg)
        return msg
    log.info("scan rapide job %d démarré", r["job_id"])
    if not _attendre_fin(r["job_id"], TIMEOUT_SCAN):
        msg = "scan en échec ou timeout — chaîne interrompue"
        log.error(msg)
        return msg
    resume.append("scan ok")

    # 2/3 — hash des pistes sans hash (fichiers nouveaux ou modifiés).
    r = doublons.lancer_hash()
    if r.get("ok"):
        log.info("hash job %d démarré (%d pistes)", r["job"], r["total"])
        resume.append("hash ok (%d pistes)" % r["total"]
                      if _attendre_fin(r["job"], TIMEOUT_HASH)
                      else "hash en échec ou timeout")
    else:
        resume.append("hash : rien à faire")

    # 3/3 — DR (LRA/LUFS) des pistes sans mesure.
    r = doublons.lancer_dr()
    if r.get("ok"):
        log.info("DR job %d démarré (%d pistes)", r["job"], r["total"])
        resume.append("DR ok (%d pistes)" % r["total"]
                      if _attendre_fin(r["job"], TIMEOUT_DR)
                      else "DR en échec ou timeout")
    else:
        resume.append("DR : rien à faire")

    msg = " — ".join(resume)
    log.info("indexation nocturne terminée : %s", msg)
    return msg


def _prochaine_exec(heure: int) -> datetime:
    """Prochaine exécution : aujourd'hui à `heure` si encore devant, sinon demain."""
    maintenant = datetime.now()
    nxt = maintenant.replace(hour=heure % 24, minute=0, second=0, microsecond=0)
    if nxt <= maintenant:
        nxt += timedelta(days=1)
    return nxt


def planifier():
    """Démarre le thread planificateur (no-op si MLM_INDEXATION_OFF=1)."""
    if config.INDEXATION_OFF:
        logs.get("main").info(
            "indexation nocturne désactivée (MLM_INDEXATION_OFF=1)")
        return
    heure = config.INDEXATION_HOUR

    def _boucle():
        while True:
            nxt = _prochaine_exec(heure)
            attente = (nxt - datetime.now()).total_seconds()
            logs.get("taches").info(
                "prochaine indexation nocturne : %s (%dh, heure locale du "
                "conteneur)", nxt.isoformat(timespec="minutes"), heure)
            time.sleep(max(attente, 1.0))
            try:
                if jobs_en_cours():
                    logs.get("taches").warning(
                        "un job est déjà en cours — indexation nocturne "
                        "reportée à demain")
                    continue
                executer()
            except Exception as e:
                logs.get("taches").error("indexation nocturne : %s", e)

    threading.Thread(target=_boucle, daemon=True,
                     name="indexation-nocturne").start()