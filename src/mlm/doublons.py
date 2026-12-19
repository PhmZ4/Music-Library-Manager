"""Phase 6 — Doublons, orphelins, corbeille (F7, D6, D11).

Règles :
- Aucune suppression sans validation humaine (D11) : la « suppression » par
  l'application = déplacement vers Music/_corbeille/ (jamais de purge disque,
  sauf bouton « Purger la corbeille », actif uniquement quand aucun litige
  n'est ouvert, avec confirmation explicite).
- Aucune action en masse (D6) : chaque litige se tranche un à un.
- Toute résolution est journalisée (tag_writes + issues.action/resolu_le).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db, logs

CORBEILLE = "_corbeille"
CHUNK = 4 * 1024 * 1024
TIMEOUT_FFMPEG = 1800  # s (décodage DSD lent)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _log(msg: str):
    # Vague 3 P4 : régime de logs unique (doublons.log brut supprimé).
    logs.get("doublons").info(msg)


def _journal(c, entite_type: str, entite_id: int, chemin: str, changements: list,
             source: str = "manuel"):
    """Journal D7 — même forme que app._journal."""
    for champ, ancienne, nouvelle in changements:
        c.execute(
            "INSERT INTO tag_writes (quand, entite_type, entite_id, champ, ancienne_valeur,"
            " nouvelle_valeur, source, chemin_fichier) VALUES (?,?,?,?,?,?,?,?)",
            (_now(), entite_type, entite_id, champ, ancienne, nouvelle, source, chemin))


# ----------------------------------------------------------------------
# Jobs génériques (hash, mesure LRA)
# ----------------------------------------------------------------------

def _job_ins(c, type: str, total: int) -> int:
    cur = c.execute(
        "INSERT INTO jobs (type, statut, total, fait, cree_le) VALUES (?,?,?,?,?)",
        (type, "en_cours", total, 0, _now()))
    c.commit()
    return cur.lastrowid


def _job_progress(job_id: int, fait: int, detail: str = None):
    c = db.connect()
    c.execute("UPDATE jobs SET fait=?, detail=? WHERE id=?", (fait, detail, job_id))
    c.commit()
    c.close()


def _job_fin(job_id: int, statut: str = "terminee", detail: str = None):
    c = db.connect()
    c.execute("UPDATE jobs SET statut=?, fait=total, detail=?, fini_le=? WHERE id=?",
              (statut, detail, _now(), job_id))
    c.commit()
    c.close()
    # Vague 3 P4 : fin / erreur de job dans le log applicatif.
    (logs.get("job").error if statut == "echec" else logs.get("job").info)(
        "job %d (%s) : %s", job_id, statut, detail or "")


def jobs_actifs(type: str) -> list:
    c = db.connect()
    rows = c.execute(
        "SELECT id, type, statut, total, fait, detail FROM jobs"
        " WHERE type=? AND statut='en_cours'", (type,)).fetchall()
    c.close()
    return [dict(r) for r in rows]


def dernieres_jobs(limit: int = 10) -> list:
    c = db.connect()
    rows = c.execute(
        "SELECT id, type, statut, total, fait, detail, cree_le, fini_le"
        " FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    c.close()
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------
# Job de hash (SHA-256 tronqué 64 hex — D6)
# ----------------------------------------------------------------------

def _sha256_fichier(chemin: str) -> str:
    h = hashlib.sha256()
    with open(chemin, "rb") as f:
        while True:
            bloc = f.read(CHUNK)
            if not bloc:
                break
            h.update(bloc)
    return h.hexdigest()[:64]


def lancer_hash() -> dict:
    if jobs_actifs("hash"):
        return {"ok": False, "erreur": "un job de hash est déjà en cours"}
    c = db.connect()
    total = c.execute(
        "SELECT count(*) FROM tracks WHERE hash IS NULL AND statut != 'manquant'"
    ).fetchone()[0]
    c.close()
    if total == 0:
        return {"ok": False, "erreur": "toutes les pistes sont déjà hashées"}
    c = db.connect()
    job_id = _job_ins(c, "hash", total)
    c.close()
    logs.get("job").info("job hash %d démarré : %d piste(s) à hasher", job_id, total)
    threading.Thread(target=_job_hash, args=(job_id,), daemon=True).start()
    return {"ok": True, "job": job_id, "total": total}


def _job_hash(job_id: int):
    """Wrapper (vague 1, P1.2) : toute exception inattendue fait passer le job
    en 'echec' — sans ça il reste 'en_cours' pour toujours et bloque tout
    re-lancement."""
    try:
        _job_hash_exec(job_id)
    except Exception as e:
        _log(f"job hash {job_id} : ERREUR INATTENDUE {e}")
        try:
            _job_fin(job_id, "echec", f"erreur inattendue : {str(e)[:200]}")
        except Exception:
            pass


def _job_hash_exec(job_id: int):
    # Vague 2 P3.4 : une seule connexion (avant : 1 connexion par piste).
    # Vague 5 : commit par piste — le verrou d'écriture est détenu quelques
    # millisecondes seulement (l'ancien lot de 250 pistes le tenait des minutes
    # pendant le hash des fichiers). La progression est faite sur la MÊME
    # connexion (avant : _job_progress ouvrait une 2e connexion dont les DDL
    # attendaient le verrou détenu par le job lui-même -> « database is locked
    # » et mort du job).
    fait = 0
    c = db.connect()
    try:
        rows = c.execute(
            "SELECT id, chemin FROM tracks WHERE hash IS NULL AND statut != 'manquant'"
        ).fetchall()
        total = len(rows)
        for r in rows:
            fait += 1
            chemin_c = db.container_path(r["chemin"])
            try:
                digest = _sha256_fichier(chemin_c)
                c.execute("UPDATE tracks SET hash=? WHERE id=?", (digest, r["id"]))
            except OSError as e:
                _log(f"hash piste {r['id']} : {e}")
            c.commit()  # verrou libéré en millisecondes
            if fait % 25 == 0 or fait == total:
                c.execute("UPDATE jobs SET fait=?, detail=? WHERE id=?",
                          (fait, r["chemin"], job_id))
                c.commit()
    finally:
        c.close()
    invalider_rapport()
    _job_fin(job_id, "terminee", f"{fait} piste(s) hashée(s)")
    _log(f"job hash {job_id} terminé : {fait} pistes")


# ----------------------------------------------------------------------
# Mesure LRA / LUFS (ffmpeg ebur128, DSD→PCM inclus)
# ----------------------------------------------------------------------

def mesurer(chemin_conteneur: str):
    """Renvoie (lra, lufs) ou lève une exception si la mesure échoue."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", chemin_conteneur,
           "-af", "ebur128=framelog=verbose", "-f", "null", "-"]
    p = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT_FFMPEG)
    # errors="replace" : certains tags ne sont pas en UTF-8 (latin-1) et la
    # sortie ffmpeg levait UnicodeDecodeError avant le parsing (correction
    # 6-ter : piste Brigitte « A bouche que veux-tu », échec unique du job
    # DR du 18/12).
    out = p.stderr.decode("utf-8", errors="replace")
    i_m = re.search(r"I:\s+(-?[\d.]+)\s+LUFS", out)
    lra_m = re.search(r"LRA:\s+([\d.]+)\s+LU", out)
    if not i_m:
        raise RuntimeError("pas de loudness intégrée dans la sortie ffmpeg")
    return (float(lra_m.group(1)) if lra_m else None, float(i_m.group(1)))


def lancer_mesure(track_ids: list) -> dict:
    if jobs_actifs("mesure"):
        return {"ok": False, "erreur": "un job de mesure est déjà en cours"}
    if not track_ids:
        return {"ok": False, "erreur": "aucune piste à mesurer"}
    c = db.connect()
    rows = c.execute(
        "SELECT id FROM tracks WHERE id IN (%s)"
        % ",".join("?" * len(track_ids)), track_ids).fetchall()
    c.close()
    if not rows:
        return {"ok": False, "erreur": "pistes introuvables"}
    c = db.connect()
    job_id = _job_ins(c, "mesure", len(rows))
    c.close()
    logs.get("job").info("job mesure %d démarré : %d piste(s) (LRA/LUFS)",
                         job_id, len(rows))
    threading.Thread(target=_job_mesure, args=(job_id, [r["id"] for r in rows]),
                     daemon=True).start()
    return {"ok": True, "job": job_id, "total": len(rows)}


def _job_mesure(job_id: int, track_ids: list):
    """Wrapper (vague 1, P1.2) : idem _job_hash — jamais de job 'en_cours'
    bloqué pour toujours."""
    try:
        _job_mesure_exec(job_id, track_ids)
    except Exception as e:
        _log(f"job mesure {job_id} : ERREUR INATTENDUE {e}")
        try:
            _job_fin(job_id, "echec", f"erreur inattendue : {str(e)[:200]}")
        except Exception:
            pass


def _job_mesure_exec(job_id: int, track_ids: list):
    c = db.connect()
    rows = c.execute(
        "SELECT id, chemin FROM tracks WHERE id IN (%s)"
        % ",".join("?" * len(track_ids)), track_ids).fetchall()
    c.close()
    fait = 0
    for r in rows:
        fait += 1
        chemin_c = db.container_path(r["chemin"])
        try:
            lra, lufs = mesurer(chemin_c)
            c = db.connect()
            c.execute("UPDATE tracks SET lra=?, lufs=? WHERE id=?", (lra, lufs, r["id"]))
            c.commit()
            c.close()
            _job_progress(job_id, fait, f"{r['chemin']} : LRA {lra} dB / {lufs} LUFS")
        except Exception as e:
            _log(f"mesure piste {r['id']} ({r['chemin']}) : {e}")
            _job_progress(job_id, fait, f"échec : {r['chemin']} — {str(e)[:120]}")
    invalider_rapport()  # les fiches de litiges affichent les LRA
    _job_fin(job_id, "terminee", f"{fait} piste(s) mesurée(s)")
    _log(f"job mesure {job_id} terminé : {fait} pistes")


# ----------------------------------------------------------------------
# Job DR global (LRA/LUFS de toutes les pistes)
# ----------------------------------------------------------------------

def lancer_dr() -> dict:
    """Mesure le DR (LRA/LUFS) de toutes les pistes non mesurées (lra NULL).

    Même mécanique que le job de hash (vague 5) : une seule connexion,
    commit par piste — le verrou d'écriture est détenu quelques millisecondes,
    les pages Catalogue/Litiges restent utilisables pendant la mesure.
    Reprenable : seules les pistes sans lra sont traitées, un redémarrage
    (job passé en 'echec' au boot) ne fait que relancer ce qui reste.
    """
    if jobs_actifs("dr"):
        return {"ok": False, "erreur": "un job de DR est déjà en cours"}
    c = db.connect()
    total = c.execute(
        "SELECT count(*) FROM tracks WHERE lra IS NULL AND statut != 'manquant'"
    ).fetchone()[0]
    c.close()
    if total == 0:
        return {"ok": False, "erreur": "toutes les pistes sont déjà mesurées"}
    c = db.connect()
    job_id = _job_ins(c, "dr", total)
    c.close()
    logs.get("job").info("job dr %d démarré : %d piste(s) à mesurer", job_id, total)
    threading.Thread(target=_job_dr, args=(job_id,), daemon=True).start()
    return {"ok": True, "job": job_id, "total": total}


def _job_dr(job_id: int):
    """Wrapper (vague 1, P1.2) : idem _job_hash — jamais de job 'en_cours'
    bloqué pour toujours."""
    try:
        _job_dr_exec(job_id)
    except Exception as e:
        _log(f"job dr {job_id} : ERREUR INATTENDUE {e}")
        try:
            _job_fin(job_id, "echec", f"erreur inattendue : {str(e)[:200]}")
        except Exception:
            pass


def _job_dr_exec(job_id: int):
    """Même pattern que _job_hash_exec (vague 5) : une seule connexion +
    commit par piste. Une mesure qui échoue (fichier illisible, ffmpeg) passe
    à la suite sans bloquer le job."""
    fait = 0
    n_err = 0
    c = db.connect()
    try:
        rows = c.execute(
            "SELECT id, chemin FROM tracks WHERE lra IS NULL AND statut != 'manquant'"
        ).fetchall()
        total = len(rows)
        for r in rows:
            fait += 1
            chemin_c = db.container_path(r["chemin"])
            try:
                lra, lufs = mesurer(chemin_c)
                c.execute("UPDATE tracks SET lra=?, lufs=? WHERE id=?",
                          (lra, lufs, r["id"]))
            except Exception as e:
                n_err += 1
                _log(f"dr piste {r['id']} ({r['chemin']}) : {e}")
            c.commit()  # verrou libéré en millisecondes
            if fait % 25 == 0 or fait == total:
                c.execute("UPDATE jobs SET fait=?, detail=? WHERE id=?",
                          (fait, r["chemin"], job_id))
                c.commit()
    finally:
        c.close()
    invalider_rapport()  # les fiches de litiges affichent les LRA
    detail = f"{fait} piste(s) traitée(s)" + (f", {n_err} échec(s)" if n_err else "")
    _job_fin(job_id, "terminee", detail)
    _log(f"job dr {job_id} terminé : {detail}")


# ----------------------------------------------------------------------
# Analyse : doublons + orphelins → issues (F7 → F10)
# ----------------------------------------------------------------------

def _normalise(titre: str) -> str:
    t = re.sub(r"^\s*\d+[\s.\-/]*", "", titre or "")
    t = re.sub(r"[^\w\s]", "", t, flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip().lower()


def _format_libre(fmt, sr, bd, dsd):
    if (fmt or "").upper() == "DSF":  # vague 1 P0.2 (idem formatage)
        m = (dsd or 0) // 2822400
        return f"DSD{m * 64 if m else 64}"
    return f"PCM {bd} bits / {sr} Hz" if bd else (fmt or "?")


def _completude(t, a_titre: str) -> int:
    """Champs renseignés parmi 7 (piste + album)."""
    return sum(bool(v) for v in (t["titre"], t["num_piste"], a_titre, t["annee"],
                                 t["genre"], t["compositeur"], t["duree_ms"]))


def _fiche(t, a_titre: str) -> dict:
    return {
        "id": t["id"],
        "titre": t["titre"],
        "chemin": t["chemin"],
        "format": _format_libre(t["format"], t["sample_rate"], t["bit_depth"], t["dsd_rate"]),
        "lra": t["lra"],
        "lufs": t["lufs"],
        "duree_ms": t["duree_ms"],
        "completude": _completude(t, a_titre),
        "hash": (t["hash"] or "")[:16],
    }


def _existante(c, type: str, album_id, track_id) -> bool:
    row = c.execute(
        "SELECT id FROM issues WHERE type=? AND album_id IS ? AND track_id IS ?"
        " AND statut != 'resolu'", (type, album_id, track_id)).fetchone()
    return row is not None


def _ins_issue(c, type: str, description: str, album_id, track_id,
               autres=None, proposition=None):
    c.execute(
        "INSERT INTO issues (type, statut, description, album_id, track_id,"
        " autres_tracks, proposition, cree_le) VALUES ('%s','ouvert',?,?,?,?,?,?)" % type,
        (description, album_id, track_id,
         json.dumps(autres, ensure_ascii=False) if autres else None,
         proposition, _now()))


# ----------------------------------------------------------------------
# Rapport mémoïsé (vague 2 P3.1)
# ----------------------------------------------------------------------
TTL_RAPPORT_S = 300
_rapport_cache = {"ts": 0.0, "valeur": None}


def invalider_rapport():
    """Invalide le rapport en cache — à appeler après toute mutation
    (résolution, purge, job de hash, indexation)."""
    _rapport_cache["ts"] = 0.0
    _rapport_cache["valeur"] = None


def analyser(c) -> dict:
    """Calcule le rapport et crée les issues manquantes (idempotent).

    Vague 2 P3.1 : mémoïsé pendant TTL_RAPPORT_S secondes — l'appel se
    faisait à chaque visite de /litiges (plusieurs milliers de requêtes,
    écritures et fsync sur le volume USB).
    """
    now = time.time()
    if (_rapport_cache["valeur"] is not None
            and now - _rapport_cache["ts"] < TTL_RAPPORT_S):
        return _rapport_cache["valeur"]
    rapport = {"hash_identiques": 0, "formats_mixtes": 0,
               "images_orphelines": 0, "albums_sans_image": 0, "fichiers_manquants": 0}

    # 1. Paires de hash identiques → groupes (A = plus petit id, B = le(s) autre(s))
    paires = c.execute("""
        SELECT t1.id AS a, t2.id AS b
        FROM tracks t1 JOIN tracks t2 ON t1.hash = t2.hash AND t1.id < t2.id
        WHERE t1.hash IS NOT NULL AND t1.statut != 'manquant'
          AND t2.statut != 'manquant'
        ORDER BY t1.id, t2.id""").fetchall()
    parent = {}

    def _find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in paires:
        ra, rb = _find(r["a"]), _find(r["b"])
        if ra != rb:
            parent[ra] = rb
    groupes = {}
    for r in paires:
        root = _find(r["a"])
        g = groupes.setdefault(root, {"a": None, "autres": []})
        for m in (r["a"], r["b"]):
            if g["a"] is None:
                g["a"] = m
            elif m != g["a"] and m not in g["autres"]:
                g["autres"].append(m)
    for g in groupes.values():
        tous = [g["a"]] + g["autres"]
        g["a"] = min(tous)
        g["autres"] = sorted(x for x in tous if x != g["a"])
    for g in groupes.values():
        t_a = c.execute("SELECT * FROM tracks WHERE id=?", (g["a"],)).fetchone()
        t_b = c.execute("SELECT * FROM tracks WHERE id=?", (g["autres"][0],)).fetchone()
        a_titre = c.execute("SELECT titre FROM albums WHERE id=?",
                            (t_a["album_id"],)).fetchone()[0]
        prop = json.dumps({"a": _fiche(t_a, a_titre), "b": _fiche(t_b, a_titre),
                           "n_autres": len(g["autres"]), "hash_identique": True},
                          ensure_ascii=False)
        row = c.execute(
            "SELECT id, proposition FROM issues WHERE type='doublon' AND album_id IS ?"
            " AND track_id IS ? AND statut != 'resolu'",
            (t_a["album_id"], t_a["id"])).fetchone()
        if row is None:
            _ins_issue(c, "doublon",
                       "Doublon exact (hash identique) — comparer et garder la meilleure version",
                       t_a["album_id"], t_a["id"], g["autres"], prop)
        elif row["proposition"] != prop:
            c.execute("UPDATE issues SET proposition=? WHERE id=?", (prop, row["id"]))
        rapport["hash_identiques"] += 1

    # 2. Titres identiques dans un même album, pas de hash commun → formats mixtes
    tracks = c.execute("""
        SELECT t.*, a.titre AS a_titre
        FROM tracks t JOIN albums a ON a.id = t.album_id
        WHERE t.statut != 'manquant'""").fetchall()
    par_cle = {}
    for t in tracks:
        par_cle.setdefault((t["album_id"], _normalise(t["titre"])), []).append(t)
    for grp in par_cle.values():
        if len(grp) < 2:
            continue
        # Vague 9 : même titre mais NOMS DE FICHIERS distincts = variantes
        # volontaires (takes, remasters, lives…) — on garde tout, pas de
        # litige. Litige seulement quand les fichiers partagent le même nom
        # (cas d'origine du détecteur : formats mixtes — même piste en flac
        # et en dsf, ou double enregistrement d'un même fichier).
        par_nom = {}
        for g in grp:
            stem = os.path.splitext(os.path.basename(g["chemin"]))[0]
            par_nom.setdefault(stem, []).append(g)
        for sub in par_nom.values():
            if len(sub) < 2:
                continue
            if len({g["chemin"] for g in sub}) < 2:
                continue
            hashes = {g["hash"] for g in sub if g["hash"]}
            if len(hashes) == 1:
                continue  # hash identique : couvert par le doublon exact (point 1)
            grp_sorted = sorted(sub, key=lambda g: g["id"])
            a, b = grp_sorted[0], grp_sorted[1]
            prop = json.dumps({"a": _fiche(a, a["a_titre"]), "b": _fiche(b, b["a_titre"]),
                               "n_autres": len(grp_sorted) - 1,
                               "meme_titre": True,
                               "hash_identique": len(hashes) == 0}, ensure_ascii=False)
            row = c.execute(
                "SELECT id, proposition FROM issues WHERE type='doublon' AND album_id IS ?"
                " AND track_id IS ? AND statut != 'resolu'",
                (a["album_id"], a["id"])).fetchone()
            if row is None:
                _ins_issue(c, "doublon",
                           "Même titre dans l'album, fichiers distincts — comparer et garder la meilleure version",
                           a["album_id"], a["id"], [g["id"] for g in grp_sorted[1:]], prop)
            elif row["proposition"] != prop:
                c.execute("UPDATE issues SET proposition=? WHERE id=?", (prop, row["id"]))
            rapport["formats_mixtes"] += 1

    # 3. Images orphelines
    orphelines = c.execute("SELECT * FROM images WHERE album_id IS NULL").fetchall()
    for img in orphelines:
        if not _existante(c, "orphelin", None, img["id"]):
            _ins_issue(c, "orphelin", f"Image sans album : {img['chemin']}", None, img["id"])
        rapport["images_orphelines"] += 1

    # 4. Albums sans image (ni image associée, ni chemin_pochette)
    sans_image = c.execute("""
        SELECT a.id, a.titre, ar.nom AS artiste
        FROM albums a JOIN artists ar ON ar.id = a.artist_id
        WHERE a.chemin_pochette IS NULL
          AND NOT EXISTS (SELECT 1 FROM images i WHERE i.album_id = a.id)""").fetchall()
    for alb in sans_image:
        if not _existante(c, "orphelin", alb["id"], None):
            _ins_issue(c, "orphelin",
                       f"Album sans image : {alb['artiste']} — {alb['titre']}", alb["id"], None)
        rapport["albums_sans_image"] += 1

    # 5. Fichiers manquants (hors corbeille : y aller est une résolution, pas un litige)
    prefix = db.music_host_prefix()
    manquants = c.execute("SELECT * FROM tracks WHERE statut='manquant'").fetchall()
    for t in manquants:
        if t["chemin"].startswith(f"{prefix}/{CORBEILLE}/"):
            continue
        if not _existante(c, "anomalie", t["album_id"], t["id"]):
            _ins_issue(c, "anomalie", f"Fichier manquant : {t['chemin']}",
                       t["album_id"], t["id"])
        rapport["fichiers_manquants"] += 1

    c.commit()
    _rapport_cache["ts"] = time.time()
    _rapport_cache["valeur"] = rapport
    return rapport


# ----------------------------------------------------------------------
# Corbeille (D11)
# ----------------------------------------------------------------------

# Vague 2 P3.5 : rglob + stat sur un volume USB, mis en cache 1 minute —
# corbeille_stats() était appelée à chaque visite de /litiges et par
# /api/doublons/etats (2-10 s par visite avec beaucoup de fichiers).
# Le cache porte désormais la liste complète (chemin + taille), réutilisée
# par la vue /corbeille.
TTL_CORBEILLE_S = 60
_corbeille_cache = {"ts": 0.0, "valeur": None}


def invalider_corbeille():
    _corbeille_cache["ts"] = 0.0
    _corbeille_cache["valeur"] = None


def corbeille_donnees() -> dict:
    """Liste des fichiers de la corbeille (chemin relatif + taille),
    stat agrégées — mise en cache 1 minute (P3.5)."""
    now = time.time()
    if (_corbeille_cache["valeur"] is not None
            and now - _corbeille_cache["ts"] < TTL_CORBEILLE_S):
        return _corbeille_cache["valeur"]
    prefix = db.music_host_prefix()
    racine = Path(db.container_path(f"{prefix}/{CORBEILLE}"))
    fichiers = []
    if racine.is_dir():
        for p in racine.rglob("*"):
            if p.is_file():
                try:
                    st = p.stat()
                except OSError:
                    continue
                fichiers.append({
                    "rel": str(p.relative_to(racine)).replace(os.sep, "/"),
                    "taille": st.st_size,
                })
    fichiers.sort(key=lambda f: f["rel"])
    donnees = {
        "fichiers": fichiers,
        "n_fichiers": len(fichiers),
        "taille": sum(f["taille"] for f in fichiers),
    }
    _corbeille_cache["ts"] = now
    _corbeille_cache["valeur"] = donnees
    return donnees


def corbeille_stats() -> dict:
    d = corbeille_donnees()
    return {"n_fichiers": d["n_fichiers"], "taille": d["taille"]}


def _vers_corbeille(chemin_host: str) -> str:
    """Déplace un fichier vers Music/_corbeille/ en préservant la structure."""
    prefix = db.music_host_prefix()
    rel = os.path.relpath(chemin_host, prefix)
    src = Path(db.container_path(chemin_host))
    dest = Path(db.container_path(f"{prefix}/{CORBEILLE}")) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest = dest.with_name(f"{dest.stem}.{int(datetime.now().timestamp())}{dest.suffix}")
    shutil.move(str(src), str(dest))
    # Vague 3 P4 : tout déplacement disque est logué.
    logs.get("corbeille").info("corbeille : %s -> %s", chemin_host, f"{prefix}/{CORBEILLE}/{rel}")
    return f"{prefix}/{CORBEILLE}/{rel}"


def _recalc_album(c, album_id):
    n = c.execute("SELECT count(*) FROM tracks WHERE album_id=?", (album_id,)).fetchone()[0]
    c.execute("UPDATE albums SET n_pistes=? WHERE id=?", (n, album_id))
    if n == 0:
        c.execute("UPDATE albums SET statut='manquant' WHERE id=?", (album_id,))
    else:
        alb = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
        if alb and alb["statut"] == "manquant":
            c.execute("UPDATE albums SET statut='ok' WHERE id=?", (album_id,))


def _retirer_piste(c, t, note: str):
    """Retire une piste du catalogue (journal D7 + recalc album)."""
    _journal(c, "piste", t["id"], t["chemin"], [("fichier", t["chemin"], note)])
    c.execute("DELETE FROM tracks WHERE id=?", (t["id"],))
    _recalc_album(c, t["album_id"])


def _retirer_image(c, img, note: str):
    _journal(c, "album", img["album_id"] or 0, img["chemin"],
             [("pochette", img["chemin"], note)])
    c.execute("DELETE FROM images WHERE id=?", (img["id"],))


def resoudre(issue_id: int, action: str, cible: str = "a") -> dict:
    """Résout un litige (point d'entrée public).

    Vague 2 P3.1/P3.5 : invalide les caches (rapport + corbeille) après
    mutation.
    """
    r = _resoudre_impl(issue_id, action, cible)
    invalider_rapport()
    invalider_corbeille()
    return r


def _resoudre_impl(issue_id: int, action: str, cible: str = "a") -> dict:
    """Résout un litige. cible : 'a' ou 'b' (doublons) — qui est conservé.

    Actions : conserver_a / conserver_b (le perdant → corbeille),
    exclure_catalogue (perdant retiré du catalogue, fichier intact),
    corbeille / supprimer (fichier → corbeille ; l'application ne purge jamais),
    ignorer (pas d'action sur le disque).
    """
    ACTIONS = {"conserver_a", "conserver_b", "exclure_catalogue",
               "corbeille", "supprimer", "ignorer"}
    if action not in ACTIONS:
        return {"ok": False, "code": 400, "erreur": f"action inconnue : {action}"}
    c = db.connect()
    issue = c.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
    if not issue:
        c.close()
        return {"ok": False, "code": 404, "erreur": "litige introuvable"}
    if issue["statut"] != "ouvert":
        c.close()
        return {"ok": False, "code": 409, "erreur": f"litige déjà {issue['statut']}"}
    actions_disques = []

    try:
        if issue["type"] == "doublon":
            t_a = c.execute("SELECT * FROM tracks WHERE id=?",
                            (issue["track_id"],)).fetchone()
            autres = json.loads(issue["autres_tracks"] or "[]")
            t_b = c.execute("SELECT * FROM tracks WHERE id=?", (autres[0],)).fetchone() if autres else None
            garder = None
            if action in ("conserver_a", "conserver_b"):
                # le nom de l'action prime : conserver_b conserve B, quoi qu'il arrive
                garder = "a" if action == "conserver_a" else "b"
            elif action == "exclure_catalogue":
                # cible = le versant à exclure
                garder = "b" if cible == "a" else "a"
            if garder is not None:
                perdant = "b" if garder == "a" else "a"
                t_p = t_b if perdant == "b" else t_a
                if not t_p:
                    return {"ok": False, "code": 409, "erreur": "piste perdante introuvable"}
                if action == "exclure_catalogue":
                    _retirer_piste(c, t_p, "exclu du catalogue (doublon)")
                    actions_disques.append(f"piste {t_p['id']} exclue du catalogue")
                else:
                    new_chemin = _vers_corbeille(t_p["chemin"])
                    _journal(c, "piste", t_p["id"], t_p["chemin"],
                             [("fichier", t_p["chemin"], f"corbeille : {new_chemin}")])
                    c.execute("DELETE FROM tracks WHERE id=?", (t_p["id"],))
                    _recalc_album(c, t_p["album_id"])
                    actions_disques.append(f"fichier vers corbeille : {new_chemin}")
            elif action in ("corbeille", "supprimer"):
                # sur la piste A (le litige principal)
                if not t_a:
                    return {"ok": False, "code": 409, "erreur": "piste introuvable"}
                new_chemin = _vers_corbeille(t_a["chemin"])
                _retirer_piste(c, t_a, f"corbeille : {new_chemin}")
                actions_disques.append(f"fichier vers corbeille : {new_chemin}")
            # ignorer : rien
        elif issue["type"] == "orphelin":
            if issue["track_id"] is not None:
                img = c.execute("SELECT * FROM images WHERE id=?",
                                (issue["track_id"],)).fetchone()
                if img:
                    if action in ("corbeille", "supprimer"):
                        new_chemin = _vers_corbeille(img["chemin"])
                        _retirer_image(c, img, f"corbeille : {new_chemin}")
                        actions_disques.append(f"image vers corbeille : {new_chemin}")
                    elif action == "exclure_catalogue":
                        _retirer_image(c, img, "exclue du catalogue (image orpheline)")
                        actions_disques.append("image exclue du catalogue")
            # albums sans image / ignorer : rien sur le disque
        elif issue["type"] == "anomalie":
            if "AppleDouble" in issue["description"] and action in ("corbeille", "supprimer"):
                # lot de fichiers macOS ._* dans un dossier — tous vers la corbeille
                dossier = None
                if issue["album_id"] is not None:
                    row = c.execute("SELECT dossier FROM albums WHERE id=?",
                                    (issue["album_id"],)).fetchone()
                    dossier = row["dossier"] if row else None
                else:
                    m = re.search(r"hors dossier album \((.+)\)$", issue["description"])
                    dossier = m.group(1) if m else None
                if dossier:
                    dossier_c = Path(db.container_path(dossier))
                    n_deplaces = 0
                    for f in sorted(dossier_c.glob("._*")):
                        if f.is_file():
                            _vers_corbeille(f"{dossier}/{f.name}")
                            n_deplaces += 1
                    actions_disques.append(f"{n_deplaces} fichier(s) ._* vers la corbeille")
                else:
                    actions_disques.append("dossier introuvable — aucun fichier déplacé")
            elif issue["track_id"] is not None:
                t = c.execute("SELECT * FROM tracks WHERE id=?",
                              (issue["track_id"],)).fetchone()
                if t and action in ("exclure_catalogue", "corbeille", "supprimer"):
                    if t["chemin"] and os.path.exists(db.container_path(t["chemin"])) \
                            and action in ("corbeille", "supprimer"):
                        new_chemin = _vers_corbeille(t["chemin"])
                        _retirer_piste(c, t, f"corbeille : {new_chemin}")
                        actions_disques.append(f"fichier vers corbeille : {new_chemin}")
                    else:
                        _retirer_piste(c, t, "exclu du catalogue (fichier manquant)")
                        actions_disques.append("piste exclue du catalogue")
        elif issue["type"] in ("quarantaine", "doute_iso"):
            if action != "ignorer":
                return {"ok": False, "code": 400,
                        "erreur": "ce type de litige se résout dans sa vue dédiée ou par « ignorer »"}
        else:
            return {"ok": False, "code": 400, "erreur": f"type inconnu : {issue['type']}"}

        c.execute("UPDATE issues SET statut='resolu', action=?, resolu_le=? WHERE id=?",
                  (action, _now(), issue_id))
        c.commit()
    except Exception as e:
        c.rollback()
        c.close()
        _log(f"résolution issue {issue_id} : ERREUR {e}")
        return {"ok": False, "code": 500, "erreur": str(e)[:300]}
    c.close()
    _log(f"issue {issue_id} résolue ({action}) : {'; '.join(actions_disques) or 'aucune action disque'}")
    return {"ok": True, "action": action, "actions_disques": actions_disques}


def purger_corbeille(confirme: bool, force: bool = False) -> dict:
    """Purge réelle du disque.

    D11 : refusé (409) tant qu'un litige est ouvert — SAUF purge forcée
    (vague 7, à la demande de l'utilisateur) : les fichiers de la corbeille
    ne sont plus référencés par le catalogue, donc la purge n'affecte pas
    la résolution des litiges ouverts ; c'est un choix assumé de
    l'utilisateur (confirmation obligatoire dans tous les cas).
    Vague 2 P3.1/P3.5 : invalide les caches après purge.
    """
    r = _purger_corbeille_impl(confirme, force)
    invalider_rapport()
    invalider_corbeille()
    return r


def _purger_corbeille_impl(confirme: bool, force: bool = False) -> dict:
    c = db.connect()
    ouverts = c.execute("SELECT count(*) FROM issues WHERE statut != 'resolu'").fetchone()[0]
    c.close()
    if ouverts and not force:
        return {"ok": False, "code": 409,
                "erreur": f"{ouverts} litige(s) ouvert(s) — résolvez-les d'abord (D11)"}
    if not confirme:
        return {"ok": False, "code": 400, "erreur": "confirmation obligatoire"}
    if ouverts and force:
        _log(f"purge FORCÉE avec {ouverts} litige(s) encore ouvert(s) "
             f"(choix utilisateur, vague 7)")
    prefix = db.music_host_prefix()
    racine = Path(db.container_path(f"{prefix}/{CORBEILLE}"))
    if not racine.is_dir():
        return {"ok": True, "n_fichiers": 0, "taille": 0, "message": "corbeille vide"}
    n, taille = 0, 0
    for p in sorted(racine.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        if p.is_file():
            try:
                taille += p.stat().st_size
                p.unlink()
                n += 1
            except OSError as e:
                _log(f"purge : {p} : {e}")
        elif p.is_dir():
            try:
                p.rmdir()
            except OSError:
                pass
    _log(f"corbeille purgée : {n} fichiers, {taille / 2**30:.2f} Go")
    return {"ok": True, "n_fichiers": n, "taille": taille,
            "message": f"{n} fichier(s) supprimé(s), {taille / 2**30:.2f} Go libérés"}
