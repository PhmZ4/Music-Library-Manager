"""Vague 7 — Éclatement des albums mono-fichier avec cue sheet.

Certains albums de la bibliothèque sont stockés en un seul fichier audio
(FLAC) accompagné d'un cue sheet (`.cue`) qui décrit les pistes : titres,
artistes, positions (MM:SS:FF, 75 images/s). Le scan les indexe comme une
seule piste géante « incomplet » ; LMS ne sait pas les diffuser piste par
piste.

Ce module éclate le fichier en pistes unitaires, avec leurs métadonnées :

- Détection (lecture seule, vague 13 : cache disque persistant + re-walk
  en arrière-plan — la page ne bloque plus) : un dossier est « éclatable »
  s'il contient exactement UN fichier audio FLAC et UN `.cue` dont la ligne
  FILE pointe vers ce fichier. Les autres cas (cues orphelins, dossiers
  multi-fichiers, multi-cues, DSD) sont listés avec un motif et ignorés.
- Job de fond de type « cue » (un par dossier) :
  1. pour chaque piste du cue : découpage ffmpeg sample-accurate
     (atrim + re-encodage FLAC — perte nulle), vérification de la durée,
     écriture des tags (titre, artiste, album, année, genre, n° de piste)
     via le module `tags` ;
  2. une fois TOUTES les pistes écrites et vérifiées : le fichier source,
     le `.cue` et le `.log` éventuel vont en corbeille (annulable tant que
     la corbeille n'est pas purgée) ;
  3. les lignes de base du fichier source sont retirées (journal D7) ;
  4. en fin de job : un scan rapide est lancé automatiquement pour indexer
     les nouvelles pistes (sauf si un scan tourne déjà).
- Reprenable : le nom de sortie est déterministe (`NN-Titre.flac`) ; une
  piste déjà coupée avec la bonne durée n'est pas recoupée, une sortie
  existante de mauvaise durée est écrasée. Un redémarrage en pleine
  exécution perd seulement le dossier en cours (le fichier source est
  intact tant que toutes les pistes ne sont pas vérifiées).
- Lecture seule sur la bibliothèque hors des dossiers traités ; aucun
  fichier existant n'est jamais modifié.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db, doublons, logs, tags

TTL_DETECT_S = 60
_detect_cache = {"ts": 0.0, "valeur": None}
# Vague 13 : au plus un re-walk de détection en arrière-plan à la fois.
_refresh_lock = threading.Lock()
_refresh_en_cours = False
FICHIER_CACHE_DETECTION = "cues_detection.json"

_LOG = "cue"

# Caractères interdits dans les noms de fichiers (tous systèmes)
_ILLEGALS = re.compile(r'[\\/:*?"<>|]')


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _n(v) -> str:
    return f"{v:,}".replace(",", " ")


def invalider_detect():
    _detect_cache["ts"] = 0.0
    _detect_cache["valeur"] = None


# ----------------------------------------------------------------------
# Parseur de cue sheet
# ----------------------------------------------------------------------

def _tms_to_samples(tms: str, sr: int) -> int:
    """MM:SS:FF (75 images/s) -> échantillons."""
    m, s, f = (int(x) for x in tms.split(":"))
    return int(((m * 60 + s) * 75 + f) * sr / 75)


def _tms_to_seconds(tms: str) -> float:
    m, s, f = (int(x) for x in tms.split(":"))
    return m * 60 + s + f / 75.0


def parser_cue(text: str) -> dict:
    """Parse un cue sheet (sous-ensemble standard : FILE WAVE, TRACK AUDIO,
    INDEX 01, PERFORMER/TITLE en tête ou en REM, DATE/GENRE en REM,
    TITLE/PERFORMER par piste).

    Lève ValueError si la structure est invalide (pas de FILE, pas de
    TRACK, pas d'INDEX 01).
    """
    rems, file, tracks, cur = {}, None, [], None
    performer, title = None, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        tok = line.split(None, 1)
        key = tok[0].upper()
        rest = tok[1] if len(tok) > 1 else ""
        if key == "REM":
            m = re.match(r'(\w+)\s+(.*)', rest)
            if m:
                k, v = m.group(1).upper(), m.group(2).strip()
                if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                    v = v[1:-1]
                rems.setdefault(k, v)
                # REM PERFORMER/TITLE : variante fréquente des champs d'album
                if k in ("PERFORMER", "TITLE"):
                    if performer is None and k == "PERFORMER":
                        performer = v
                    if title is None and k == "TITLE":
                        title = v
        elif key == "FILE":
            m = re.match(r'"(.+)"\s+(\w+)', rest)
            if not m:
                raise ValueError(f"ligne FILE illisible : {line[:80]}")
            file = m.group(1)
        elif key in ("PERFORMER", "TITLE") and cur is None:
            # En-tête d'album (avant la première TRACK)
            v = rest.strip()
            if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                v = v[1:-1]
            if v:
                if key == "PERFORMER":
                    performer = performer or v
                else:
                    title = title or v
        elif key == "TRACK":
            m = re.match(r'(\d+)\s+(\w+)', rest)
            if not m or m.group(2).upper() != "AUDIO":
                raise ValueError(f"TRACK attendu AUDIO : {line[:80]}")
            cur = {"num": int(m.group(1)), "titre": None, "artiste": None,
                   "index01": None}
            tracks.append(cur)
        elif key in ("TITLE", "PERFORMER"):
            if cur is None:
                continue
            v = rest.strip()
            if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                v = v[1:-1]
            cur["titre" if key == "TITLE" else "artiste"] = v or None
        elif key == "INDEX":
            m = re.match(r'01\s+(\d{1,2}:\d{2}:\d{2})', rest)
            if m and cur is not None and cur["index01"] is None:
                cur["index01"] = m.group(1)
    if not file:
        raise ValueError("cue sans ligne FILE")
    if not tracks or any(t["index01"] is None for t in tracks):
        raise ValueError("cue sans TRACK INDEX 01 valide")
    return {"file": file, "rems": rems, "performer": performer,
            "title": title, "tracks": tracks}


# ----------------------------------------------------------------------
# Détection
# ----------------------------------------------------------------------

def _chemin_cache_disque() -> Path:
    """Vague 13 : le dernier résultat de détection survit aux redémarrages
    (écrit dans le dossier de données, à côté de la base)."""
    return Path(db.data_dir()) / FICHIER_CACHE_DETECTION


def _ecrire_cache_disque(valeur: dict) -> None:
    try:
        p = _chemin_cache_disque()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(valeur, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)  # écriture atomique
    except OSError as e:
        logs.get(_LOG).warning("cache détection cue : écriture disque impossible (%s)", e)


def _lire_cache_disque():
    """Retourne le dernier résultat persisté, ou None (absent/corrompu)."""
    try:
        data = json.loads(_chemin_cache_disque().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (isinstance(data, dict)
            and isinstance(data.get("eclatables"), list)
            and isinstance(data.get("ignores"), list)):
        return data
    return None


def _detecter_scan():
    """Walk bloquant de la bibliothèque (quelques dizaines de secondes sur
    gros volume USB). Retourne None si la bibliothèque est indisponible —
    dans ce cas RIEN n'est mis en cache : le dernier résultat connu (mémoire
    ou disque) est conservé tel quel."""
    racine = Path(db.music_root())
    prefix = db.music_host_prefix()
    if not racine.is_dir():
        return None
    eclatables, ignores = [], []
    for root, dirs, files in os.walk(racine):
        rp = Path(root)
        parts = rp.relative_to(racine).parts
        if parts and parts[0] in {"_corbeille"}:
            continue
        if not parts:
            dirs[:] = [d for d in dirs if d not in {"_corbeille"}]
        cues = [f for f in files if f.lower().endswith(".cue")]
        if not cues:
            continue
        audio = [f for f in files
                 if f.lower().endswith((".flac", ".dsf", ".wav"))
                 and not f.startswith("._")]
        host_dir = prefix + "/" + str(rp.relative_to(racine)).replace(os.sep, "/")
        if len(cues) > 1:
            ignores.append({"dossier": host_dir, "motif": "plusieurs cue sheets — à traiter manuellement"})
            continue
        cue_name = cues[0]
        cue_path = rp / cue_name
        try:
            parsed = parser_cue(cue_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError) as e:
            ignores.append({"dossier": host_dir, "motif": f"cue illisible ({str(e)[:60]})"})
            continue
        if len(audio) != 1:
            ignores.append({
                "dossier": host_dir,
                "motif": f"{len(audio)} fichiers audio dans le dossier — cas non standard"})
            continue
        if parsed["file"] != audio[0]:
            ignores.append({
                "dossier": host_dir,
                "motif": f"le cue pointe vers « {parsed['file']} » qui n'est pas dans le dossier"})
            continue
        if audio[0].lower().endswith((".dsf", ".wav")):
            ignores.append({"dossier": host_dir,
                            "motif": f"format {audio[0].lower()[-4:]} — éclatement FLAC uniquement"})
            continue
        try:
            taille = (rp / audio[0]).stat().st_size
        except OSError:
            ignores.append({"dossier": host_dir, "motif": "fichier source illisible"})
            continue
        rems = parsed["rems"]
        eclatables.append({
            "dossier": host_dir,
            "rel": str(rp.relative_to(racine)).replace(os.sep, "/"),
            "cue": f"{host_dir}/{cue_name}",
            "fichier": f"{host_dir}/{audio[0]}",
            "fichier_nom": audio[0],
            "n_pistes": len(parsed["tracks"]),
            "taille": taille,
            "artiste": parsed.get("performer"),
            "album": parsed.get("title"),
            "annee": rems.get("DATE"),
        })
    eclatables.sort(key=lambda d: d["dossier"])
    ignores.sort(key=lambda d: d["dossier"])
    valeur = {"eclatables": eclatables, "ignores": ignores, "ts": time.time()}
    _detect_cache.update(ts=valeur["ts"], valeur=valeur)
    _ecrire_cache_disque(valeur)
    return valeur


def _lancer_rafraichissement() -> None:
    """Vague 13 : re-walk en arrière-plan (au plus un à la fois). La page
    sert immédiatement le dernier résultat connu pendant ce re-walk."""
    global _refresh_en_cours
    with _refresh_lock:
        if _refresh_en_cours:
            return
        _refresh_en_cours = True

    def _run():
        global _refresh_en_cours
        try:
            _detecter_scan()
        except Exception as e:
            logs.get(_LOG).error("rafraîchissement détection cue en arrière-plan : %s", e)
        finally:
            with _refresh_lock:
                _refresh_en_cours = False

    threading.Thread(target=_run, daemon=True, name="cues-detection").start()


def detecter(force: bool = False) -> dict:
    """Liste les dossiers de la bibliothèque avec leur état cue.

    Retourne {"eclatables": [...], "ignores": [...], "ts": ...} :
    - eclatables : exactement 1 FLAC + 1 .cue pointant dessus ;
    - ignores : tout le reste (motif lisible pour l'utilisateur).

    Vague 13 (stale-while-revalidate) — la page /indexation ne bloque plus :
    - cache mémoire frais (< 60 s) : renvoyé tel quel ;
    - cache périmé : dernier résultat connu renvoyé immédiatement (mémoire,
      sinon cache disque persistant) pendant qu'un re-walk complet se fait
      en arrière-plan ;
    - aucun résultat connu (tout premier démarrage) : un walk synchrone,
      inévitable une seule fois ;
    - force=True (lancement du job d'éclatement) : re-walk synchrone,
      le job doit partir sur une liste fraîche.
    """
    now = time.time()
    if (not force and _detect_cache["valeur"] is not None
            and now - _detect_cache["ts"] < TTL_DETECT_S):
        return _detect_cache["valeur"]
    if force:
        scanne = _detecter_scan()
        return scanne if scanne is not None else {"eclatables": [], "ignores": [], "ts": now}
    valeur = _detect_cache["valeur"]
    if valeur is None:
        valeur = _lire_cache_disque()
    if valeur is not None:
        _lancer_rafraichissement()
        return valeur
    scanne = _detecter_scan()
    return scanne if scanne is not None else {"eclatables": [], "ignores": [], "ts": now}


# ----------------------------------------------------------------------
# Job d'éclatement
# ----------------------------------------------------------------------

def demarrer() -> dict:
    """Lance le job d'éclatement (refusé si un job cue ou un scan tourne)."""
    if doublons.jobs_actifs("cue"):
        return {"ok": False, "erreur": "un job d'éclatement est déjà en cours"}
    if doublons.jobs_actifs("scan"):
        return {"ok": False, "erreur": "un scan est en cours — attendez sa fin"}
    # Vague 13 : re-walk synchrone — le job doit partir sur une liste fraîche.
    det = detecter(force=True)
    if not det["eclatables"]:
        return {"ok": False, "erreur": "aucun album mono-fichier à éclater"}
    c = db.connect()
    job_id = doublons._job_ins(c, "cue", len(det["eclatables"]))
    c.close()
    logs.get(_LOG).info("job cue %d démarré : %d dossier(s)",
                        job_id, len(det["eclatables"]))
    threading.Thread(target=_worker, args=(job_id,), daemon=True).start()
    return {"ok": True, "job": job_id, "total": len(det["eclatables"])}


def _worker(job_id: int):
    det = detecter()
    eclatables = det["eclatables"]
    ok = echecs = 0
    erreurs = []
    for i, alb in enumerate(eclatables, start=1):
        doublons._job_progress(job_id, i - 1, alb["dossier"].split("/")[-1])
        try:
            r = _traiter_dossier(alb)
            ok += 1
            logs.get(_LOG).info("éclaté %s : %s", alb["dossier"], r)
        except Exception as e:
            echecs += 1
            erreurs.append(f"{alb['dossier'].split('/')[-1]} : {str(e)[:120]}")
            logs.get(_LOG).error("éclatement %s : %s", alb["dossier"], e)
            doublons._job_progress(job_id, i, f"ÉCHEC {alb['dossier'].split('/')[-1]} : {str(e)[:80]}")
    # Scan rapide automatique pour indexer les nouvelles pistes.
    from . import scan
    try:
        r = scan.demarrer_scan("rapide")
        auto = " — scan rapide lancé" if "job_id" in r else f" (scan auto : {r.get('erreur', '?')})"
    except Exception as e:
        auto = f" (scan auto : {str(e)[:80]})"
        logs.get(_LOG).error("scan rapide auto : %s", e)
    detail = (f"{ok} dossier(s) éclaté(s), {echecs} échec(s){auto}")
    if erreurs:
        detail += " — " + " ; ".join(erreurs[:5])
    doublons._job_fin(job_id, "terminee", detail)
    invalider_detect()


def _nom_sortie(num: int, titre: str) -> str:
    t = _ILLEGALS.sub(" ", titre or "").strip()
    t = re.sub(r"\s+", " ", t)
    return f"{num:02d}-{t}.flac"


def _traiter_dossier(alb: dict) -> str:
    """Éclate UN dossier (1 FLAC + 1 cue). Retourne un résumé lisible."""
    prefix = db.music_host_prefix()
    racine = Path(db.music_root())
    dossier_c = racine / alb["rel"]
    src_c = dossier_c / alb["fichier_nom"]
    cue_c = dossier_c / Path(alb["cue"]).name

    parsed = parser_cue(cue_c.read_text(encoding="utf-8", errors="replace"))
    rems = parsed["rems"]
    src = tags._ouvrir(str(src_c))[0]
    sr = src.info.sample_rate
    total_samples = int(round(src.info.length * sr))
    tracks = parsed["tracks"]

    # Bornes en échantillons
    bounds = []
    for i, t in enumerate(tracks):
        start = _tms_to_samples(t["index01"], sr)
        end = (_tms_to_samples(tracks[i + 1]["index01"], sr)
               if i + 1 < len(tracks) else total_samples)
        bounds.append((start, end))

    def host(p: Path) -> str:
        return prefix + "/" + str(p.relative_to(racine)).replace(os.sep, "/")

    coupes = 0
    for i, (t, (start, end)) in enumerate(zip(tracks, bounds), start=1):
        titre = t["titre"] or t["artiste"] or f"Piste {i:02d}"
        out_c = dossier_c / _nom_sortie(i, titre)
        attendus = end - start
        deja = False
        if out_c.exists():
            try:
                o = tags._ouvrir(str(out_c))[0]
                if abs(int(round(o.info.length * sr)) - attendus) <= 2:
                    deja = True  # déjà coupée (reprise)
                else:
                    out_c.unlink()  # sortie existante incohérente -> recoupe
            except Exception:
                out_c.unlink()
        if not deja:
            dur_s = attendus / sr
            # atrim exprime les bornes en secondes (float) — précision float64
            # largement inférieure à un échantillon ; la tolérance ±2 échantillons
            # de la vérification couvre le reste.
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src_c),
                   "-af", f"atrim=start={start / sr:.9f}:end={end / sr:.9f},asetpts=PTS-STARTPTS",
                   "-c", "flac", str(out_c)]
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=max(300, dur_s * 30))
            if r.returncode != 0:
                raise RuntimeError(f"ffmpeg piste {i:02d} : {r.stderr.strip()[:200]}")
            o = tags._ouvrir(str(out_c))[0]
            got = int(round(o.info.length * sr))
            if abs(got - attendus) > 2:
                raise RuntimeError(f"piste {i:02d} : durée {got} ≠ attendue {attendus}")
            coupes += 1
            logs.get(_LOG).info("piste %02d coupée : %s (%d s)", i, titre, dur_s)
        # Tags toujours écrits (idempotent : une piste coupée avant une
        # interruption éventuelle mais non taguée est taguée à la reprise).
        valeurs = {
            "titre": titre,
            "artiste": t["artiste"] or parsed.get("performer"),
            "albumartist": parsed.get("performer"),
            "album": parsed.get("title"),
            "annee": rems.get("DATE"),
            "genre": rems.get("GENRE"),
            "num_piste": str(i),
        }
        tags.ecrire(str(out_c), valeurs)

    # Toutes les pistes sont vérifiées : source + cue (+ log) en corbeille.
    deplaces = []
    for f in [src_c, cue_c]:
        if f.exists():
            deplaces.append(doublons._vers_corbeille(host(f)))
    log_c = dossier_c / (Path(alb["fichier_nom"]).stem + ".log")
    if log_c.exists():
        deplaces.append(doublons._vers_corbeille(host(log_c)))

    # Base : retrait des lignes source (journal D7) + recalc album.
    c = db.connect()
    try:
        row = c.execute("SELECT * FROM tracks WHERE chemin=?",
                        (host(src_c),)).fetchone()
        if row:
            doublons._retirer_piste(c, row, "éclatement cue sheet (vague 7)")
        c.commit()
    finally:
        c.close()
    return (f"{len(tracks)} pistes (dont {coupes} coupées cette fois), "
            f"source en corbeille")
