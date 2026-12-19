"""Indexation de la bibliothèque — scan rapide (incrémental) et scan complet.

- **Scan rapide (B)** : ne lit les tags que des fichiers nouveaux ou
  modifiés (comparaison mtime + taille) — quelques dizaines de secondes au
  quotidien.
- **Scan complet (A)** : re-lit les tags de tous les fichiers — re-
  synchronisation totale (plusieurs minutes), à réserver aux grosses
  opérations effectuées en dehors de l'application.

Propriétés :
- Lecture seule sur les fichiers audio (aucune écriture).
- Idempotent, réentré (un seul scan à la fois, refus sinon).
- Préserve l'état calculé (hash, lra, lufs, iso_job_id) quand le fichier est
  inchangé ; le réinitialise quand mtime ou taille change.
- Une piste modifiée est mise à jour **sur place** (même id) : les litiges et
  le journal qui la référencent restent valides.
- En échec de lecture des tags, la ligne précédente est conservée (jamais de
  perte de données catalogue).
- `Music/_corbeille` n'est pas indexé (fichiers en attente de purge) ; une
  piste dont le fichier a disparu du disque est retirée du catalogue.
- Un album à 0 piste dont le dossier a disparu est purgé du catalogue
  (ligne fantôme) ; dossier encore présent : statut « manquant ».
- Job en arrière-plan avec progression (table jobs) ; les jobs orphelins sont
  repris au démarrage (vague 1, P1.2).
"""
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db, doublons, logs
from .indexation import read_tags

AUDIO_EXTS = {".flac", ".dsf", ".wav"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
EXCLUS = {"_corbeille"}  # sous-dossiers de premier niveau non indexés


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _n(v) -> str:
    return f"{v:,}".replace(",", " ")


def _statut_piste(in_quar: bool, tg: dict) -> str:
    if in_quar:
        return "quarantaine"
    return "ok" if (tg.get("titre") and tg.get("num_piste")) else "incomplet"


def demarrer_scan(mode: str) -> dict:
    """Lance un job de scan. mode : 'rapide' ou 'complet'. Refus si un scan
    est déjà actif (réponse {'erreur': ...})."""
    if mode not in ("rapide", "complet"):
        raise ValueError("mode inconnu (rapide | complet)")
    c = db.connect()
    try:
        if doublons.jobs_actifs("scan"):
            return {"erreur": "Un scan est déjà en cours — attendez sa fin."}
        job_id = doublons._job_ins(c, "scan", 0)
    finally:
        c.close()
    threading.Thread(target=_worker, args=(job_id, mode), daemon=True).start()
    return {"job_id": job_id}


def _worker(job_id: int, mode: str):
    try:
        stats = _executer(job_id, force=(mode == "complet"))
        doublons._job_fin(job_id, "terminee", _resume(stats))
    except Exception as e:
        logs.get("job").error("scan job %d : %s", job_id, e)
        doublons._job_fin(job_id, "echec", f"erreur : {e}")


def _resume(s: dict) -> str:
    err = f", {s['erreurs']} erreur(s) de lecture" if s['erreurs'] else ""
    phant = (f", {s['albums_phantomes']} album(s) fantôme(s) purgé(s)"
             if s.get('albums_phantomes') else "")
    return (f"{_n(s['pistes_base'])} pistes ({_n(s['gardo'])} gardées, "
            f"{_n(s['relues'])} relues, {_n(s['nouvelles'])} nouvelles, "
            f"{_n(s['supprimees'])} supprimées), {_n(s['albums'])} albums, "
            f"{len(s['iso'])} ISO{phant}{err} — {s['secondes']} s")


def _executer(job_id: int, force: bool) -> dict:
    log = logs.get("scan")
    t0 = time.time()
    racine = Path(db.music_root())
    if not racine.is_dir():
        raise RuntimeError(f"bibliothèque inaccessible : {racine}")
    racine_s = str(racine)
    prefixe = db.music_host_prefix()

    def to_host(p: Path) -> str:
        s = str(p)
        return prefixe + s[len(racine_s):] if s.startswith(racine_s) else s

    # ---------- 1) Scan disque (sans lecture de tags) ----------
    albums_dirs = {}   # dossier Path -> {"audio": [Path], "images": [Path]}
    disk_files_hosts = set()
    n_audio = 0
    n_apple = 0
    iso_trouves = {}   # chemin hôte -> taille
    for root, dirs, files in os.walk(racine):
        rp = Path(root)
        parts = rp.relative_to(racine).parts
        if parts and parts[0] in EXCLUS:
            continue
        if not parts:
            dirs[:] = [d for d in dirs if d not in EXCLUS]
        audio = [f for f in files
                 if f.lower().endswith(tuple(AUDIO_EXTS)) and not f.startswith("._")]
        for f in files:
            if f.startswith("._"):
                n_apple += 1
            elif f.lower().endswith(".iso"):
                p = rp / f
                iso_trouves[to_host(p)] = p.stat().st_size
        if audio:
            n_audio += len(audio)
            imgs = [f for f in files
                    if f.lower().endswith(tuple(IMAGE_EXTS)) and not f.startswith("._")]
            albums_dirs[rp] = {
                "audio": [rp / f for f in sorted(audio, key=str.lower)],
                "images": [rp / f for f in sorted(imgs, key=str.lower)],
            }
            for f in audio:
                disk_files_hosts.add(to_host(rp / f))
            dirs[:] = []  # ne pas redescendre dans les sous-dossiers d'un album

    c = db.connect()
    try:
        c.execute("UPDATE jobs SET total=? WHERE id=?", (n_audio, job_id))
        c.commit()
    except Exception:
        pass

    stats = {"gardo": 0, "relues": 0, "nouvelles": 0, "supprimees": 0, "erreurs": 0}
    doublons._job_progress(
        job_id, 0,
        f"scan disque : {n_audio} fichiers audio, {len(albums_dirs)} dossiers album")

    # ---------- 2) État précédent ----------
    old_tracks = {}
    for r in c.execute("SELECT * FROM tracks"):
        old_tracks[r["chemin"]] = r
    old_albums = {}
    for r in c.execute("SELECT * FROM albums"):
        old_albums[r["dossier"]] = r

    # ---------- 3) Album par album ----------
    done = 0
    for dir_c in sorted(albums_dirs):
        infos = albums_dirs[dir_c]
        host_dir = to_host(dir_c)
        parts = dir_c.relative_to(racine).parts
        in_quar = ("_a_classer" in parts) or (len(parts) > 1 and parts[0].startswith("_"))
        if not in_quar and len(parts) < 3:
            in_quar = True

        old_album = old_albums.get(host_dir)
        if old_album is not None:
            album_id = old_album["id"]
        else:
            album_id = c.execute(
                "INSERT INTO albums (artist_id, titre, annee, genre, statut, dossier)"
                " VALUES (?,?,?,?,?,?)",
                (None, dir_c.name, None, None,
                 "quarantaine" if in_quar else "incomplet", host_dir)).lastrowid
            old_album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()

        n_relus_album = 0
        first_tg = None
        for f in infos["audio"]:
            host = to_host(f)
            row = old_tracks.get(host)
            try:
                st = f.stat()
            except OSError:
                continue
            mtime, taille = int(st.st_mtime), st.st_size
            unchanged = (
                not force and row is not None
                and row["mtime"] is not None and row["taille"] is not None
                and row["mtime"] == mtime and row["taille"] == taille)
            if unchanged:
                stats["gardo"] += 1
                continue
            try:
                tg = read_tags(f)
            except Exception as e:
                # Perte de données évitée : ligne précédente conservée.
                stats["erreurs"] += 1
                log.warning("lecture tags échouée : %s (%s)", host, str(e)[:120])
                if row is not None:
                    c.execute("UPDATE tracks SET mtime=?, taille=? WHERE id=?",
                              (mtime, taille, row["id"]))
                    c.commit()  # vague 5 : libérer le verrou avant la lecture suivante
                continue
            n_relus_album += 1
            if first_tg is None:
                first_tg = tg
            if row is not None:
                stats["relues"] += 1
                # Mise à jour sur place (même id). L'état calculé (hash, lra,
                # lufs) n'est réinitialisé que si le fichier a effectivement
                # changé (mtime ou taille différents d'une ligne connue en
                # base). Sans ligne connue — premier scan depuis l'ajout des
                # colonnes — on ne peut pas prouver un changement : on
                # conserve l'état calculé et on enregistre la ligne (T6,
                # correction 6-ter : le 18/12, l'absence de ligne connue
                # faisait effacer 28 016 hashes + les LRA au premier scan
                # post-vague 5).
                if row["mtime"] is None or row["taille"] is None:
                    meme_fichier = True
                else:
                    meme_fichier = (
                        row["mtime"] == mtime and row["taille"] == taille)
                c.execute(
                    "UPDATE tracks SET titre=?, num_piste=?, num_disque=?, annee=?,"
                    " genre=?, compositeur=?, duree_ms=?, format=?, sample_rate=?,"
                    " bit_depth=?, dsd_rate=?, mtime=?, taille=?, hash=?, lra=?,"
                    " lufs=?, mbid=?, statut=? WHERE id=?",
                    (tg.get("titre"), tg.get("num_piste"), tg.get("num_disque"),
                     tg.get("annee"), tg.get("genre"), tg.get("compositeur"),
                     tg.get("duree_ms"), tg.get("format") or f.suffix.lstrip("."),
                     tg.get("sample_rate"), tg.get("bit_depth"), tg.get("dsd_rate"),
                     mtime, taille,
                     row["hash"] if meme_fichier else None,
                     row["lra"] if meme_fichier else None,
                     row["lufs"] if meme_fichier else None,
                     tg.get("mbid"), _statut_piste(in_quar, tg),
                     row["id"]))
            else:
                c.execute(
                    "INSERT INTO tracks (album_id, titre, num_piste, num_disque, annee,"
                    " genre, compositeur, duree_ms, format, sample_rate, bit_depth,"
                    " dsd_rate, chemin, mtime, taille, mbid, statut)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (album_id, tg.get("titre"), tg.get("num_piste"),
                     tg.get("num_disque"), tg.get("annee"), tg.get("genre"),
                     tg.get("compositeur"), tg.get("duree_ms"),
                     tg.get("format") or f.suffix.lstrip("."), tg.get("sample_rate"),
                     tg.get("bit_depth"), tg.get("dsd_rate"), host, mtime, taille,
                     tg.get("mbid"), _statut_piste(in_quar, tg)))
                stats["nouvelles"] += 1
            c.commit()  # vague 5 : verrou libéré avant le read_tags() suivant

        # ---------- Métadonnées album ----------
        if first_tg is not None:
            # Vague 5 : first_tg (premier fichier lu) au lieu de tg (dernier) —
            # déterministe ; « tg » pouvait être arbitraire si la dernière
            # lecture d'un album échouait.
            a_artist = first_tg.get("albumartist") or first_tg.get("artiste")
            a_titre = first_tg.get("album") or old_album["titre"] or dir_c.name
            a_annee = first_tg.get("annee") or old_album["annee"]
            a_genre = first_tg.get("genre") or old_album["genre"]
            artist_id = old_album["artist_id"]
            if a_artist:
                row = c.execute("SELECT id FROM artists WHERE nom=?", (a_artist,)).fetchone()
                artist_id = row["id"] if row else c.execute(
                    "INSERT INTO artists (nom) VALUES (?)", (a_artist,)).lastrowid
            statut = ("quarantaine" if in_quar
                      else "incomplet" if not (a_artist and a_titre and a_annee)
                      else "ok")
        else:
            a_titre, a_annee, a_genre = old_album["titre"], old_album["annee"], old_album["genre"]
            artist_id = old_album["artist_id"]
            statut = old_album["statut"]
            if in_quar:
                statut = "quarantaine"
            elif not (a_titre and a_annee):
                statut = "incomplet"

        # Pochette (1re image du dossier, par nom)
        images = infos["images"]
        pochette = to_host(images[0]) if images else None
        if old_album["chemin_pochette"] != pochette:
            c.execute("UPDATE albums SET chemin_pochette=? WHERE id=?",
                      (pochette, album_id))
            c.execute("DELETE FROM images WHERE album_id=?", (album_id,))
            if pochette:
                c.execute("INSERT INTO images (album_id, chemin) VALUES (?,?)",
                          (album_id, pochette))

        n, duree = c.execute(
            "SELECT count(*), coalesce(sum(duree_ms),0)/1000.0 FROM tracks"
            " WHERE album_id=?", (album_id,)).fetchone()
        c.execute(
            "UPDATE albums SET artist_id=?, titre=?, annee=?, genre=?, statut=?,"
            " n_pistes=?, duree_totale=? WHERE id=?",
            (artist_id, a_titre, a_annee, a_genre, statut, n, round(duree, 1), album_id))

        c.commit()
        done += len(infos["audio"])
        doublons._job_progress(
            job_id, done, str(dir_c.relative_to(racine)))

    # ---------- 4) Fichiers disparus du disque ----------
    for host, r in list(old_tracks.items()):
        if host not in disk_files_hosts:
            c.execute("DELETE FROM tracks WHERE id=?", (r["id"],))
            stats["supprimees"] += 1
    c.commit()

    # ---------- 4bis) Albums à 0 piste : purge des fantômes ----------
    # Un album dont la dernière piste a été retirée (par ce scan, ou par une
    # opération antérieure : litige résolu, renommage de dossier, déplacement
    # à la main...) laisse une ligne morte. Règle unique de fin de scan :
    #  - dossier disparu du disque -> la ligne est purgée (avec ses
    #    orphelins : issues, images, enrich_candidates) ;
    #  - dossier encore présent    -> l'album passe en « manquant »
    #    (ré-indexé dès que des fichiers y reviennent).
    fantomes = [r["id"] for r in c.execute(
        "SELECT a.id FROM albums a WHERE NOT EXISTS"
        " (SELECT 1 FROM tracks t WHERE t.album_id=a.id)").fetchall()]
    n_phant = 0
    for album_id in fantomes:
        a = c.execute(
            "SELECT dossier, statut, n_pistes FROM albums WHERE id=?",
            (album_id,)).fetchone()
        if os.path.isdir(db.container_path(a["dossier"])):
            if a["statut"] != "manquant" or a["n_pistes"] != 0:
                c.execute(
                    "UPDATE albums SET n_pistes=0, statut='manquant'"
                    " WHERE id=?", (album_id,))
            continue
        c.execute("DELETE FROM issues WHERE album_id=?", (album_id,))
        c.execute("DELETE FROM enrich_candidates WHERE album_id=?", (album_id,))
        c.execute("DELETE FROM images WHERE album_id=?", (album_id,))
        c.execute("DELETE FROM albums WHERE id=?", (album_id,))
        n_phant += 1
        log.info("album fantôme purgé : %s", a["dossier"])
    c.commit()
    stats["albums_phantomes"] = n_phant

    # ---------- 5) ISO ----------
    for host, taille in sorted(iso_trouves.items()):
        in_depot = 1 if "_depot_iso" in host.split("/") else 0
        row = c.execute(
            "SELECT id, statut FROM iso_files WHERE chemin=?", (host,)).fetchone()
        if row:
            c.execute(
                "UPDATE iso_files SET taille=?, in_depot=?, statut=? WHERE id=?",
                (taille, in_depot,
                 "detecte" if row["statut"] == "manquante" else row["statut"],
                 row["id"]))
        else:
            c.execute(
                "INSERT INTO iso_files (chemin, taille, in_depot, statut)"
                " VALUES (?,?,?, 'detecte')", (host, taille, in_depot))
    for r in c.execute(
            "SELECT id, chemin FROM iso_files").fetchall():
        if r["chemin"] not in iso_trouves:
            c.execute("UPDATE iso_files SET statut='manquante' WHERE id=?", (r["id"],))
    c.commit()

    # ---------- 6) Horodatage + résumé ----------
    cle = "scan_last_complet" if force else "scan_last_rapide"
    c.execute(
        "INSERT INTO settings (cle, valeur) VALUES (?,?)"
        " ON CONFLICT(cle) DO UPDATE SET valeur=excluded.valeur",
        (cle, _now()))
    c.commit()
    stats["pistes_base"] = c.execute("SELECT count(*) FROM tracks").fetchone()[0]
    stats["albums"] = c.execute("SELECT count(*) FROM albums").fetchone()[0]
    stats["iso"] = iso_trouves
    stats["secondes"] = round(time.time() - t0)
    c.close()
    log.info("scan %s termine : %s", "complet" if force else "rapide", _resume(stats))
    return stats
