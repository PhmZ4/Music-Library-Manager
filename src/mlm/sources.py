"""Module Sources de repli — Discogs + Apple Search (vague 12).

Quand MusicBrainz ne trouve pas l'album, l'enrichissement essaie dans cet
ordre : Discogs (pistes + métadonnées album), puis Apple Search (métadonnées
d'album seulement — Apple ne fournit pas les titres de pistes).

Faits vérifiés en conditions réelles (décembre 2026) :
- Discogs exige désormais une authentification sur TOUS les endpoints
  (HTTP 401 « You must authenticate » sans jeton). Un jeton gratuit suffit
  (discogs.com/settings/developers) ; il se passe via la variable
  d'environnement DISCOGS_TOKEN. Sans jeton, Discogs est proprement ignoré.
  Limite avec jeton : 60 req/min — d'où les espacements ci-dessous.
- Apple Search (itunes.apple.com/search) est publique, sans clé :
  media=music&entity=album renvoie collectionName, artistName, releaseDate,
  primaryGenreName, artworkUrl100 (agrandissable en remplaçant 100x100 par
  600x600). Pas de titres de pistes.

Aucune écriture automatique : ces candidats passent par la même validation
humaine champ par champ que MusicBrainz (cadrage §9, D11). Le MBID n'est
JAMAIS écrit dans les tags ni dans albums.mbid pour ces sources (le champ
« mbid » des candidats de repli est préfixé « discogs: » / « apple: »).
"""
import os
import re
import time

import httpx

from . import logs

DISCOGS_BASE = "https://api.discogs.com"
APPLE_BASE = "https://itunes.apple.com"
# Agent identifié (politique MusicBrainz/Discogs) : URL GitHub du projet.
# MLM_USER_AGENT permet de le surcharger sans toucher au code.
USER_AGENT = os.environ.get("MLM_USER_AGENT") or (
    "Music-Library-Manager/1.0 "
    "(bibliotheque musicale locale ; https://github.com/PhmZ4/Music-Library-Manager)")
TIMEOUT = 30
INTERVALLE_DISCOGS = 1.2   # 60 req/min avec jeton : on respire entre les appels
MAX_CANDIDATS_DISCOGS = 3  # détails de release chargés au maximum


class ErreurSource(Exception):
    """Erreur réseau/API d'une source de repli : on passe à la source suivante."""


def jeton_discogs() -> str | None:
    """Jeton Discogs (variable d'environnement DISCOGS_TOKEN). None = absent."""
    return (os.environ.get("DISCOGS_TOKEN") or "").strip() or None


# ----------------------------------------------------------------------
# Utilitaires purs (testables sans réseau)
# ----------------------------------------------------------------------

def duree_discogs_vers_ms(duree: str | None) -> int | None:
    """« 3:45 » -> 225000 ; « 1:02:03 » -> 3723000 ; None si illisible."""
    if not duree:
        return None
    parties = str(duree).strip().split(":")
    try:
        nombres = [int(p) for p in parties]
    except ValueError:
        return None
    if not 1 <= len(nombres) <= 3 or any(n < 0 for n in nombres):
        return None
    if len(nombres) == 2:
        h, m = 0, nombres[0]
        s = nombres[1]
    elif len(nombres) == 3:
        h, m, s = nombres
    else:
        h, m, s = 0, 0, nombres[0]
    return (h * 3600 + m * 60 + s) * 1000


def _premiere_chaine(valeur):
    """L'API Discogs renvoie genre/style sous forme de LISTES de chaînes
    (ex. ["Rock"]) ; on accepte aussi une chaîne brute (défensif)."""
    if isinstance(valeur, str):
        return valeur or None
    if isinstance(valeur, (list, tuple)):
        for item in valeur:
            if isinstance(item, str) and item:
                return item
    return None


def separer_titre_discogs(titre: str) -> tuple[str | None, str | None]:
    """« Artist - Album » -> (« Artist », « Album ») ; sinon (None, titre)."""
    t = (titre or "").strip()
    if " - " in t:
        gauche, droite = t.split(" - ", 1)
        if gauche.strip() and droite.strip():
            return gauche.strip(), droite.strip()
    return None, t or None


def annee_apple(release_date: str | None) -> str | None:
    """« 2001-09-11T07:00:00Z » -> « 2001 » ; None sinon."""
    if release_date and re.match(r"^\d{4}", str(release_date)):
        return str(release_date)[:4]
    return None


def agrandir_pochette_apple(url: str | None) -> str | None:
    """artworkUrl100 -> artwork 600x600 (convention Apple)."""
    if not url:
        return None
    return url.replace("100x100bb", "600x600bb")


# ----------------------------------------------------------------------
# Discogs (nécessite DISCOGS_TOKEN)
# ----------------------------------------------------------------------

def _get_discogs(chemin: str, params: dict | None = None) -> dict:
    jeton = jeton_discogs()
    if not jeton:
        raise ErreurSource("Discogs : aucun jeton configuré (DISCOGS_TOKEN)")
    url = f"{DISCOGS_BASE}{chemin}"
    try:
        r = httpx.get(url, params=params, timeout=TIMEOUT,
                      headers={"User-Agent": USER_AGENT,
                               "Authorization": f"Discogs token={jeton}"},
                      follow_redirects=True)
    except httpx.HTTPError as e:
        raise ErreurSource(f"Discogs : erreur réseau : {str(e)[:120]}") from e
    if r.status_code == 401:
        raise ErreurSource("Discogs : jeton invalide ou expiré (401)")
    if r.status_code != 200:
        raise ErreurSource(f"Discogs : HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError as e:
        raise ErreurSource("Discogs : réponse illisible") from e


def rechercher_discogs(artiste: str, titre: str) -> list[dict]:
    """Recherche de releases (artiste + titre). Liste de références légères :
    {« id », « titre », « artiste », « annee », « genre »}."""
    requete = " ".join(p for p in (artiste, titre) if p)
    if not requete:
        return []
    data = _get_discogs("/database/search",
                        {"q": requete, "type": "release", "per_page": 10})
    resultats = []
    for r in data.get("results", []) or []:
        if r.get("type") != "release":
            continue
        a, t = separer_titre_discogs(r.get("title"))
        resultats.append({
            "id": r.get("id"),
            "titre": t,
            "artiste": a or artiste or None,
            "annee": str(r["year"]) if r.get("year") else None,
            # Format réel : genre/style sont des LISTES de chaînes.
            "genre": _premiere_chaine(r.get("genre")) or _premiere_chaine(r.get("style")),
        })
    return resultats


def details_discogs(release_id) -> dict:
    """Release complète : pistes (titre, numéro, durée ms), genres, image."""
    time.sleep(INTERVALLE_DISCOGS)
    d = _get_discogs(f"/releases/{release_id}")
    pistes = []
    for t in d.get("tracklist", []) or []:
        titre = t.get("title")
        if not titre:
            continue  # entrées « index » sans titre (pistes cachées, etc.)
        num = t.get("position")
        try:
            num = int(str(num).split(" (")[0]) if num else None
        except ValueError:
            num = None
        pistes.append({
            "titre": titre,
            "num": num,
            "compositeur": None,
            "duree_ms": duree_discogs_vers_ms(t.get("duration")),
            "rec_mbid": None,
        })
    genres = d.get("genres") or []
    styles = d.get("styles") or []
    genre = (genres[0] if genres else (styles[0] if styles else None))
    artiste = ", ".join(a.get("name") for a in (d.get("artists") or []) if a.get("name")) or None
    # Format réel vérifié (décembre 2026) : les images portent « uri »
    # (pleine résolution ~600 px) et « uri150 » (vignette) — PAS « uri120 ».
    images = d.get("images") or []
    pochette = None
    for img in images:
        if img.get("type") == "primary":
            pochette = img.get("uri") or img.get("uri150")
            break
    if not pochette and images:
        pochette = images[0].get("uri") or images[0].get("uri150")
    return {
        "id": d.get("id"),
        "titre": d.get("title"),
        "artiste": artiste,
        "annee": str(d["year"]) if d.get("year") else None,
        "genre": genre,
        "pistes": pistes,
        "pochette_url": pochette,
    }


# ----------------------------------------------------------------------
# Apple Search (publique, sans clé — métadonnées d'album seulement)
# ----------------------------------------------------------------------

def rechercher_apple(artiste: str, titre: str) -> list[dict]:
    """Recherche d'albums (entity=album). Liste : {« id », « titre »,
    « artiste », « annee », « genre », « pochette_url »} — sans pistes."""
    requete = " ".join(p for p in (titre, artiste) if p)
    if not requete:
        return []
    try:
        r = httpx.get(f"{APPLE_BASE}/search",
                      params={"term": requete, "media": "music",
                              "entity": "album", "limit": 10},
                      timeout=TIMEOUT, headers={"User-Agent": USER_AGENT},
                      follow_redirects=True)
    except httpx.HTTPError as e:
        raise ErreurSource(f"Apple : erreur réseau : {str(e)[:120]}") from e
    if r.status_code != 200:
        raise ErreurSource(f"Apple : HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError as e:
        raise ErreurSource("Apple : réponse illisible") from e
    resultats = []
    for r_ in data.get("results", []) or []:
        if r_.get("collectionType") not in (None, "Album"):
            continue
        resultats.append({
            "id": r_.get("collectionId"),
            "titre": r_.get("collectionName"),
            "artiste": r_.get("artistName"),
            "annee": annee_apple(r_.get("releaseDate")),
            "genre": r_.get("primaryGenreName"),
            "pochette_url": agrandir_pochette_apple(r_.get("artworkUrl100")),
        })
    return resultats


# ----------------------------------------------------------------------
# Construction des candidats de repli (format enrichissement.candidat_depuis_release)
# ----------------------------------------------------------------------

def candidat_depuis_discogs(details: dict, score: int) -> dict:
    """Candidat normalisé depuis les détails d'une release Discogs."""
    return {
        "mbid": f"discogs:{details.get('id')}",
        "source": "discogs",
        "titre": details.get("titre"),
        "artiste": details.get("artiste"),
        "annee": details.get("annee"),
        "genre": details.get("genre"),
        "pistes": details.get("pistes", []),
        "score": score,
        "pochette": bool(details.get("pochette_url")),
        "pochette_url": details.get("pochette_url"),
    }


def candidat_depuis_apple(resultat: dict, titre_local: str | None = None) -> dict:
    """Candidat normalisé depuis un résultat Apple Search.

    Apple ne fournit ni pistes ni durées : le score mesure la similarité
    normalisée artiste+titre avec l'album local, borné à 39 — toujours sous
    les candidats MusicBrainz/Discogs appariés, et clairement marqué
    « métadonnées d'album seulement ».
    """
    from .enrichissement import normaliser  # import local : pas de cycle
    a = normaliser(resultat.get("artiste"))
    t = normaliser(resultat.get("titre"))
    score = 0
    if t and titre_local:
        tn = normaliser(titre_local)
        if t == tn:
            score = 25
        elif t in tn or tn in t:
            score = 15
    elif t:
        score = 10
    if a:
        score += 5
    return {
        "mbid": f"apple:{resultat.get('id')}",
        "source": "apple",
        "titre": resultat.get("titre"),
        "artiste": resultat.get("artiste"),
        "annee": resultat.get("annee"),
        "genre": resultat.get("genre"),
        "pistes": [],
        "score": min(score, 39),
        "pochette": bool(resultat.get("pochette_url")),
        "pochette_url": resultat.get("pochette_url"),
    }


def source_label(source: str | None) -> str:
    """Libellé d'affichage de la provenance d'un candidat."""
    return {"musicbrainz": "MusicBrainz", "discogs": "Discogs",
            "apple": "Apple"}.get(source or "musicbrainz", "MusicBrainz")


def rechercher_repli(artiste: str, titre: str, pistes_info: list) -> list:
    """Chaîne de repli quand MusicBrainz ne trouve pas l'album :
    1) Discogs (pistes + métadonnées) — nécessite DISCOGS_TOKEN ;
    2) Apple Search (métadonnées d'album seulement) si Discogs ne rend rien.

    Retourne la liste des candidats (vide si rien). N'élève jamais : les
    erreurs par source sont journalisées et l'on passe à la source suivante.
    Les candidats portent leur « source » ; le score Discogs réutilise
    enrichissement._score (appariement pistes par position), le score Apple
    est borné à 39 (pas de pistes).
    """
    from . import enrichissement  # import local : enrichissement ne dépend pas de sources
    candidats = []
    try:
        refs = rechercher_discogs(artiste, titre)
        for ref in refs[:MAX_CANDIDATS_DISCOGS]:
            try:
                details = details_discogs(ref["id"])
            except ErreurSource:
                continue
            cand = candidat_depuis_discogs(details, 0)
            cand["score"] = enrichissement._score(cand, pistes_info)
            cand["duree_totale_ms"] = sum((p.get("duree_ms") or 0)
                                          for p in cand["pistes"])
            candidats.append(cand)
    except ErreurSource as e:
        logs.get("enrich").info("repli Discogs ignoré : %s", str(e)[:160])
    if not candidats:
        try:
            for res in rechercher_apple(artiste, titre)[:3]:
                candidats.append(candidat_depuis_apple(res, titre))
        except ErreurSource as e:
            logs.get("enrich").info("repli Apple ignoré : %s", str(e)[:160])
    return candidats