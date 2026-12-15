"""Indexation incrémentale d'un sous-arbre de la bibliothèque (phase 4).

Utilisé après extraction d'ISO : les pistes extraites entrent au catalogue
avec statut « quarantaine » (cadrage D5) et alimentent la file d'enrichissement.

Idempotent sur un arbre : les lignes des albums/pistes situés dans l'arbre
sont régénérées (l'arbre est la propriété exclusive de l'application).
Aucune écriture sur les fichiers audio.
"""
import os
import re
from pathlib import Path

AUDIO_EXTS = {".flac", ".dsf", ".wav"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}


def parse_num(val):
    """'3/12' -> 3, '3' -> 3, None -> None"""
    if not val:
        return None
    m = re.match(r"\s*(\d+)", str(val))
    return int(m.group(1)) if m else None


def _txt(fr):
    """Texte d'une frame ID3 (texte, liste ou ID3TimeStamp) -> str ou None."""
    if fr is None:
        return None
    t = getattr(fr, "text", None)
    if isinstance(t, (list, tuple)):
        return str(t[0]) if t else None
    if t is not None:
        return str(t)
    return str(fr) if fr else None


def _txxx(t, desc: str):
    """Valeur d'une frame TXXX par description (MBID, D1)."""
    try:
        frames = t.getall("TXXX")
    except Exception:
        return None
    for fr in frames:
        if (getattr(fr, "desc", "") or "").lower() == desc.lower():
            txt = getattr(fr, "text", None)
            if isinstance(txt, (list, tuple)):
                return str(txt[0]).strip() if txt else None
            return str(txt).strip() if txt else None
    return None


def read_tags(path: Path):
    """Lecture tags + info par format. Retourne dict normalisé. Lecture seule.

    Logique identique à src/mlm_index.py (script d'indexation complète).
    """
    from mutagen.flac import FLAC
    from mutagen.dsf import DSF
    from mutagen.wave import WAVE

    ext = path.suffix.lower()
    out = {
        "format": ext.lstrip("."),
        "titre": None, "artiste": None, "albumartist": None, "album": None,
        "annee": None, "genre": None, "compositeur": None,
        "num_piste": None, "num_disque": None,
        "duree_ms": None, "sample_rate": None, "bit_depth": None, "dsd_rate": None,
        "mbid": None,
    }
    if ext == ".flac":
        a = FLAC(str(path))
        t = a.tags or {}
        g = lambda k: (t.get(k) or [None])[0] if isinstance(t.get(k), list) else t.get(k)
        out.update(
            titre=g("title"), artiste=g("artist"), albumartist=g("albumartist"),
            album=g("album"), annee=g("date") or g("year"), genre=g("genre"),
            compositeur=g("composer"),
            num_piste=parse_num(g("tracknumber")), num_disque=parse_num(g("discnumber")),
            sample_rate=a.info.sample_rate, bit_depth=a.info.bits_per_sample,
            duree_ms=int(a.info.length * 1000),
            mbid=(g("musicbrainz albumid") or g("musicbrainz releasegroupid")),
        )
    elif ext == ".dsf":
        a = DSF(str(path))
        t = a.tags or {}
        g = lambda k: _txt(t.get(k))
        out.update(
            titre=g("TIT2"), artiste=g("TPE1"), albumartist=g("TPE2"), album=g("TALB"),
            annee=(g("TDRC") or "")[:4] or None, genre=g("TCON"), compositeur=g("TCOM"),
            num_piste=parse_num(g("TRCK")), num_disque=parse_num(g("TPOS")),
            sample_rate=a.info.sample_rate,
            dsd_rate=a.info.sample_rate // 1000,
            duree_ms=int(a.info.length * 1000),
            mbid=_txxx(t, "MusicBrainz Album Id"),
        )
    elif ext == ".wav":
        a = WAVE(str(path))
        t = a.tags or {}
        g = lambda k: _txt(t.get(k))
        out.update(
            titre=g("TIT2"), artiste=g("TPE1"), albumartist=g("TPE2"), album=g("TALB"),
            annee=(g("TDRC") or "")[:4] or None, genre=g("TCON"), compositeur=g("TCOM"),
            num_piste=parse_num(g("TRCK")), num_disque=parse_num(g("TPOS")),
            sample_rate=a.info.sample_rate, bit_depth=a.info.bits_per_sample,
            duree_ms=int(a.info.length * 1000),
            mbid=_txxx(t, "MusicBrainz Album Id"),
        )
    return out


def _dossiers_albums(arbre: Path):
    """Dossiers contenant directement des fichiers audio (idempotent : pas de redéscente)."""
    albums = {}
    for root, dirs, files in os.walk(arbre):
        rp = Path(root)
        audio = [f for f in files
                 if f.lower().endswith(tuple(AUDIO_EXTS)) and not f.startswith("._")]
        if audio:
            albums[str(rp)] = [str(rp / f) for f in sorted(audio, key=str.lower)]
            dirs[:] = []
    return albums


def indexer_arbre(c, arbre_host: str, iso_job_id: int | None = None) -> dict:
    """Indexe (régénère) l'arbre `arbre_host` (chemin hôte) dans la base.

    Retourne {"albums": n, "pistes": n, "erreurs": [ (fichier, message), ... ]}.
    L'appelant tient le curseur `c` et fait le commit.
    iso_job_id : job ISO d'origine des extraits (vague 1, P1.7c — la colonne
    tracks.iso_job_id n'était jamais remplie).
    """
    from . import db

    def _to_host(p: str) -> str:
        """Chemin conteneur -> chemin hôte (convention de la base)."""
        root = db.music_root().rstrip("/")
        prefix = db.music_host_prefix()
        return prefix + p[len(root):] if p.startswith(root) else p

    arbre = Path(db.container_path(arbre_host))
    if not arbre.is_dir():
        raise ValueError(f"arbre inaccessible : {arbre_host}")

    # Nettoyage idempotent : lignes existantes situées dans l'arbre.
    # Vague 1, P1.4 : LIKE échappé — le préfixe contient des _ (_a_classer,
    # _depot_iso) qui, non échappés, matchent n'importe quel caractère et
    # pouvaient effacer les lignes d'arbres frères différant d'un caractère.
    prefx = arbre_host.rstrip("/") + "/"
    like_prefx = db.like_esc(prefx) + "%"
    c.execute("DELETE FROM tracks WHERE chemin LIKE ? ESCAPE '\\' OR chemin = ?",
              (like_prefx, prefx.rstrip("/")))
    c.execute("DELETE FROM albums WHERE dossier LIKE ? ESCAPE '\\' OR dossier = ?",
              (like_prefx, prefx.rstrip("/")))

    INS_ALBUM = ("INSERT INTO albums (artist_id, titre, annee, genre, statut, dossier)"
                 " VALUES (?,?,?,?,?,?)")
    INS_TRACK = ("INSERT INTO tracks (album_id, titre, num_piste, num_disque, annee, genre,"
                 " compositeur, duree_ms, format, sample_rate, bit_depth, dsd_rate, chemin,"
                 " statut, iso_job_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    INS_IMG = "INSERT INTO images (album_id, chemin) VALUES (?,?)"

    n_albums = n_pistes = 0
    erreurs = []
    for album_dir, files in sorted(_dossiers_albums(arbre).items()):
        ap = Path(album_dir)
        album_id = None
        duree_tot = 0.0
        for f in files:
            try:
                tg = read_tags(Path(f))
            except Exception as e:
                erreurs.append((f, str(e)[:120]))
                continue
            if album_id is None:
                a_artist = tg.get("albumartist") or tg.get("artiste")
                artist_id = None
                if a_artist:
                    row = c.execute("SELECT id FROM artists WHERE nom = ?", (a_artist,)).fetchone()
                    artist_id = row["id"] if row else c.execute(
                        "INSERT INTO artists (nom) VALUES (?)", (a_artist,)).lastrowid
                album_id = c.execute(INS_ALBUM, (
                    artist_id, tg.get("album") or ap.name, tg.get("annee"),
                    tg.get("genre"), "quarantaine", _to_host(album_dir))).lastrowid
                n_albums += 1
            c.execute(INS_TRACK, (
                album_id, tg.get("titre") or Path(f).stem, tg.get("num_piste"),
                tg.get("num_disque"), tg.get("annee"), tg.get("genre"),
                tg.get("compositeur"), tg.get("duree_ms"),
                tg.get("format") or Path(f).suffix.lstrip("."),
                tg.get("sample_rate"), tg.get("bit_depth"), tg.get("dsd_rate"),
                _to_host(f), "quarantaine", iso_job_id,
            ))
            n_pistes += 1
            duree_tot += (tg.get("duree_ms") or 0) / 1000.0
        if album_id is not None:
            imgs = sorted(
                (ap / x for x in os.listdir(ap)
                 if x.lower().endswith(tuple(IMAGE_EXTS)) and not x.startswith("._")),
                key=lambda p: p.name.lower())
            if imgs:
                c.execute(INS_IMG, (album_id, _to_host(str(imgs[0]))))
                c.execute("UPDATE albums SET chemin_pochette=? WHERE id=?",
                          (_to_host(str(imgs[0])), album_id))
            c.execute("UPDATE albums SET n_pistes=?, duree_totale=? WHERE id=?",
                      (n_pistes if n_pistes else 0, round(duree_tot, 1), album_id))
            n_pistes = 0
            duree_tot = 0.0
    return {"albums": n_albums, "pistes": sum(
        r[0] for r in c.execute(
            "SELECT count(*) FROM tracks WHERE chemin LIKE ? ESCAPE '\\' OR chemin = ?",
            (like_prefx, prefx.rstrip("/"))).fetchall()), "erreurs": erreurs}
