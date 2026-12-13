"""Accès à la base SQLite (lecture seule pour la phase 1)."""
import os
import sqlite3


def db_path() -> str:
    return os.environ.get("MLM_DB_PATH", "/data/mlm.db")


def music_root() -> str:
    return os.environ.get("MLM_MUSIC_ROOT", "/music")


def connect() -> sqlite3.Connection:
    c = sqlite3.connect(db_path())
    c.row_factory = sqlite3.Row
    return c
