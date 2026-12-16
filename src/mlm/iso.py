"""Module ISO — phase 4 (F8) : extraction SACD ISO -> DSF, avec quarantaine.

Règles (cadrage D4/D5/D9 + décision D11) :
- Vérification de l'espace disque AVANT extraction (un DSF extrait pèse 2 à 3x l'ISO)
- Destination : Music/_a_classer/<nom ISO>/  (quarantaine, D5)
- Vérification d'intégrité après extraction (nb pistes vs TOC, en-têtes lisibles)
- Suppression de l'ISO seulement après vérification réussie (D4) ;
  en cas de doute : statut validation_humaine + litige 'doute_iso', ISO conservé
- Paramètre global « conserver les ISO » (settings.keep_iso)
- Aucune suppression sans validation humaine (D11)
"""
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db, indexation, logs

FACTEUR_ESPACE = 2.5          # DSF extrait ~2-3x l'ISO (marge basse)
TIMEOUT_EXTRACTION = 2 * 3600  # 2 h max par ISO
SAKD_EXTRACT = "/usr/local/bin/sacd_extract"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _log(msg: str):
    # Vague 3 P4 : régime de logs unique (iso.log brut supprimé).
    logs.get("iso").info(msg)


def _chemin_iso_ok(chemin_host: str) -> bool:
    """Vague 2 P2.4 : le chemin, après normalisation, doit rester dans la
    bibliothèque (pas de traversée par .., pas de composant vide)."""
    prefix = db.music_host_prefix()
    p = os.path.normpath(chemin_host or "")
    if not p.startswith(prefix + "/"):
        return False
    parts = p[len(prefix) + 1:].split("/")
    return all(parts) and ".." not in parts


def assurer_dossiers():
    """Crée les dossiers de dépôt et de quarantaine s'ils n'existent pas."""
    root = db.music_root().rstrip("/")
    for nom in ("_depot_iso", "_a_classer"):
        d = os.path.join(root, nom)
        os.makedirs(d, exist_ok=True)


def espace_libre() -> int:
    return shutil.disk_usage(db.music_root()).free


def estimation_espace(taille_iso: int) -> int:
    return int(taille_iso * FACTEUR_ESPACE)


def _safe_nom(nom: str) -> str:
    """Nom de dossier de destination : nom de l'ISO normalisé."""
    nom = os.path.splitext(os.path.basename(nom))[0]
    nom = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", nom).strip().replace("  ", " ")
    return nom or "iso"


def info_sacd(chemin_iso_container: str) -> dict | None:
    """Lit les infos disque (sacd_extract -P). Retourne dict ou None si non lisible.

    Format de sortie analysé de façon tolérante : si les pistes ne sont pas
    reconnues, la vérification d'intégrité se fait uniquement sur les en-têtes
    et conduit à une validation humaine (principe : en cas de doute, un humain).
    """
    try:
        p = subprocess.run([SAKD_EXTRACT, "-P", "-i", chemin_iso_container],
                           capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None
    out = p.stdout or ""
    if p.returncode != 0 and not out.strip():
        return None
    info = {"brut": out[:4000], "titre_disque": None, "artiste": None,
            "pistes": [], "nb_pistes": 0}
    # Titres / artiste : lignes « Disc Title : ... » / « Artist : ... » (tolérant)
    m = re.search(r"(?:Disc\s+Title|Title)\s*:\s*(.+)", out, re.IGNORECASE)
    if m:
        info["titre_disque"] = m.group(1).strip()
    m = re.search(r"(?:^|\n)\s*(?:Artist|Composer)\s*:\s*(.+)", out, re.IGNORECASE)
    if m:
        info["artiste"] = m.group(1).strip()
    # Pistes : lignes «   1. Titre » / « 1: Titre » / « 01 Titre »
    for line in out.splitlines():
        m = re.match(r"^\s*(\d{1,2})\s*[.:)]\s+(.+)$", line)
        if m and not m.group(2).strip().lower().startswith(("total", "duration", "track time")):
            info["pistes"].append((int(m.group(1)), m.group(2).strip()))
    if info["pistes"]:
        info["nb_pistes"] = len(info["pistes"])
    if not (info["titre_disque"] or info["artiste"] or info["pistes"]):
        return None  # rien de lisible -> non reconnu comme image SACD utile
    return info


def verifier_integrite(dossier_dest_container: str, pistes_expectees: int | None) -> dict:
    """Vérifie l'extraction : en-têtes lisibles + nombre de pistes.

    Retourne {"ok": bool, "doute": bool, "pistes": n, "detail": str}
    """
    dossier = Path(dossier_dest_container)
    fichiers = sorted(dossier.glob("*.dsf")) if dossier.is_dir() else []
    problemes = []
    n_lisibles = 0
    for f in fichiers:
        try:
            tg = indexation.read_tags(f)
            if tg.get("duree_ms") and tg["duree_ms"] > 0:
                n_lisibles += 1
            else:
                problemes.append(f"{f.name}: durée invalide")
        except Exception as e:
            problemes.append(f"{f.name}: {str(e)[:80]}")
    n = len(fichiers)
    detail = f"{n} piste(s) extraite(s), {n_lisibles} en-tête(s) lisible(s)"
    if pistes_expectees:
        detail += f", {pistes_expectees} attendues (TOC)"
    if not n:
        return {"ok": False, "doute": False, "pistes": 0,
                "detail": "aucun fichier .dsf produit — extraction échouée"}
    if n != n_lisibles:
        return {"ok": False, "doute": True, "pistes": n,
                "detail": detail + " — " + "; ".join(problemes[:5])}
    if pistes_expectees and n != pistes_expectees:
        return {"ok": False, "doute": True, "pistes": n,
                "detail": f"nb de pistes ({n}) != TOC ({pistes_expectees}) — " + detail}
    return {"ok": True, "doute": False, "pistes": n, "detail": detail}


def demarrer_extraction(c, chemin_iso_host: str) -> dict:
    """Crée le job et lance l'extraction en arrière-plan. Retourne le job ou une erreur."""
    if not _chemin_iso_ok(chemin_iso_host) or not os.path.isfile(
            db.container_path(chemin_iso_host)):
        return {"erreur": "fichier ISO introuvable dans la bibliothèque"}
    # Un job déjà actif ?
    row = c.execute("SELECT id FROM iso_jobs WHERE statut IN ('attente','en_cours','verif_integrite')").fetchone()
    if row:
        return {"erreur": f"un job ISO est déjà en cours (job {row['id']})"}
    taille = os.path.getsize(db.container_path(chemin_iso_host))
    besoin = estimation_espace(taille)
    libre = espace_libre()
    if besoin > libre:
        return {"erreur": f"espace disque insuffisant : ~{besoin / 1e9:.1f} Go nécessaires,"
                          f" {libre / 1e9:.1f} Go libres"}
    row = c.execute("SELECT id FROM iso_files WHERE chemin=?", (chemin_iso_host,)).fetchone()
    if not row:
        iso_id = c.execute(
            "INSERT INTO iso_files (chemin, taille, in_depot, statut)"
            " VALUES (?,?,?, 'detecte')",
            (chemin_iso_host, taille,
             1 if "/_depot_iso/" in chemin_iso_host else 0)).lastrowid
    else:
        iso_id = row["id"]
    job_id = c.execute(
        "INSERT INTO iso_jobs (iso_id, statut, demarree_le) VALUES (?, 'attente', ?)",
        (iso_id, _now())).lastrowid
    c.execute("UPDATE iso_files SET statut='en_cours' WHERE id=?", (iso_id,))
    c.commit()
    t = threading.Thread(target=_job_thread, args=(job_id, chemin_iso_host), daemon=True)
    t.start()
    _log(f"job {job_id} démarré : {os.path.basename(chemin_iso_host)} "
         f"({taille / 2**30:.2f} Go, estimation ~{besoin / 2**30:.2f} Go)")
    return {"ok": True, "job": job_id}


def _job_thread(job_id: int, chemin_iso_host: str):
    try:
        _executer(job_id, chemin_iso_host)
    except Exception as e:
        try:
            c = db.connect()
            c.execute("UPDATE iso_jobs SET statut='echec', terminee_le=?, detail=? WHERE id=?",
                      (_now(), f"erreur inattendue : {str(e)[:300]}", job_id))
            c.execute("UPDATE iso_files SET statut='detecte' WHERE id="
                      "(SELECT iso_id FROM iso_jobs WHERE id=?)", (job_id,))
            c.commit()
            c.close()
        except Exception:
            pass
        _log(f"job {job_id} : ERREUR INATTENDUE {e}")


def _executer(job_id: int, chemin_iso_host: str):
    c = db.connect()
    chemin_c = db.container_path(chemin_iso_host)
    stem = _safe_nom(chemin_iso_host)
    dest_host = f"{db.music_host_prefix()}/_a_classer/{stem}"
    dest_c = os.path.join(db.music_root().rstrip("/"), "_a_classer", stem)
    try:
        c.execute("UPDATE iso_jobs SET statut='en_cours', dossier_destination=? WHERE id=?",
                  (dest_host, job_id))
        c.commit()
        _log(f"job {job_id} : extraction de {chemin_iso_host} -> {dest_host}")

        # Infos disque avant extraction (TOC) pour la vérification
        info = info_sacd(chemin_c)
        if info is None:
            c.execute("UPDATE iso_jobs SET statut='echec', terminee_le=?, detail=? WHERE id=?",
                      (_now(), "image non reconnue comme SACD (sacd_extract -P sans résultat lisible)", job_id))
            c.execute("UPDATE iso_files SET statut='detecte' WHERE id="
                      "(SELECT iso_id FROM iso_jobs WHERE id=?)", (job_id,))
            c.commit()
            _log(f"job {job_id} : NON RECONNU comme SACD")
            return
        c.execute("UPDATE iso_jobs SET pistes_expectees=? WHERE id=?",
                  (info["nb_pistes"] or None, job_id))
        c.commit()

        # Reprise après interruption : si la destination existe déjà, on relance
        # (sacd_extract réécrit les fichiers au même nom, pas de doublon)
        os.makedirs(dest_c, exist_ok=True)
        p = subprocess.run(
            [SAKD_EXTRACT, "-s", "-o", dest_c, "-i", chemin_c],
            capture_output=True, text=True, timeout=TIMEOUT_EXTRACTION)
        sortie = (p.stdout or "") + (p.stderr or "")
        _log(f"job {job_id} : sacd_extract rc={p.returncode} — {sortie[-500:]!r}")

        if p.returncode != 0 and not list(Path(dest_c).glob("*.dsf")):
            c.execute("UPDATE iso_jobs SET statut='echec', terminee_le=?, detail=? WHERE id=?",
                      (_now(), f"sacd_extract a échoué (rc={p.returncode}) : {sortie[-300:]!r}", job_id))
            c.execute("UPDATE iso_files SET statut='detecte' WHERE id="
                      "(SELECT iso_id FROM iso_jobs WHERE id=?)", (job_id,))
            c.commit()
            return

        # Vérification d'intégrité
        c.execute("UPDATE iso_jobs SET statut='verif_integrite' WHERE id=?", (job_id,))
        c.commit()
        verif = verifier_integrite(dest_c, info["nb_pistes"] or None)
        _log(f"job {job_id} : vérification : {verif['detail']}")

        if verif["doute"]:
            # En cas de doute : validation humaine (D4/D11), ISO conservé
            c.execute("UPDATE iso_jobs SET statut='validation_humaine', detail=?, pistes_ecrites=? WHERE id=?",
                      (verif["detail"], verif["pistes"], job_id))
            c.execute("INSERT INTO issues (type, statut, description, cree_le) VALUES"
                      " ('doute_iso', 'ouvert', ?, ?)",
                      (f"ISO {os.path.basename(chemin_iso_host)}: {verif['detail']}"
                       f" — extraits dans _a_classer/{stem}/, décision humaine requise",
                       _now()))
            c.commit()
            _log(f"job {job_id} : DOUTE — validation humaine requise")
            return

        if not verif["ok"]:
            c.execute("UPDATE iso_jobs SET statut='echec', terminee_le=?, detail=?, pistes_ecrites=? WHERE id=?",
                      (_now(), verif["detail"], verif["pistes"], job_id))
            c.execute("UPDATE iso_files SET statut='detecte' WHERE id="
                      "(SELECT iso_id FROM iso_jobs WHERE id=?)", (job_id,))
            c.commit()
            return

        # Indexation des extraits (statut quarantaine) — iso_job_id remplit
        # tracks.iso_job_id (vague 1, P1.7c)
        res = indexation.indexer_arbre(c, dest_host, iso_job_id=job_id)
        _log(f"job {job_id} : indexation : {res['albums']} album(s), {res['pistes']} piste(s)")

        # Décision de suppression (D4)
        keep = _setting(c, "keep_iso") == "1"
        iso_id = c.execute("SELECT iso_id FROM iso_jobs WHERE id=?", (job_id,)).fetchone()["iso_id"]
        if keep:
            c.execute("UPDATE iso_files SET statut='conservee' WHERE id=?", (iso_id,))
            detail = verif["detail"] + " — ISO conservé (paramètre « conserver les ISO » actif)"
        else:
            os.remove(chemin_c)
            c.execute("UPDATE iso_files SET statut='extraite' WHERE id=?", (iso_id,))
            c.execute("UPDATE iso_jobs SET iso_supprime=1 WHERE id=?", (job_id,))
            detail = verif["detail"] + " — ISO supprimé après vérification réussie"
        c.execute("UPDATE iso_jobs SET statut='terminee', terminee_le=?, detail=?, pistes_ecrites=? WHERE id=?",
                  (_now(), detail, verif["pistes"], job_id))
        c.commit()
        _log(f"job {job_id} : TERMINE — {detail}")
    finally:
        c.close()


def _setting(c, cle: str) -> str | None:
    row = c.execute("SELECT valeur FROM settings WHERE cle=?", (cle,)).fetchone()
    return row["valeur"] if row else None


def valider_doute(job_id: int, action: str) -> dict:
    """Validation humaine d'un job en statut validation_humaine.

    action : 'supprimer_iso' (extraits validés manuellement, ISO supprimé)
             | 'conserver_iso' (ISO gardé, extraits restent en quarantaine)
    """
    c = db.connect()
    try:
        job = c.execute("SELECT * FROM iso_jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            return {"erreur": "job introuvable"}
        if job["statut"] != "validation_humaine":
            return {"erreur": f"job non en validation humaine (statut : {job['statut']})"}
        if action not in ("supprimer_iso", "conserver_iso"):
            return {"erreur": "action inconnue"}
        iso = c.execute("SELECT * FROM iso_files WHERE id=?", (job["iso_id"],)).fetchone()
        infos = []
        if action == "supprimer_iso":
            chemin_c = db.container_path(iso["chemin"])
            if os.path.isfile(chemin_c):
                os.remove(chemin_c)
                c.execute("UPDATE iso_files SET statut='extraite' WHERE id=?", (iso["id"],))
                c.execute("UPDATE iso_jobs SET iso_supprime=1 WHERE id=?", (job_id,))
                infos.append("ISO supprimé (validation humaine)")
            else:
                infos.append("ISO déjà absent du disque")
        else:
            c.execute("UPDATE iso_files SET statut='conservee' WHERE id=?", (iso["id"],))
            infos.append("ISO conservé")
        # Fermer le litige associé
        c.execute("UPDATE issues SET statut='resolu', resolu_le=?, action=? WHERE type='doute_iso'"
                  " AND statut='ouvert' AND description LIKE ? ESCAPE '\\'",
                  (_now(), "ignorer", db.like_esc(f"ISO {os.path.basename(iso['chemin'])}")))
        c.execute("UPDATE iso_jobs SET statut='terminee', terminee_le=?, detail=coalesce(detail,'')||' — "
                  "validation humaine : '||? WHERE id=?", (_now(), infos[0], job_id))
        c.commit()
        _log(f"job {job_id} : validation humaine — {infos[0]}")
        return {"ok": True, "infos": infos}
    except Exception as e:
        c.rollback()
        return {"erreur": str(e)[:200]}
    finally:
        c.close()


def rescan_besoin(c) -> bool:
    """Une modification (job ISO terminé OU enrichissement validé, setting
    rescan_demande) depuis le dernier accusé de rescan ?"""
    row = c.execute("SELECT terminee_le FROM iso_jobs WHERE statut='terminee' ORDER BY id DESC LIMIT 1").fetchone()
    candidates = [x for x in ((row["terminee_le"] if row else None), _setting(c, "rescan_demande")) if x]
    if not candidates:
        return False
    ack = _setting(c, "rescan_ack")
    return ack is None or max(candidates) > (ack or "")
