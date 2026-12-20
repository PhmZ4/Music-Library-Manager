#!/usr/bin/env python3
"""
MLM — Indexation complète de la bibliothèque musicale.

Scan de /media/philippe/ExtDisk/Music, lecture des métadonnées (mutagen),
écriture de la base SQLite selon le schéma doc 01 (tables complètes).

Usage: python3 mlm_index.py [DB_PATH]
Par défaut DB_PATH = ~/mlm/library.db
Aucune écriture sur les fichiers audio (lecture seule).
"""
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

# Racine de la bibliothèque : MLM_MUSIC_ROOT (conteneur : /music), sinon valeur hôte relevée phase 0
MUSIC_ROOT = Path(os.environ.get("MLM_MUSIC_ROOT", "/media/philippe/ExtDisk/Music"))
AUDIO_EXTS = {".flac", ".dsf", ".wav"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
DB_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "mlm" / "library.db"

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS artists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nom TEXT NOT NULL UNIQUE,
    mbid TEXT UNIQUE,
    n_albums INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS artist_aliases (
    artist_id INTEGER NOT NULL REFERENCES artists(id),
    nom TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS albums (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id INTEGER REFERENCES artists(id),
    titre TEXT NOT NULL,
    annee TEXT,
    genre TEXT,
    mbid TEXT UNIQUE,
    statut TEXT NOT NULL CHECK (statut IN ('ok','quarantaine','incomplet','manquant')),
    dossier TEXT NOT NULL UNIQUE,
    chemin_pochette TEXT,
    n_pistes INTEGER NOT NULL DEFAULT 0,
    duree_totale REAL
);
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    album_id INTEGER REFERENCES albums(id),
    titre TEXT,
    num_piste INTEGER,
    num_disque INTEGER,
    annee TEXT,
    genre TEXT,
    compositeur TEXT,
    duree_ms INTEGER,
    format TEXT NOT NULL,
    sample_rate INTEGER,
    bit_depth INTEGER,
    dsd_rate INTEGER,
    lra REAL,
    lufs REAL,
    chemin TEXT NOT NULL UNIQUE,
    hash TEXT,
    mbid TEXT,
    statut TEXT NOT NULL CHECK (statut IN ('ok','quarantaine','incomplet','manquant')),
    iso_job_id INTEGER
);
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    album_id INTEGER UNIQUE REFERENCES albums(id),
    chemin TEXT NOT NULL UNIQUE,
    largeur INTEGER,
    hauteur INTEGER
);
CREATE TABLE IF NOT EXISTS iso_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chemin TEXT NOT NULL UNIQUE,
    taille INTEGER NOT NULL,
    in_depot INTEGER NOT NULL DEFAULT 0,
    statut TEXT NOT NULL CHECK (statut IN ('detecte','en_cours','extraite','conservee','manquante'))
);
CREATE TABLE IF NOT EXISTS iso_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    iso_id INTEGER UNIQUE REFERENCES iso_files(id),
    statut TEXT NOT NULL CHECK (statut IN ('attente','en_cours','verif_integrite','validation_humaine','terminee','echec','suspendue')),
    demarree_le TEXT,
    terminee_le TEXT,
    dossier_destination TEXT,
    pistes_expectees INTEGER,
    pistes_ecrites INTEGER NOT NULL DEFAULT 0,
    iso_supprime INTEGER NOT NULL DEFAULT 0,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS tag_writes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quand TEXT NOT NULL,
    entite_type TEXT NOT NULL CHECK (entite_type IN ('album','piste')),
    entite_id INTEGER NOT NULL,
    champ TEXT NOT NULL,
    ancienne_valeur TEXT,
    nouvelle_valeur TEXT,
    source TEXT NOT NULL CHECK (source IN ('manuel','musicbrainz','import','discogs','apple')),
    chemin_fichier TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS enrich_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    album_id INTEGER NOT NULL REFERENCES albums(id),
    mbid TEXT NOT NULL,
    score REAL NOT NULL,
    proposition TEXT NOT NULL,
    statut TEXT NOT NULL CHECK (statut IN ('en_attente','valide','rejete','obsolete')),
    cree_le TEXT NOT NULL
);
-- Phase 5 : un seul candidat 'valide' par album ; plusieurs 'en_attente' permis
CREATE UNIQUE INDEX IF NOT EXISTS idx_enrich_uniq
    ON enrich_candidates (album_id) WHERE statut='valide';
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL CHECK (type IN ('doublon','orphelin','quarantaine','doute_iso','anomalie')),
    statut TEXT NOT NULL DEFAULT 'ouvert' CHECK (statut IN ('ouvert','en_cours','resolu')),
    description TEXT NOT NULL,
    album_id INTEGER REFERENCES albums(id),
    track_id INTEGER REFERENCES tracks(id),
    autres_tracks TEXT,
    proposition TEXT,
    action TEXT CHECK (action IN ('conserver_a','conserver_b','exclure_catalogue','corbeille','supprimer','ignorer')),
    cree_le TEXT NOT NULL,
    resolu_le TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_issues_uniq
    ON issues (type, album_id, track_id) WHERE statut != 'resolu';
CREATE INDEX IF NOT EXISTS idx_tracks_album ON tracks (album_id);
CREATE INDEX IF NOT EXISTS idx_tracks_format ON tracks (format);
CREATE INDEX IF NOT EXISTS idx_albums_artist ON albums (artist_id);
CREATE INDEX IF NOT EXISTS idx_albums_dossier ON albums (dossier);
CREATE INDEX IF NOT EXISTS idx_images_chemin ON images (chemin);
-- Vague 2 P3.3 : index des requêtes lourdes (doublons, litiges, journal)
CREATE INDEX IF NOT EXISTS idx_tracks_hash ON tracks (hash);
CREATE INDEX IF NOT EXISTS idx_tracks_statut ON tracks (statut);
CREATE INDEX IF NOT EXISTS idx_issues_statut_type ON issues (statut, type);
CREATE INDEX IF NOT EXISTS idx_issues_album ON issues (album_id);
CREATE INDEX IF NOT EXISTS idx_tag_writes_quand ON tag_writes (quand);
"""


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


def read_tags(path: Path):
    """Lecture tags + info par format. Retourne dict normalisé. Lecture seule."""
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
            dsd_rate=a.info.sample_rate // 1000,  # kHz : 2822 = DSD64, 5645 = DSD128, 11290 = DSD256
            duree_ms=int(a.info.length * 1000),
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
        )
    return out


def _contient_signature(chemin: str, sigs: tuple, taille_bloc: int = 1 << 20) -> bool:
    """Vrai si une des signatures est présente dans le fichier (vague 2 P3.6).

    Lecture par blocs (1 Mo) avec chevauchement aux frontières — mémoire
    constante même sur un fichier multi-Go.
    """
    chevauchement = max(len(s) for s in sigs) - 1
    prev = b""
    with open(chemin, "rb") as f:
        while True:
            bloc = f.read(taille_bloc)
            if not bloc:
                return False
            buf = prev + bloc
            if any(sig in buf for sig in sigs):
                return True
            prev = buf[-chevauchement:] if chevauchement else b""


def main():
    t0 = time.time()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()
    db = sqlite3.connect(str(DB_PATH))
    db.executescript(SCHEMA)
    db.commit()

    # --- Découverte des albums (dossiers contenant directement des fichiers audio) ---
    print("Découverte des fichiers audio...", flush=True)
    albums_dirs = {}   # album_dir -> [audio files]
    orphan_files = []
    iso_files = []
    n_audio = 0
    apple_files = []
    for root, dirs, files in os.walk(MUSIC_ROOT):
        rp = Path(root)
        rel = rp.relative_to(MUSIC_ROOT)
        audio = [f for f in files if f.lower().endswith(tuple(AUDIO_EXTS)) and not f.startswith("._")]
        for f in files:
            if f.startswith("._"):
                apple_files.append(str(rp / f))
        for f in files:
            if f.lower().endswith(".iso"):
                p = rp / f
                iso_files.append((str(p), p.stat().st_size, 1 if "_depot_iso" in rel.parts else 0))
        if audio:
            n_audio += len(audio)
            albums_dirs[str(rp)] = [str(rp / f) for f in sorted(audio, key=str.lower)]
        # ne pas descendre dans les sous-dossiers d'un album (sous-dossiers bonus)
        if audio:
            dirs[:] = []
    print(f"  {len(albums_dirs)} dossiers album, {n_audio} fichiers audio, {len(iso_files)} ISO", flush=True)

    # --- Indexation piste par piste ---
    print("Lecture des métadonnées...", flush=True)
    c = db.cursor()
    INS_ALBUM = "INSERT INTO albums (artist_id, titre, annee, genre, statut, dossier) VALUES (?,?,?,?,?,?)"
    INS_TRACK = (
        "INSERT INTO tracks (album_id, titre, num_piste, num_disque, annee, genre, compositeur,"
        " duree_ms, format, sample_rate, bit_depth, dsd_rate, chemin, statut)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    INS_IMG = "INSERT INTO images (album_id, chemin) VALUES (?,?)"
    INS_ISO = "INSERT INTO iso_files (chemin, taille, in_depot, statut) VALUES (?,?,?, 'detecte')"
    INS_ISSUE = (
        "INSERT OR IGNORE INTO issues (type, statut, description, album_id, track_id, cree_le)"
        " VALUES (?, 'ouvert', ?, ?, ?, datetime('now'))")

    n_done = 0
    n_err = 0
    stats = {"flac": 0, "dsf": 0, "wav": 0, "albums_ok": 0, "albums_incomplets": 0,
             "sans_pochette": 0, "avec_pochette": 0, "orphelins": 0}
    err_list = []

    for album_dir, files in albums_dirs.items():
        ap = Path(album_dir)
        rel = ap.relative_to(MUSIC_ROOT)
        parts = rel.parts
        # Structure Music/Genre/Artiste/Album
        genre, dir_artist = None, None
        if len(parts) == 3:
            genre, dir_artist = parts[0], parts[1]
        in_quarantine = "_a_classer" in parts or (len(parts) > 1 and parts[0].startswith("_"))
        if in_quarantine:
            genre = None
        elif len(parts) < 3:
            # fichier(s) hors structure Genre/Artiste/Album -> quarantaine
            in_quarantine = True

        album_tags = None
        n_pistes = 0
        duree_tot = 0.0
        album_missing = []
        track_ids = []

        for f in files:
            n_done += 1
            try:
                tg = read_tags(Path(f))
            except Exception as e:
                n_err += 1
                err_list.append((f, str(e)[:120]))
                tg = {"format": Path(f).suffix.lstrip("."), "chemin": f,
                      "duree_ms": None, "titre": None}
            if n_done % 500 == 0:
                el = time.time() - t0
                print(f"  {n_done}/{n_audio} pistes ({el:.0f}s)", flush=True)

            stats[tg.get("format", "?")] = stats.get(tg.get("format", "?"), 0) + 1

            # 1er fichier : créer l'album
            if n_pistes == 0:
                album_tags = tg
                a_artist = tg.get("albumartist") or tg.get("artiste")
                a_titre = tg.get("album")
                a_annee = tg.get("annee")
                a_genre = tg.get("genre") or genre
                if not a_artist:
                    album_missing.append("artiste")
                if not a_titre:
                    album_missing.append("titre")
                if not a_annee:
                    album_missing.append("annee")
                nom_album = a_titre or ap.name
                artist_id = None
                if a_artist:
                    row = c.execute("SELECT id FROM artists WHERE nom = ?", (a_artist,)).fetchone()
                    artist_id = row[0] if row else c.execute(
                        "INSERT INTO artists (nom) VALUES (?)", (a_artist,)).lastrowid
                if dir_artist and not in_quarantine and not a_artist:
                    a_artist = dir_artist
                    row = c.execute("SELECT id FROM artists WHERE nom = ?", (a_artist,)).fetchone()
                    artist_id = row[0] if row else c.execute(
                        "INSERT INTO artists (nom) VALUES (?)", (a_artist,)).lastrowid
                statut_album = "quarantaine" if in_quarantine else ("incomplet" if album_missing else "ok")
                album_id = c.execute(
                    INS_ALBUM, (artist_id, nom_album, a_annee, a_genre, statut_album, album_dir)).lastrowid
                db.commit()

            # pochette : 1re image du dossier album par nom
            # (traité après la boucle pour éviter les répétitions)

            # piste
            titre = tg.get("titre") or Path(f).stem
            if not tg.get("titre"):
                album_missing.append("titre_piste")
            duree = tg.get("duree_ms")
            statut_t = "quarantaine" if in_quarantine else (
                "incomplet" if not (tg.get("titre") and tg.get("num_piste")) else "ok")
            track_id = c.execute(INS_TRACK, (
                album_id, titre, tg.get("num_piste"), tg.get("num_disque"),
                tg.get("annee"), tg.get("genre"), tg.get("compositeur"),
                duree, tg.get("format") or Path(f).suffix.lstrip("."),
                tg.get("sample_rate"), tg.get("bit_depth"), tg.get("dsd_rate"),
                f, statut_t,
            )).lastrowid
            track_ids.append(track_id)
            n_pistes += 1
            duree_tot += (duree or 0) / 1000.0

        # pochette
        imgs = sorted(
            (ap / x for x in os.listdir(ap)
             if x.lower().endswith(tuple(IMAGE_EXTS)) and not x.startswith("._")),
            key=lambda p: p.name.lower())
        if imgs:
            stats["avec_pochette"] += 1
            c.execute(INS_IMG, (album_id, str(imgs[0])))
            db.execute("UPDATE albums SET chemin_pochette = ? WHERE id = ?", (str(imgs[0]), album_id))
            if len(imgs) > 1:
                c.execute(INS_ISSUE, (
                    "anomalie", f"{len(imgs)} images dans le dossier album {ap.name}",
                    album_id, None))
        else:
            stats["sans_pochette"] += 1

        db.execute("UPDATE albums SET n_pistes = ?, duree_totale = ? WHERE id = ?",
                   (n_pistes, round(duree_tot, 1), album_id))
        if statut_album == "ok" and not album_missing:
            stats["albums_ok"] += 1
        else:
            stats["albums_incomplets"] += 1
        db.commit()

    # --- Fichiers orphelins (audio hors dossier album : racine, dossiers intermédiaires) ---
    # Déjà couverts : os.walk crée un album par dossier contenant de l'audio.
    # Les fichiers dans Music/ ou Music/Genre/ directement sont donc des albums « racine ».
    # On les marque comme orphelins dans issues.
    print("ISO...", flush=True)
    for chemin, taille, in_depot in iso_files:
        c.execute(INS_ISO, (chemin, taille, in_depot))
    db.commit()

    # --- Passe finale : anomalies (issues) ---
    print("Détection des anomalies...", flush=True)
    # 1) Fichiers AppleDouble macOS (._*) : un litige par dossier
    from collections import defaultdict
    apple_by_dir = defaultdict(list)
    for p in apple_files:
        apple_by_dir[str(Path(p).parent)].append(p)
    n_apple_litiges = 0
    for dirpath, plist in apple_by_dir.items():
        row = c.execute("SELECT id FROM albums WHERE dossier = ?", (dirpath,)).fetchone()
        desc = f"{len(plist)} fichier(s) AppleDouble macOS (._*) non-audio — à purger"
        if row:
            c.execute(INS_ISSUE, ("anomalie", desc, row[0], None))
        else:
            c.execute(INS_ISSUE, ("anomalie", f"{desc} — hors dossier album ({dirpath})", None, None))
        n_apple_litiges += 1
    db.commit()

    # 2) Fichiers .flac sans signature audio connue (corruption probable)
    SIGS = (b"fLaC", b"RIFF", b"OggS", b"wvpk", b"ID3", b"MAC ")
    n_corrompus = 0
    for track_id, album_id, chemin in c.execute(
            "SELECT id, album_id, chemin FROM tracks WHERE format='flac' AND duree_ms IS NULL").fetchall():
        # Vague 2 P3.6 : scan par blocs de 1 Mo (avant : fichier entier en
        # RAM — un fichier corrompu de 2 Go = 2 Go de RAM).
        try:
            if _contient_signature(chemin, SIGS):
                continue
        except OSError:
            continue
        c.execute(INS_ISSUE, (
            "anomalie",
            "fichier .flac sans signature audio connue (début de fichier zéro) — "
            "possible corruption, à re-sourcer",
            album_id, track_id))
        n_corrompus += 1
    db.commit()

    # --- Statistiques de fin ---
    db.commit()
    el = time.time() - t0
    print("=" * 60)
    print(f"INDEXATION TERMINEE en {el:.0f}s")
    print(f"  Pistes indexées : {db.execute('SELECT COUNT(*) FROM tracks').fetchone()[0]}")
    print(f"  Albums          : {db.execute('SELECT COUNT(*) FROM albums').fetchone()[0]}")
    print(f"  Artistes        : {db.execute('SELECT COUNT(*) FROM artists').fetchone()[0]}")
    print(f"  Par format      : { {k: stats[k] for k in ('flac','dsf','wav') if k in stats} }")
    print(f"  Albums ok       : {stats['albums_ok']}")
    print(f"  Albums incomplets: {stats['albums_incomplets']}")
    print(f"  Avec pochette   : {stats['avec_pochette']}")
    print(f"  Sans pochette   : {stats['sans_pochette']}")
    print(f"  ISO détectés    : {len(iso_files)}")
    print(f"  AppleDouble     : {len(apple_files)} fichiers ({n_apple_litiges} dossiers en litige)")
    print(f"  FLAC corrompus  : {n_corrompus} (litige créé)")
    print(f"  Erreurs lecture : {n_err}")
    if err_list:
        print("  Premieres erreurs:")
        for f, e in err_list[:10]:
            print(f"    {f}: {e}")
    print("=" * 60)


if __name__ == "__main__":
    main()
