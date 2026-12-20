"""Accès à la base SQLite (lecture seule pour la phase 1)."""
import sqlite3
import threading

from . import config

# Vague 5 : les migrations ne tournent qu'une fois par process.
# Avant : chaque connect() exécutait ~10 DDL (qui prennent le verrou d'écriture)
# — pendant un job long (hash, scan) chaque page / update de progression
# attendait ce verrou 30 s et levait « database is locked » (500 en page Litiges,
# mort du job de hash sur sa propre progression).
_MIG_LOCK = threading.Lock()
_MIG_FAIT = {"fait": False}


def db_path() -> str:
    return config.DB_PATH


def data_dir() -> str:
    return config.DATA_DIR


def music_root() -> str:
    return config.MUSIC_ROOT


def music_host_prefix() -> str:
    """Préfixe des chemins tels que stockés dans la base (côté hôte).
    Permet au conteneur de les traduire vers le point de montage."""
    return config.MUSIC_HOST_PREFIX.rstrip("/")


def container_path(chemin: str) -> str:
    """Traduit un chemin de base (préfixe hôte) en chemin local (point de montage)."""
    prefix = music_host_prefix()
    root = music_root().rstrip("/")
    if chemin == prefix or chemin.startswith(prefix + "/"):
        return root + chemin[len(prefix):]
    return chemin


def setting(c, cle: str, defaut: str | None = None) -> str | None:
    """Lecture d'un paramètre (table settings)."""
    row = c.execute("SELECT valeur FROM settings WHERE cle=?", (cle,)).fetchone()
    return row["valeur"] if row else defaut


def like_esc(pattern: str) -> str:
    """Échappe les métacaractères de LIKE (%, _, \\\\) — vague 1 P1.4 :
    les chemins contiennent des _ (_a_classer, _depot_iso, _corbeille) ;
    non échappé, _ matche n'importe quel caractère (délétions/updates sur les
    mauvais fichiers). À utiliser avec « ESCAPE '\\\' » dans le SQL."""
    return pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _has_unique_index_on(c, table: str, col: str) -> bool:
    for r in c.execute(f"PRAGMA index_list({table})").fetchall():
        if r[2]:  # unique
            cols = [x[2] for x in c.execute(f"PRAGMA index_info({r[1]})").fetchall()]
            if cols == [col]:
                return True
    return False


_ALBUMS_DEFS = {
    "id": "id INTEGER PRIMARY KEY AUTOINCREMENT",
    "artist_id": "artist_id INTEGER REFERENCES artists(id)",
    "titre": "titre TEXT NOT NULL",
    "annee": "annee TEXT",
    "genre": "genre TEXT",
    "mbid": "mbid TEXT",  # vague 1 P1.7a : PLUS UNIQUE (deux albums peuvent partager une release)
    "statut": "statut TEXT NOT NULL CHECK (statut IN ('ok','quarantaine','incomplet','manquant'))",
    "dossier": "dossier TEXT NOT NULL UNIQUE",
    "chemin_pochette": "chemin_pochette TEXT",
    "n_pistes": "n_pistes INTEGER NOT NULL DEFAULT 0",
    "duree_totale": "duree_totale REAL",
    "enrich_exclu": "enrich_exclu INTEGER NOT NULL DEFAULT 0",
}


def _rebuild_table(c, table: str, defs: dict):
    """Reconstruit `table` avec les mêmes colonnes (définitions `defs`) :
    utilisé pour lever des contraintes UNIQUE/CHECK sans perte de données.

    Vague 12 : procédure « CREATE new → DROP old → RENAME new » recommandée
    par SQLite. L'ancienne version (RENAME old → old_old) réécrivait les
    clés étrangères des autres tables vers `old_old` (SQLite ≥ 3.25,
    legacy_alter_table off) : le schéma pointait alors vers une table
    supprimée. NB : PRAGMA foreign_keys vaut OFF par défaut dans sqlite3
    (vérifié) et l'app ne l'active jamais — la procédure ci-dessus reste
    la seule sûre dans tous les cas.
    """
    cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]
    inconnues = [col for col in cols if col not in defs]
    if inconnues:
        raise RuntimeError(f"colonnes inattendues dans {table} : {inconnues}")
    c.execute(f"CREATE TABLE {table}_new (" + ",\n".join(defs[col] for col in cols) + ")")
    c.execute(f"INSERT INTO {table}_new ({', '.join(cols)}) SELECT {', '.join(cols)} FROM {table}")
    c.execute(f"DROP TABLE {table}")
    c.execute(f"ALTER TABLE {table}_new RENAME TO {table}")


_ISO_JOBS_DEFS = {
    "id": "id INTEGER PRIMARY KEY AUTOINCREMENT",
    "iso_id": "iso_id INTEGER REFERENCES iso_files(id)",  # vague 1 P1.3 : PLUS UNIQUE
    "statut": "statut TEXT NOT NULL CHECK (statut IN ('attente','en_cours','verif_integrite','validation_humaine','terminee','echec','suspendue'))",
    "demarree_le": "demarree_le TEXT",
    "terminee_le": "terminee_le TEXT",
    "dossier_destination": "dossier_destination TEXT",
    "pistes_expectees": "pistes_expectees INTEGER",
    "pistes_ecrites": "pistes_ecrites INTEGER NOT NULL DEFAULT 0",
    "iso_supprime": "iso_supprime INTEGER NOT NULL DEFAULT 0",
    "detail": "detail TEXT",
}

# Vague 12 : le journal accepte désormais les sources de repli Discogs/Apple
# (l'ancienne contrainte CHECK refusait toute autre valeur).
_TAG_WRITES_DEFS = {
    "id": "id INTEGER PRIMARY KEY AUTOINCREMENT",
    "quand": "quand TEXT NOT NULL",
    "entite_type": "entite_type TEXT NOT NULL CHECK (entite_type IN ('album','piste'))",
    "entite_id": "entite_id INTEGER NOT NULL",
    "champ": "champ TEXT NOT NULL",
    "ancienne_valeur": "ancienne_valeur TEXT",
    "nouvelle_valeur": "nouvelle_valeur TEXT",
    "source": "source TEXT NOT NULL CHECK (source IN ('manuel','musicbrainz','import','discogs','apple'))",
    "chemin_fichier": "chemin_fichier TEXT NOT NULL",
}


def _migrations(c):
    """Schéma/migrations (idempotentes) — appelées une fois par process."""
    # Table de paramètres (phase 4) : création paresseuse idempotente
    c.execute("CREATE TABLE IF NOT EXISTS settings ("
              " cle TEXT PRIMARY KEY, valeur TEXT NOT NULL)")
    # Table des jobs génériques (phase 6 : hash, mesure LRA)
    c.execute("CREATE TABLE IF NOT EXISTS jobs ("
              " id INTEGER PRIMARY KEY AUTOINCREMENT,"
              " type TEXT NOT NULL,"
              " statut TEXT NOT NULL DEFAULT 'en_cours' CHECK (statut IN ('en_cours','terminee','echec')),"
              " total INTEGER NOT NULL DEFAULT 0,"
              " fait INTEGER NOT NULL DEFAULT 0,"
              " detail TEXT,"
              " cree_le TEXT NOT NULL,"
              " fini_le TEXT)")
    # Migration indexation (A/B) : mtime + taille par piste — base du scan
    # rapide (seuls les fichiers nouveaux ou modifiés sont re-lus). Première
    # exécution après upgrade : mtime NULL => tous les fichiers sont re-lus
    # (équivalent d'un scan complet, ensuite l'incrémental est opérationnel).
    tcols = {r[1] for r in c.execute("PRAGMA table_info(tracks)")}
    if "mtime" not in tcols:
        c.execute("ALTER TABLE tracks ADD COLUMN mtime REAL")
    if "taille" not in tcols:
        c.execute("ALTER TABLE tracks ADD COLUMN taille INTEGER")
    # Migration phase 5 : l'index unique n'empêche que qu'un candidat 'valide'
    # par album — plusieurs candidats 'en_attente' sont permis (F9 : matching
    # ambigu, l'humain choisit).
    c.execute("DROP INDEX IF EXISTS idx_enrich_uniq")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_enrich_uniq"
              " ON enrich_candidates (album_id) WHERE statut='valide'")
    # Migration : flag « album laissé tel quel » — exclu de la liste
    # d'enrichissement sans aucune écriture sur les fichiers, réversible.
    cols = {r[1] for r in c.execute("PRAGMA table_info(albums)")}
    if "enrich_exclu" not in cols:
        c.execute("ALTER TABLE albums ADD COLUMN enrich_exclu INTEGER"
                  " NOT NULL DEFAULT 0")
    # Vague 12 : le journal (tag_writes) accepte les sources Discogs/Apple —
    # reconstruction si l'ancienne contrainte CHECK est encore en place.
    tw_sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table'"
                       " AND name='tag_writes'").fetchone()
    if tw_sql and tw_sql[0] and "discogs" not in tw_sql[0]:
        _rebuild_table(c, "tag_writes", _TAG_WRITES_DEFS)
    # --- Migrations vague 1 (idempotentes) ---
    # P1.3 : iso_jobs.iso_id perd son UNIQUE — une même ISO doit pouvoir être
    # re-éxtrayée (échec, doute, nouvelle version de l'image).
    if _has_unique_index_on(c, "iso_jobs", "iso_id"):
        _rebuild_table(c, "iso_jobs", _ISO_JOBS_DEFS)
    # P1.7a : albums.mbid perd son UNIQUE — deux albums peuvent légitimement
    # référencer la même release (sans ça, la 2e validation lève une
    # IntegrityError -> 500).
    if _has_unique_index_on(c, "albums", "mbid"):
        _rebuild_table(c, "albums", _ALBUMS_DEFS)
    # Vague 2 P3.3 : index des requêtes lourdes (analyse doublons : jointure
    # sur hash ; vues litiges ; journal). Idempotent, coût nul au calme.
    c.execute("CREATE INDEX IF NOT EXISTS idx_tracks_hash ON tracks (hash)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tracks_statut ON tracks (statut)")
    # Vague 6 bis : les vues par album (page Album, DR moyen du Catalogue,
    # recalculs de n_pistes) filtrent par album_id — sans index, chaque
    # sous-requête balayait la table entière (28 k lignes) : le tri « DR moyen »
    # du Catalogue demandait ~2400 sous-requêtes par page.
    c.execute("CREATE INDEX IF NOT EXISTS idx_tracks_album ON tracks (album_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_issues_statut_type ON issues (statut, type)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_issues_album ON issues (album_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tag_writes_quand ON tag_writes (quand)")
    c.commit()


def connect() -> sqlite3.Connection:
    c = sqlite3.connect(db_path(), timeout=30)  # vague 1 P1.2 : attente au lieu d'échec immédiat
    c.row_factory = sqlite3.Row
    # Robustesse (vague 1, P1.2) : WAL (mode déjà en place côté hôte) +
    # synchronous NORMAL (sûr avec WAL, I/O plus léger sur le volume USB)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    # Vague 5 : plus de DDL par connexion (verrou d'écriture) — voir en-tête.
    if not _MIG_FAIT["fait"]:
        with _MIG_LOCK:
            if not _MIG_FAIT["fait"]:
                _migrations(c)
                _MIG_FAIT["fait"] = True
    return c
