"""Module Enrichissement — phase 5 (F9, D1–D3, D11).

- MusicBrainz : recherche de releases (artiste + titre, ou MBID direct)
- Cover Art Archive : téléchargement de la pochette (D3 : JPEG ~1000 px)
- Aucune écriture automatique : le matching est toujours validé par un humain,
  champ par champ (cadrage §9). En cas de doute (aucun candidat, conflit de
  destination) : pas d'écriture, décision humaine (D11).

API MusicBrainz : gratuite pour usage non commercial, sans compte,
User-Agent obligatoire (vérifié phase 0). Limite : 1 requête/seconde.
"""
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import db, logs

MB_BASE = "https://musicbrainz.org/ws/2"
CAA_BASE = "https://coverartarchive.org"
# Agent identifié (contact obligatoire côté MusicBrainz) ; MLM_USER_AGENT
# permet de le surcharger sans toucher au code.
USER_AGENT = os.environ.get("MLM_USER_AGENT") or (
    "Music-Library-Manager/0.5 "
    "(bibliotheque musicale locale ; https://github.com/PhmZ4/Music-Library-Manager)")
INTERVALLE_MB = 1.1     # limite MusicBrainz : 1 req/s
MAX_CANDIDATS = 5       # releases détaillées au maximum
CAA_PREMIERS = 2        # vérification de pochette pour les 2 premiers candidats
TIMEOUT = 30


class ErreurMB(Exception):
    """Erreur réseau/API : le matching est laissé à l'humain (D11)."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _get_json(url: str, params: dict | None = None, retries: int = 3) -> dict:
    """Requête JSON avec reprises : le backend MusicBrainz renvoie des 503
    intermittents (« server busy »), notamment sur certaines recherches."""
    for attempt in range(retries):
        try:
            r = httpx.get(url, params=params, timeout=TIMEOUT,
                          headers={"User-Agent": USER_AGENT},
                          follow_redirects=True)
        except httpx.HTTPError as e:
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise ErreurMB(f"erreur réseau : {str(e)[:120]}") from e
        if r.status_code == 200:
            return r.json()
        if r.status_code == 503 and attempt < retries - 1:
            time.sleep(2 * (attempt + 1))
            continue
        raise ErreurMB(f"HTTP {r.status_code} depuis MusicBrainz/Cover Art Archive")


def _get_bytes(url: str) -> bytes:
    try:
        r = httpx.get(url, timeout=60, headers={"User-Agent": USER_AGENT},
                      follow_redirects=True)
    except httpx.HTTPError as e:
        raise ErreurMB(f"erreur réseau (téléchargement) : {str(e)[:120]}") from e
    if r.status_code != 200:
        raise ErreurMB(f"HTTP {r.status_code} (téléchargement)")
    return r.content


def normaliser(t: str | None) -> str:
    """Normalisation de comparaison : minuscules, sans accents ni ponctuation."""
    if not t:
        return ""
    s = t.lower()
    for a, b in (("à", "a"), ("â", "a"), ("ä", "a"), ("é", "e"), ("è", "e"), ("ê", "e"),
                 ("ë", "e"), ("ï", "i"), ("î", "i"), ("ô", "o"), ("û", "u"), ("ü", "u"),
                 ("ç", "c"), ("ñ", "n"), ("œ", "oe"), ("'", ""), ("’", ""),
                 ("-", " "), ("&", "and")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9 ]+", " ", s).strip()


def _nettoyer_recherche(t: str) -> str:
    return (t or "").replace('"', "").strip()


# ----------------------------------------------------------------------
# Requête MusicBrainz
# ----------------------------------------------------------------------

def release_par_mbid(mbid: str) -> dict:
    """Chargement complet d'une release (pistes, artiste, année, genres)."""
    return _get_json(f"{MB_BASE}/release/{mbid}",
                     {"fmt": "json", "inc": "recordings+artist-credits+labels+genres"})


def rechercher_releases(artiste: str, titre: str) -> list[dict]:
    """Recherche de releases par titre + artiste. Retourne la liste (limitée).

    En cas d'échec persistant de la requête combinée (503 du backend de
    recherche), repli sur la requête titre seul : le score de confiance
    tranchera l'ambiguïté.
    """
    base = f'release:"{_nettoyer_recherche(titre)}"'
    query = base + (f' AND artist:"{_nettoyer_recherche(artiste)}"' if artiste else "")
    try:
        return _get_json(f"{MB_BASE}/release/",
                         {"query": query, "fmt": "json", "limit": 8}).get("releases", [])
    except ErreurMB:
        if not artiste:
            raise
        repli = _get_json(f"{MB_BASE}/release/",
                          {"query": base, "fmt": "json", "limit": 8}).get("releases", [])
        if not repli:
            # La requête combinée a échoué ET le repli est vide : c'est un
            # service dégradé (503 « busy »), pas l'absence réelle d'album.
            raise ErreurMB("MusicBrainz : service de recherche dégradé (503 répétés) — "
                           "réessayez dans quelques minutes")
        return repli


def _pistes_release(release: dict) -> list[dict]:
    pistes = []
    for medium in release.get("media", []) or []:
        for t in medium.get("tracks", []) or []:
            rec = t.get("recording", {}) or {}
            comp = (rec.get("composer") or {}).get("name")
            pistes.append({
                "titre": t.get("title") or rec.get("title"),
                "num": t.get("number"),
                "compositeur": comp,
                "duree_ms": rec.get("length"),
                "rec_mbid": rec.get("id"),
            })
    return pistes


def _artiste_release(release: dict) -> str | None:
    credits = release.get("artist-credit") or []
    if not credits:
        return None
    return " & ".join(c["name"] for c in credits)


def _annee_release(release: dict) -> str | None:
    date = release.get("date") or ""
    if re.match(r"^\d{4}", date):
        return date[:4]
    for label in release.get("label-info", []) or []:
        d = label.get("date") or ""
        if re.match(r"^\d{4}", d):
            return d[:4]
    return None


def _genre_release(release: dict) -> str | None:
    genres = release.get("genres") or []
    return max(genres, key=lambda g: g.get("count", 0))["name"] if genres else None


def _score(cand: dict, pistes_nos: list[dict]) -> int:
    """Score de confiance 0-100 : nb de pistes, durées totales, titres appariés."""
    n_nos, n_cand = len(pistes_nos), len(cand["pistes"])
    if not n_nos or not n_cand:
        return 0
    count_ratio = min(n_nos, n_cand) / max(n_nos, n_cand)
    d_nos = sum((p.get("duree_ms") or 0) for p in pistes_nos)
    d_cand = sum((p.get("duree_ms") or 0) for p in cand["pistes"])
    dur_ratio = (min(d_nos, d_cand) / max(d_nos, d_cand)) if (d_nos and d_cand) else 0.5
    pairs = min(n_nos, n_cand)
    sim = 0
    for i in range(pairs):
        a = normaliser(pistes_nos[i].get("titre"))
        b = normaliser(cand["pistes"][i].get("titre"))
        if a and a == b:
            sim += 1
    title_ratio = sim / pairs
    return int(round(100 * (0.35 * count_ratio + 0.40 * dur_ratio + 0.25 * title_ratio)))


def candidat_depuis_release(release: dict, pistes_nos: list[dict]) -> dict:
    """Construit la proposition normalisée d'un candidat (stockée en JSON)."""
    return {
        "mbid": release["id"],
        "titre": release.get("title"),
        "artiste": _artiste_release(release),
        "annee": _annee_release(release),
        "genre": _genre_release(release),
        "pistes": _pistes_release(release),
        "score": 0,  # calculé par l'appelant
        "pochette": False,
        "pochette_url": None,
    }


def pochette_caa(mbid: str) -> str | None:
    """URL de la pochette avant (Cover Art Archive) ou None.

    CAA redirige vers archive.org (307) ; le JSON renvoyé utilise les clés
    minuscules `front` et `image`/`thumbnails` (vérifié en conditions réelles).
    """
    try:
        data = _get_json(f"{CAA_BASE}/release/{mbid}")
    except ErreurMB:
        return None
    for img in data.get("images", []) or []:
        if not img.get("front"):
            continue
        if img.get("image"):
            return img["image"]
        thumbs = img.get("thumbnails") or {}
        if thumbs.get("1200"):
            return thumbs["1200"]
    return None


def telecharger_pochette(url: str) -> bytes:
    data = _get_bytes(url)
    # Vague 3 P4 : les téléchargements CAA sont logués.
    logs.get("caa").info("pochette téléchargée : %s (%d octets)", url[:140], len(data))
    return data


# ----------------------------------------------------------------------
# Sortie de quarantaine (cadrage §9.6)
# ----------------------------------------------------------------------

def _composant_dossier(valeur: str, repli: str) -> tuple[str, bool]:
    """Vague 2 P2.3 : assainit un composant de chemin (genre/artiste/album).

    Un composant ne doit contenir ni séparateur, ni traversée (., ..).
    Retourne (composant, ok).
    """
    v = (valeur or "").strip() or repli
    if any(ch in v for ch in ("/", "\\", "\x00")) or v in (".", ".."):
        return v, False
    return v, True


def _dossier_destination(genre: str, artiste: str, titre: str) -> tuple[str, bool]:
    """Chemin hôte de destination : Music/<Genre>/<Artiste>/<Album>.

    Vague 2 P2.3 : retourne (chemin, ok) — ok=False si un composant est
    invalide (traversée) : pas de déplacement, décision humaine (D11).
    """
    genre, ok1 = _composant_dossier(genre, "Divers")
    artiste, ok2 = _composant_dossier(artiste, "Divers")
    titre, ok3 = _composant_dossier(titre, "sans titre")
    dest = os.path.normpath(f"{db.music_host_prefix()}/{genre}/{artiste}/{titre}")
    ok = ok1 and ok2 and ok3 and dest.startswith(db.music_host_prefix() + "/")
    return dest, ok


def _remplacer_prefixe(chemins: list[str], ancien: str, nouveau: str) -> list[str]:
    prefx = ancien.rstrip("/") + "/"
    return [(nouveau + c[len(ancien):]) if c.startswith(prefx) else c for c in chemins]


def sortir_quarantaine(c, album_id: int) -> dict:
    """Déplace un album de quarantaine vers Music/<Genre>/<Artiste>/<Album>.

    Seul déplacement effectué par l'application (cadrage §9.6).
    En cas de conflit de destination : aucun déplacement, un litige 'doute'
    est créé et la décision est laissée à l'humain (D11).
    """
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        return {"erreur": "album introuvable"}
    artist = (c.execute("SELECT nom FROM artists WHERE id=?", (album["artist_id"],))
              .fetchone() if album["artist_id"] else None)
    dest, dest_ok = _dossier_destination(
        album["genre"], artist["nom"] if artist else None, album["titre"])
    if not dest_ok:
        c.execute(
            "INSERT INTO issues (type, statut, description, album_id, cree_le)"
            " VALUES ('anomalie','ouvert',?,?,?)",
            ("Quarantaine : noms de destination invalides (séparateur/traversée) — "
             f"album « {album['titre']} » non déplacé, décision humaine requise",
             album_id, _now()))
        return {"erreur": "noms de destination invalides — voir litiges"}
    src_host = album["dossier"]
    if dest == src_host:
        return {"ok": True, "infos": ["déjà à sa place, aucun déplacement"]}
    dest_c = db.container_path(dest)
    src_c = db.container_path(src_host)
    if os.path.exists(dest_c):
        c.execute(
            "INSERT INTO issues (type, statut, description, album_id, proposition, cree_le)"
            " VALUES ('anomalie','ouvert',?,?,?,?)",
            (f"Quarantaine : dossier de destination déjà occupé ({dest}) — "
             f"album « {album['titre']} » non déplacé, décision humaine requise",
             album_id, "vérifier le contenu du dossier existant", _now()))
        logs.get("quarantaine").warning(
            "sortie de quarantaine : CONFLIT — destination déjà occupée (%s), "
            "album %d non déplacé, litige créé", dest, album_id)
        return {"conflit": True, "destination": dest}
    try:
        if dest_c.startswith(src_c.rstrip("/") + "/"):
            # destination dans le dossier source (album plat) : déplacer fichier par fichier
            os.makedirs(dest_c, exist_ok=True)
            for f in sorted(os.listdir(src_c)):
                shutil.move(os.path.join(src_c, f), os.path.join(dest_c, f))
        else:
            os.makedirs(os.path.dirname(dest_c), exist_ok=True)
            shutil.move(src_c, dest_c)
    except OSError as e:
        c.execute(
            "INSERT INTO issues (type, statut, description, album_id, cree_le)"
            " VALUES ('anomalie','ouvert',?,?,?)",
            (f"Quarantaine : déplacement impossible vers {dest} ({str(e)[:120]}) — "
             f"album « {album['titre']} » non déplacé", album_id, _now()))
        return {"erreur": f"déplacement impossible : {str(e)[:120]}"}
    # Vague 3 P4 : tout déplacement disque est logué.
    logs.get("quarantaine").info("sortie de quarantaine : %s -> %s", src_host, dest)
    # Base : mise à jour des chemins
    c.execute("UPDATE albums SET dossier=? WHERE id=?", (dest, album_id))
    prefx = src_host.rstrip("/") + "/"
    # Vague 1, P1.4 : LIKE échappés (les chemins de quarantaine contiennent _)
    like_prefx = db.like_esc(prefx) + "%"
    c.execute("UPDATE tracks SET chemin=? || substr(chemin, ?) WHERE album_id=? AND chemin LIKE ? ESCAPE '\\'",
              (dest + "/", len(prefx), album_id, like_prefx))
    c.execute("UPDATE images SET chemin=? || substr(chemin, ?) WHERE album_id=? AND chemin LIKE ? ESCAPE '\\'",
              (dest + "/", len(prefx), album_id, like_prefx))
    if album["chemin_pochette"]:
        c.execute("UPDATE albums SET chemin_pochette=? || substr(chemin_pochette, ?) WHERE id=? AND chemin_pochette LIKE ? ESCAPE '\\'",
                  (dest + "/", len(prefx), album_id, like_prefx))
    # Fermer les litiges de quarantaine ouverts de l'album
    c.execute("UPDATE issues SET statut='resolu', resolu_le=?, action='ignorer' WHERE album_id=? "
              "AND type='quarantaine' AND statut='ouvert'", (_now(), album_id))
    return {"ok": True, "infos": [f"album déplacé vers {dest}"]}
