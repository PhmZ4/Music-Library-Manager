"""Accès à la base SQLite (lecture seule pour la phase 1)."""
import os
import sqlite3


def db_path() -> str:
    return os.environ.get("MLM_DB_PATH", "/data/mlm.db")


def data_dir() -> str:
    return os.environ.get("MLM_DATA_DIR", "/data")


def music_root() -> str:
    return os.environ.get("MLM_MUSIC_ROOT", "/music")


def music_host_prefix() -> str:
    """Préfixe des chemins tels que stockés dans la base (côté hôte).
    Permet au conteneur de les traduire vers le point de montage."""
    return os.environ.get("MLM_MUSIC_HOST_PREFIX", music_root()).rstrip("/")


def container_path(chemin: str) -> str:
    """Traduit un chemin de base (préfixe hôte) en chemin local (point de montage)."""
    prefix = music_host_prefix()
    root = music_root().rstrip("/")
    if chemin == prefix or chemin.startswith(prefix + "/"):
        return root + chemin[len(prefix):]
    return chemin


def connect() -> sqlite3.Connection:
    c = sqlite3.connect(db_path())
    c.row_factory = sqlite3.Row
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
    c.commit()
    return c
