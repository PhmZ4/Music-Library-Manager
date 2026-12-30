"""Music-Library-Manager — application FastAPI.

Phase 1 : catalogue lecture seule + recherche.
Phase 3 : édition des métadonnées, pochettes, journal des écritures (D7).
Phase 4 : module ISO — extraction SACD -> DSF, quarantaine, vérification (F8).
"""
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, config, cues, db, doublons, enrichissement, formatage, iso, logs, scan, sources, tags
import json
from PIL import Image, UnidentifiedImageError
import io

app = FastAPI(title="Music-Library-Manager", version="0.8.0")
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))
templates.env.filters["duree"] = formatage.duree
templates.env.filters["intcomma"] = lambda v: f"{v:,}".replace(",", " ")
templates.env.filters["duree_album"] = formatage.duree_album  # vague 1 P0.3 : duree_album = secondes
templates.env.filters["format_audio"] = lambda v, sr, bd, dsd: formatage.format_audio(v, sr, bd, dsd)
templates.env.filters["source_label"] = sources.source_label  # vague 12 : provenance des candidats


def _db1(v) -> str:
    """LRA/LUFS en dB, virgule française : 11.23 -> '11,2'."""
    return f"{v:.1f}".replace(".", ",")


def _taille(o: float) -> str:
    if o >= 1 << 30:
        return f"{o / (1 << 30):.2f} Go".replace(".", ",")
    if o >= 1 << 20:
        return f"{o / (1 << 20):.0f} Mo"
    return f"{o / 1024:.0f} Ko"


templates.env.filters["db"] = _db1
templates.env.filters["taille"] = _taille


# Fichiers statiques (style.css — le montage manquait : les pages étaient sans
# style, corrigé avec l'accès LAN, docs/rapports/lan-access.md)
app.mount("/static",
          StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")),
          name="static")


def _next_url(valeur: str) -> str:
    """Sanitize du paramètre next (relative uniquement, pas de schéma)."""
    if valeur.startswith("/") and not valeur.startswith("//") and "\\" not in valeur:
        return valeur
    return "/"


@app.middleware("http")
async def _auth(request: Request, call_next):
    """Protège l'application quand MLM_PASSWORD est défini (accès LAN).

    Ouverts sans session : /login, /static/*, /health (healthcheck Docker,
    sans donnée). Vague 2 P2.6 : /api/admin/sante (compteurs) est protégé.
    """
    if not auth.actif():
        return await call_next(request)
    chemin = request.url.path
    if chemin == "/login" or chemin.startswith("/static") or chemin == "/health":
        return await call_next(request)
    if auth.token_valide(request.cookies.get(auth.COOKIE)):
        return await call_next(request)
    if chemin.startswith("/api/"):
        return JSONResponse({"erreur": "non authentifié"}, status_code=401)
    return RedirectResponse(f"/login?next={quote(_next_url(chemin))}", status_code=302)


@app.get("/login")
def login_page(request: Request, next: str = "/"):
    return templates.TemplateResponse(
        request, "login.html", _ctx(request, next=_next_url(next), erreur=None))


@app.post("/login")
def login_submit(request: Request, next: str = Form("/"), mot_de_passe: str = Form("")):
    cible = _next_url(next)
    # Vague 2 P2.5 : verrouillage anti brute-force (par IP, en mémoire).
    ip = request.client.host if request.client else "?"
    reste = auth.verrouille(ip)
    if reste:
        logs.get("auth").warning("login refusé (verrouillage) : ip=%s (%d s restants)", ip, reste)
        return templates.TemplateResponse(
            request, "login.html",
            _ctx(request, next=cible,
                 erreur=f"Trop d'essais — réessayez dans {reste // 60 + 1} min."),
            status_code=429)
    reussi = auth.verifier_mot_de_pass(mot_de_passe)
    auth.enregistrer_essai(ip, reussi)
    if reussi:
        logs.get("auth").info("login réussi : ip=%s", ip)
        r = RedirectResponse(cible, status_code=302)
        r.set_cookie(auth.COOKIE, auth.creer_token(), max_age=auth.DUREE_SESSION_S,
                     httponly=True, samesite="lax", path="/")
        return r
    logs.get("auth").warning("login échoué (mot de passe incorrect) : ip=%s", ip)
    return templates.TemplateResponse(
        request, "login.html", _ctx(request, next=cible, erreur="Mot de passe incorrect."),
        status_code=401)


@app.post("/logout")
def logout():
    logs.get("auth").info("déconnexion")
    r = RedirectResponse("/login", status_code=302)
    r.delete_cookie(auth.COOKIE, path="/")
    return r


CHAMPS_PISTE = ["titre", "num_piste", "num_disque", "annee", "genre", "compositeur"]
CHAMPS_ALBUM = ["titre", "artiste", "annee", "genre"]

POUCHETTE_MAX = 1000  # px (cadrage D3)
POUCHETTE_MAX_OCTETS = 30 * 1024 * 1024  # vague 2 P2.2 : plafond upload (RAM DoS)
# Vague 2 P2.2 : garde DecompressionBomb Pillow — un PNG de quelques Ko
# peut se décompresser en gigapixels et épuiser la RAM. 40 Mpx >> toute
# pochette légitime.
Image.MAX_IMAGE_PIXELS = 40_000_000


def _ctx(request, **extra):
    return {"version": "0.8", **extra}


def _q(pattern: str) -> str:
    """Filtre sécurisé pour LIKE."""
    return re.sub(r"[%_]", "", pattern)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _chemin_ok(chemin: str) -> bool:
    """Le chemin stocké (préfixe hôte) est-il dans la racine de la bibliothèque ?"""
    prefix = db.music_host_prefix()
    return chemin == prefix or chemin.startswith(prefix + "/")


def _journal(c, entite_type: str, entite_id: int, chemin: str, changements: list, source: str = "manuel"):
    """Journalise les changements (D7) : une ligne par champ par fichier."""
    for champ, ancienne, nouvelle in changements:
        c.execute(
            "INSERT INTO tag_writes (quand, entite_type, entite_id, champ, ancienne_valeur,"
            " nouvelle_valeur, source, chemin_fichier) VALUES (?,?,?,?,?,?,?,?)",
            (_now(), entite_type, entite_id, champ, ancienne, nouvelle, source, chemin),
        )


def _statut_piste(titre, num_piste, statut_actuel) -> str:
    if statut_actuel == "quarantaine":
        return "quarantaine"
    return "ok" if (titre and num_piste is not None) else "incomplet"


def _statut_album(album_row) -> str:
    if album_row["statut"] == "quarantaine":
        return "quarantaine"
    return "ok" if (album_row["titre"] and album_row["artist_id"] and album_row["annee"]) else "incomplet"


# ----------------------------------------------------------------------
# API
# ----------------------------------------------------------------------

@app.get("/api/admin/sante")
def sante():
    c = db.connect()
    data = {
        "statut": "ok",
        "pistes": c.execute("SELECT count(*) FROM tracks").fetchone()[0],
        "albums": c.execute("SELECT count(*) FROM albums").fetchone()[0],
        "litiges_ouverts": c.execute("SELECT count(*) FROM issues WHERE statut='ouvert'").fetchone()[0],
    }
    c.close()
    return JSONResponse(data)


@app.get("/health")
def health():
    """Healthcheck Docker (vague 2 P2.6) : ouvert, sans donnée, sans BDD."""
    return JSONResponse({"statut": "ok"})


# ----------------------------------------------------------------------
# Pages catalogue (phase 1)
# ----------------------------------------------------------------------

@app.get("/")
def tableau_de_bord(request: Request):
    c = db.connect()
    stats = {
        "pistes": c.execute("SELECT count(*) FROM tracks").fetchone()[0],
        "albums": c.execute("SELECT count(*) FROM albums").fetchone()[0],
        "artistes": c.execute("SELECT count(*) FROM artists").fetchone()[0],
    }
    stats["par_format"] = {r[0]: r[1] for r in c.execute(
        "SELECT format, count(*) FROM tracks GROUP BY format ORDER BY count(*) DESC")}
    stats["albums_par_statut"] = {r[0]: r[1] for r in c.execute(
        "SELECT statut, count(*) FROM albums GROUP BY statut")}
    stats["litiges_par_type"] = {r[0]: r[1] for r in c.execute(
        "SELECT type, count(*) FROM issues WHERE statut='ouvert' GROUP BY type")}
    stats["litiges_ouverts"] = sum(stats["litiges_par_type"].values())
    stats["pochettes"] = c.execute(
        "SELECT count(*) FROM albums a WHERE a.chemin_pochette IS NOT NULL").fetchone()[0]
    stats["genres"] = c.execute("SELECT count(DISTINCT genre) FROM albums WHERE genre IS NOT NULL AND genre != ''").fetchone()[0]
    stats["ecritures_tags"] = c.execute("SELECT count(*) FROM tag_writes").fetchone()[0]
    c.close()
    return templates.TemplateResponse(request, "tableau_de_bord.html", _ctx(request, s=stats))


# ----------------------------------------------------------------------
# Catalogue — vue unifiée (remplace Artistes + Recherche)
# ----------------------------------------------------------------------

PAGE_CATALOGUE = 48  # albums par page

# Tri de l'onglet Albums. « dr » est spécial : les albums non mesurés
# (dr NULL) restent en bas quel que soit le sens.
ORDRES_ALBUMS = {
    "titre": "a.titre COLLATE NOCASE",
    "artiste": "ar.nom COLLATE NOCASE",
    "annee": "a.annee COLLATE NOCASE",
    "statut": ("CASE a.statut WHEN 'quarantaine' THEN 0 WHEN 'incomplet' THEN 1"
               " WHEN 'manquant' THEN 2 ELSE 3 END"),
}

BASE_ALBUMS_SQL = """
    SELECT a.*, ar.nom AS artiste,
           (SELECT avg(t.lra) FROM tracks t WHERE t.album_id=a.id AND t.lra IS NOT NULL) AS dr,
           (SELECT count(*) FROM tracks t WHERE t.album_id=a.id AND t.lra IS NOT NULL) AS n_lra,
           i.id AS img_id
    FROM albums a
    LEFT JOIN artists ar ON ar.id = a.artist_id
    LEFT JOIN images i ON i.album_id = a.id
"""


def _catalogue_filtres_albums(q: str, genre: str, annee: str):
    """WHERE partagé entre le COUNT et le SELECT (mêmes paramètres)."""
    where, args = ["1=1"], []
    if q:
        where.append("(a.titre LIKE ? OR ar.nom LIKE ?)")
        args += [f"%{_q(q)}%"] * 2
    if genre:
        where.append("a.genre = ?")
        args.append(genre)
    if annee:
        where.append("a.annee = ?")
        args.append(annee)
    return " AND ".join(where), args


@app.get("/catalogue")
def catalogue(request: Request, tab: str = "albums", q: str = "", genre: str = "",
              annee: str = "", format: str = "", tri: str = "titre", sens: str = "",
              page: int = 1):
    """Vue unifiée du catalogue : Albums (grille + tri DR), Artistes (A-Z),
    Pistes (recherche). Remplace /artistes et /recherche (redirections)."""
    # Le filtre format ne s'applique qu'à l'onglet Pistes (un album peut
    # mélanger les formats) : on l'ignore sur les autres onglets pour ne pas
    # laisser un filtre « actif » dans l'URL sans effet.
    if tab != "pistes":
        format = ""
    c = db.connect()
    stats = {
        "pistes": c.execute("SELECT count(*) FROM tracks").fetchone()[0],
        "albums": c.execute("SELECT count(*) FROM albums").fetchone()[0],
        "artistes": c.execute("SELECT count(*) FROM artists").fetchone()[0],
    }
    genres = [r[0] for r in c.execute(
        "SELECT DISTINCT genre FROM albums WHERE genre IS NOT NULL AND genre != ''"
        " ORDER BY genre").fetchall()]
    formats = [r[0] for r in c.execute(
        "SELECT DISTINCT format FROM tracks ORDER BY format").fetchall()]
    annees = [r[0] for r in c.execute(
        "SELECT DISTINCT annee FROM albums WHERE annee IS NOT NULL AND annee != ''"
        " ORDER BY annee DESC").fetchall()]

    rows, initiales, total_albums, n_pages = [], [], 0, 1
    if tab == "artistes":
        if q:
            rows = c.execute(
                "SELECT a.id, a.nom, a.mbid, "
                "(SELECT count(*) FROM artist_aliases al WHERE al.artist_id=a.id) AS n_alias, "
                "(SELECT count(*) FROM albums ab WHERE ab.artist_id=a.id) AS n_albums "
                "FROM artists a WHERE a.nom LIKE ? ORDER BY a.nom LIMIT 500",
                (f"%{_q(q)}%",)).fetchall()
        else:
            rows = c.execute(
                "SELECT a.id, a.nom, a.mbid, "
                "(SELECT count(*) FROM artist_aliases al WHERE al.artist_id=a.id) AS n_alias, "
                "(SELECT count(*) FROM albums ab WHERE ab.artist_id=a.id) AS n_albums "
                "FROM artists a ORDER BY a.nom LIMIT 1100").fetchall()
        for r in rows:
            ini = (r["nom"][:1] or "#").upper()
            if not initiales or initiales[-1][0] != ini:
                initiales.append((ini, r["id"]))
    elif tab == "pistes":
        where, args = ["1=1"], []
        if q:
            where.append("(t.titre LIKE ? OR a.titre LIKE ? OR ar.nom LIKE ?)")
            args += [f"%{_q(q)}%"] * 3
        if genre:
            where.append("a.genre = ?")
            args.append(genre)
        if annee:
            where.append("(a.annee = ? OR t.annee = ?)")
            args += [annee, annee]
        if format:
            where.append("t.format = ?")
            args.append(format)
        rows = c.execute(f"""
            SELECT t.id AS tid, t.titre, t.duree_ms, t.format, t.sample_rate, t.bit_depth,
                   t.dsd_rate, t.statut, t.lra, a.id AS aid, a.titre AS album_titre,
                   a.annee AS album_annee, ar.id AS arid, ar.nom AS artiste
            FROM tracks t JOIN albums a ON a.id=t.album_id JOIN artists ar ON ar.id=a.artist_id
            WHERE {' AND '.join(where)}
            ORDER BY ar.nom, a.annee, a.titre, t.num_piste
            LIMIT 500""", args).fetchall()
    else:
        tab = "albums"
        where_sql, args = _catalogue_filtres_albums(q, genre, annee)
        total_albums = c.execute(
            f"SELECT count(*) FROM albums a LEFT JOIN artists ar ON ar.id=a.artist_id"
            f" WHERE {where_sql}", args).fetchone()[0]
        n_pages = max(1, (total_albums + PAGE_CATALOGUE - 1) // PAGE_CATALOGUE)
        page = max(1, min(page, n_pages))
        if tri not in ORDRES_ALBUMS and tri != "dr":
            tri = "titre"
        if sens not in ("0", "1"):
            sens = "0" if tri == "dr" else "1"
        if tri == "dr":
            order = "dr IS NULL, " + ("dr DESC" if sens == "0" else "dr ASC")
        else:
            order = ORDRES_ALBUMS[tri] + (" DESC" if sens == "0" else " ASC")
        rows = c.execute(
            BASE_ALBUMS_SQL + f" WHERE {where_sql} ORDER BY {order} LIMIT ? OFFSET ?",
            args + [PAGE_CATALOGUE, (page - 1) * PAGE_CATALOGUE]).fetchall()
    c.close()
    filtres = urlencode({k: v for k, v in
                         (("q", q), ("genre", genre), ("annee", annee), ("format", format)) if v})
    # Précalculé pour le template (Jinja n'apprécie pas `is not none` en générateur)
    dr_vus = any(r["dr"] is not None for r in rows) if tab == "albums" else False
    return templates.TemplateResponse(request, "catalogue.html", _ctx(request,
        tab=tab, rows=rows, initiales=initiales, q=q, genre=genre, annee=annee,
        format=format, tri=tri if tab == "albums" else "titre", sens=sens,
        page=page, n_pages=n_pages, total_albums=total_albums, filtres=filtres,
        dr_vus=dr_vus, genres=genres, formats=formats, annees=annees, stats=stats))


@app.get("/artistes")
def liste_artistes(q: str = ""):
    """Route legacy — la vue unifiée est /catalogue?tab=artistes."""
    return RedirectResponse(
        "/catalogue?tab=artistes" + (f"&q={quote(q)}" if q else ""), status_code=303)


@app.get("/recherche")
def recherche(q: str = "", genre: str = "", annee: str = "", format: str = ""):
    """Route legacy — la vue unifiée est /catalogue?tab=pistes."""
    extra = urlencode({k: v for k, v in
                       (("q", q), ("genre", genre), ("annee", annee), ("format", format)) if v})
    return RedirectResponse("/catalogue?tab=pistes" + (f"&{extra}" if extra else ""),
                            status_code=303)


@app.get("/artistes/{artist_id}")
def page_artiste(request: Request, artist_id: int):
    c = db.connect()
    artist = c.execute("SELECT * FROM artists WHERE id=?", (artist_id,)).fetchone()
    if not artist:
        c.close()
        return JSONResponse({"erreur": "artiste introuvable"}, status_code=404)
    alias = c.execute(
        "SELECT nom FROM artist_aliases WHERE artist_id=?", (artist_id,)).fetchall()
    albums = c.execute(
        "SELECT al.*, (SELECT count(*) FROM images i WHERE i.album_id=al.id) AS a_pochette "
        "FROM albums al WHERE al.artist_id=? ORDER BY al.annee, al.titre", (artist_id,)).fetchall()
    c.close()
    return templates.TemplateResponse(request, "artiste.html", _ctx(request, a=artist, alias=alias, albums=albums))


@app.get("/albums/{album_id}")
def page_album(request: Request, album_id: int, msg: str = ""):
    c = db.connect()
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return JSONResponse({"erreur": "album introuvable"}, status_code=404)
    artist = c.execute("SELECT * FROM artists WHERE id=?", (album["artist_id"],)).fetchone()
    tracks = c.execute(
        "SELECT * FROM tracks WHERE album_id=? ORDER BY num_disque, num_piste, titre",
        (album_id,)).fetchall()
    image = c.execute("SELECT * FROM images WHERE album_id=?", (album_id,)).fetchone()
    # DR moyen de l'album : moyenne des LRA mesurées (calcul à la volée,
    # toujours cohérent — aucune colonne à maintenir).
    dr_row = c.execute(
        "SELECT avg(lra), count(*) FROM tracks WHERE album_id=? AND lra IS NOT NULL",
        (album_id,)).fetchone()
    dr = (dr_row[0], dr_row[1]) if dr_row and dr_row[0] is not None else None
    c.close()
    return templates.TemplateResponse(request, "album.html",
                                      _ctx(request, a=album, art=artist, tracks=tracks,
                                           img=image, dr=dr, msg=msg))


@app.get("/pochettes/{image_id}")
def pochette(image_id: int):
    c = db.connect()
    row = c.execute("SELECT i.chemin FROM images i WHERE i.id=?", (image_id,)).fetchone()
    c.close()
    if not row:
        return JSONResponse({"erreur": "pochette introuvable"}, status_code=404)
    chemin = db.container_path(row["chemin"])
    root = db.music_root().rstrip("/")
    if not (chemin == root or chemin.startswith(root + "/")) or not os.path.isfile(chemin):
        return JSONResponse({"erreur": "fichier inaccessible"}, status_code=404)
    # Vague 2 P2.4 : un lien symbolique dans la bibliothèque pourrait pointer
    # dehors — on vérifie que le chemin *résolu* reste dans la racine résolue.
    real = os.path.realpath(chemin)
    if not real.startswith(os.path.realpath(root) + os.sep):
        return JSONResponse({"erreur": "fichier inaccessible"}, status_code=404)
    return FileResponse(chemin)


@app.get("/litiges")
def litiges(request: Request, type: str = "", statut: str = "ouvert", msg: str = ""):
    c = db.connect()
    # Analyse à chaque visite : rapport à jour, issues créées (idempotent, F7→F10)
    rapport = doublons.analyser(c)
    ouverts = c.execute("SELECT count(*) FROM issues WHERE statut != 'resolu'").fetchone()[0]
    resolus = c.execute("SELECT count(*) FROM issues WHERE statut = 'resolu'").fetchone()[0]
    par_type = [(r[0], r[1]) for r in c.execute(
        "SELECT type, count(*) FROM issues WHERE statut != 'resolu'"
        " GROUP BY type ORDER BY type").fetchall()]
    # Vague 7 : récapitulatif des résolutions par action (ce qui est fait).
    par_action = [(r[0] or "(sans action disque)", r[1]) for r in c.execute(
        "SELECT action, count(*) FROM issues WHERE statut='resolu'"
        " GROUP BY action ORDER BY count(*) DESC, action").fetchall()]
    where, args = [], []
    if type:
        where.append("i.type=?")
        args.append(type)
    if statut:
        where.append("i.statut=?")
        args.append(statut)
    sql = f"""
        SELECT i.*, a.titre AS album_titre, ar.nom AS artiste, t.titre AS piste_titre, t.statut AS piste_statut
        FROM issues i
        LEFT JOIN albums a ON a.id=i.album_id
        LEFT JOIN artists ar ON ar.id=a.artist_id
        LEFT JOIN tracks t ON t.id=i.track_id
        WHERE {' AND '.join(where) if where else '1=1'}
        ORDER BY i.type, i.cree_le
        LIMIT 2000"""
    rows = []
    for r in c.execute(sql, args).fetchall():
        d = dict(r)
        if r["proposition"]:
            try:
                d["prop"] = json.loads(r["proposition"])
            except json.JSONDecodeError:
                d["prop"] = None
        rows.append(d)
    types = [r[0] for r in c.execute(
        "SELECT DISTINCT type FROM issues ORDER BY type").fetchall()]
    c.close()
    jobs = doublons.dernieres_jobs()
    jobs_actifs = [j for j in jobs if j["statut"] == "en_cours"]
    return templates.TemplateResponse(request, "litiges.html", _ctx(
        request, rows=rows, type=type, statut=statut, types=types, msg=msg,
        rapport=rapport, ouverts=ouverts, resolus=resolus,
        par_type=par_type, par_action=par_action,
        corbeille=doublons.corbeille_stats(), jobs=jobs, jobs_actifs=jobs_actifs))


# ----------------------------------------------------------------------
# Phase 6 — doublons, orphelins, corbeille (F7, D6, D11)
# ----------------------------------------------------------------------

@app.post("/doublons/hash")
def page_doublons_hash():
    r = doublons.lancer_hash()
    msg = f"Job de hash lancé ({r['total']} pistes)" if r.get("ok") else f"Annulé : {r.get('erreur')}"
    return RedirectResponse("/litiges?msg=" + quote(msg), status_code=303)


@app.post("/litiges/{issue_id}/mesurer")
def page_litige_mesurer(issue_id: int):
    c = db.connect()
    issue = c.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
    if not issue or not issue["proposition"]:
        c.close()
        return RedirectResponse("/litiges?msg=" + quote("Litige sans comparaison"), status_code=303)
    prop = json.loads(issue["proposition"])
    ids = [prop["a"]["id"]] + [prop["b"]["id"]]
    c.close()
    r = doublons.lancer_mesure(ids)
    msg = (f"Mesure LRA lancée ({r['total']} pistes)" if r.get("ok")
           else f"Annulée : {r.get('erreur')}")
    return RedirectResponse("/litiges?msg=" + quote(msg), status_code=303)


@app.post("/litiges/{issue_id}/resoudre")
def page_litige_resoudre(issue_id: int, action: str = Form(...), cible: str = Form("a")):
    r = doublons.resoudre(issue_id, action, cible)
    if r.get("ok"):
        detail = " ; ".join(r["actions_disques"]) if r["actions_disques"] else "aucune action disque"
        msg = f"Litige {issue_id} résolu ({action}) — {detail}"
    else:
        msg = f"Échec : {r.get('erreur')}"
    return RedirectResponse("/litiges?msg=" + quote(msg), status_code=303)


@app.post("/corbeille/purge")
def page_corbeille_purge(confirme: str = Form(""), force: str = Form("")):
    r = doublons.purger_corbeille(confirme in ("true", "1", "on"),
                                  force in ("true", "1", "on"))
    msg = r.get("message") if r.get("ok") else f"Purge refusée : {r.get('erreur')}"
    return RedirectResponse("/corbeille?msg=" + quote(msg), status_code=303)


@app.get("/corbeille")
def page_corbeille(request: Request, msg: str = ""):
    """Vue corbeille (D11) : liste des fichiers de Music/_corbeille/ + purge.

    La purge reste refusée tant qu'un litige est ouvert (règle inchangée).
    """
    c = db.connect()
    ouverts = c.execute("SELECT count(*) FROM issues WHERE statut != 'resolu'").fetchone()[0]
    c.close()
    d = doublons.corbeille_donnees()
    return templates.TemplateResponse(request, "corbeille.html", _ctx(
        request, msg=msg, n_fichiers=d["n_fichiers"], taille=d["taille"],
        fichiers=d["fichiers"], ouverts=ouverts))


# --- API JSON (spec doc 02 §8) ---

@app.get("/api/doublons")
def api_doublons():
    c = db.connect()
    rapport = doublons.analyser(c)
    c.close()
    return rapport


@app.post("/api/doublons/analyzer")
def api_doublons_analyzer():
    return doublons.lancer_hash()


@app.post("/api/doublons/measure")
def api_doublons_measure(track_ids: list = Form([])):
    return doublons.lancer_mesure(track_ids)


@app.post("/api/doublons/dr")
def api_doublons_dr():
    return doublons.lancer_dr()


@app.post("/api/corbeille/purge")
def api_corbeille_purge(confirme: str = Form(""), force: str = Form("")):
    r = doublons.purger_corbeille(confirme in ("true", "1", "on"),
                                  force in ("true", "1", "on"))
    if not r.get("ok"):
        return JSONResponse(r, status_code=r.get("code", 500))
    return r


@app.post("/api/litiges/{issue_id}")
def api_litige_resoudre(issue_id: int, action: str = Form(...), cible: str = Form("a")):
    r = doublons.resoudre(issue_id, action, cible)
    if not r.get("ok"):
        return JSONResponse(r, status_code=r.get("code", 500))
    return r


@app.get("/api/doublons/etats")
def api_doublons_etats():
    c = db.connect()
    ouverts = c.execute("SELECT count(*) FROM issues WHERE statut != 'resolu'").fetchone()[0]
    par_type = {r[0]: r[1] for r in c.execute(
        "SELECT type, count(*) FROM issues WHERE statut != 'resolu' GROUP BY type").fetchall()}
    c.close()
    return {"ouverts": ouverts, "par_type": par_type,
            "corbeille": doublons.corbeille_stats(),
            "jobs": doublons.dernieres_jobs()}


# ----------------------------------------------------------------------
# Phase 3 — édition des métadonnées
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# Indexation (F1) — A : scan complet, B : scan rapide incrémental
# ----------------------------------------------------------------------

@app.get("/indexation")
def page_indexation(request: Request, msg: str = ""):
    c = db.connect()
    stats = {
        "pistes": c.execute("SELECT count(*) FROM tracks").fetchone()[0],
        "albums": c.execute("SELECT count(*) FROM albums").fetchone()[0],
    }
    derniere_rapide = db.setting(c, "scan_last_rapide")
    derniere_complet = db.setting(c, "scan_last_complet")
    jobs_actifs = [dict(r) for r in c.execute(
        "SELECT id, type, statut, total, fait, detail FROM jobs"
        " WHERE statut='en_cours'").fetchall()]
    c.close()
    # Vague 7 : albums mono-fichier avec cue sheet.
    # Vague 13 : détection sans blocage — dernier résultat connu servi
    # immédiatement ; si le cache a plus de 60 s, un re-walk complet se fait
    # en arrière-plan et la page l'indique.
    det = cues.detecter()
    cues_note = ""
    if time.time() - (det.get("ts") or 0) >= cues.TTL_DETECT_S:
        cues_note = ("Détection des cue sheets en cours en arrière-plan — "
                     "résultats ci-dessous : derniers connus, actualisation imminente.")
    return templates.TemplateResponse(request, "indexation.html", _ctx(request,
        stats=stats,
        racine=db.music_host_prefix(),
        msg=msg,
        jobs_actifs=jobs_actifs,
        jobs=doublons.dernieres_jobs(10),
        derniere_rapide=derniere_rapide,
        derniere_complet=derniere_complet,
        cues_eclatables=det["eclatables"],
        cues_ignores=det["ignores"],
        cues_note=cues_note,
    ))


@app.post("/indexation/cues")
def indexation_cues(request: Request):
    """Vague 7 : éclate les albums mono-fichier avec cue sheet."""
    r = cues.demarrer()
    msg = (f"Éclatement lancé ({r['total']} dossier(s)) — job de fond, "
           f"reprend là où il s'est arrêté" if r.get("ok")
           else f"Annulé : {r.get('erreur')}")
    return RedirectResponse(f"/indexation?msg={quote(msg)}", status_code=303)


@app.post("/indexation/scan")
def indexation_scan(request: Request, mode: str = Form("rapide")):
    try:
        r = scan.demarrer_scan(mode)
    except ValueError as e:
        return RedirectResponse(f"/indexation?msg={quote(str(e))}", status_code=303)
    if "erreur" in r:
        return RedirectResponse(f"/indexation?msg={quote(r['erreur'])}", status_code=303)
    label = "complet" if mode == "complet" else "rapide"
    logs.get("scan").info("scan %s lancé par l'utilisateur", label)
    return RedirectResponse(
        f"/indexation?msg={quote(f'Scan {label} lancé en arrière-plan — actualisation automatique de la page.')}",
        status_code=303)


@app.post("/indexation/dr")
def indexation_dr(request: Request):
    """Job DR global : mesure LRA/LUFS de toutes les pistes non mesurées."""
    r = doublons.lancer_dr()
    msg = (f"Mesure DR lancée ({r['total']} pistes) — job de fond, plusieurs heures "
           f"possibles, reprend là où il s'est arrêté" if r.get("ok")
           else f"Annulée : {r.get('erreur')}")
    return RedirectResponse(f"/indexation?msg={quote(msg)}", status_code=303)


@app.get("/albums/{album_id}/editer")
def page_edition_album(request: Request, album_id: int, msg: str = ""):
    c = db.connect()
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return JSONResponse({"erreur": "album introuvable"}, status_code=404)
    artist = c.execute("SELECT * FROM artists WHERE id=?", (album["artist_id"],)).fetchone()
    tracks = c.execute(
        "SELECT * FROM tracks WHERE album_id=? ORDER BY num_disque, num_piste, titre",
        (album_id,)).fetchall()
    c.close()
    return templates.TemplateResponse(
        request, "editer_album.html",
        _ctx(request, a=album, art=artist, tracks=tracks, champs_piste=CHAMPS_PISTE,
             erreur=None, infos=[], msg=msg))


@app.post("/albums/{album_id}/editer")
def editer_album(album_id: int,
                 titre: str = Form(""), artiste: str = Form(""), annee: str = Form(""),
                 genre: str = Form(""), appliquer_aux_pistes: str = Form("")):
    """Édition des métadonnées d'album : écriture dans les fichiers + base + journal.

    Le titre/année/genre (et l'artiste si modifié) sont écrits dans les tags de toutes
    les pistes de l'album, puis la ligne de l'album est mise à jour dans la base.
    """
    c = db.connect()
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return JSONResponse({"erreur": "album introuvable"}, status_code=404)
    erreurs = []
    # champs vides = conservés tels quels ; seuls les champs saisis sont écrits
    album_vals = {}
    if titre:
        album_vals["album"] = titre
    if annee:
        album_vals["annee"] = annee
    if genre:
        album_vals["genre"] = genre
    artiste_new = (artiste or "").strip() or None
    if artiste_new and artiste_new != (album["artist_id"] and c.execute(
            "SELECT nom FROM artists WHERE id=?", (album["artist_id"],)).fetchone()["nom"]):
        album_vals["artiste"] = artiste_new
        album_vals["albumartist"] = artiste_new
    try:
        # 1) Fichiers : appliquer aux tags de toutes les pistes de l'album
        n_ok = n_err = 0
        if appliquer_aux_pistes and album_vals:
            tracks = c.execute("SELECT * FROM tracks WHERE album_id=?", (album_id,)).fetchall()
            for t in tracks:
                if not _chemin_ok(t["chemin"]):
                    erreurs.append(f"chemin invalide : {t['chemin']}")
                    n_err += 1
                    continue
                try:
                    changes = tags.ecrire(db.container_path(t["chemin"]), album_vals)
                    if changes:
                        _journal(c, "piste", t["id"], t["chemin"], changes)
                    n_ok += 1
                except Exception as e:
                    erreurs.append(f"{os.path.basename(t['chemin'])} : {str(e)[:120]}")
                    n_err += 1
        # 2) Base : ligne album
        if titre and titre != album["titre"]:
            c.execute("UPDATE albums SET titre=? WHERE id=?", (titre, album_id))
        if (annee or None) != (album["annee"] or None):
            c.execute("UPDATE albums SET annee=? WHERE id=?", (annee or None, album_id))
        if (genre or None) != (album["genre"] or None):
            c.execute("UPDATE albums SET genre=? WHERE id=?", (genre or None, album_id))
        if artiste_new:
            row = c.execute("SELECT id FROM artists WHERE nom=?", (artiste_new,)).fetchone()
            new_artist_id = row["id"] if row else c.execute(
                "INSERT INTO artists (nom) VALUES (?)", (artiste_new,)).lastrowid
            if new_artist_id != album["artist_id"]:
                c.execute("UPDATE albums SET artist_id=? WHERE id=?", (new_artist_id, album_id))
        # 3) Base : statut album recalculé
        updated_album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
        c.execute("UPDATE albums SET statut=? WHERE id=?", (_statut_album(updated_album), album_id))
        # Vague 1, P1.5 : si l'écriture de fichiers a échoué, la base est
        # rétablie — elle ne doit jamais diverger des fichiers (l'utilisateur
        # corrige puis retente).
        if n_err:
            # Vague 3 P4 : les échecs d'écriture de tags sont logués
            # (fichier + erreur) — avant, ils ne vivaient que dans la réponse HTTP.
            logs.get("edition").error(
                "édition album %d : %d échec(s) d'écriture de tags — base rétablie : %s",
                album_id, n_err, " ; ".join(erreurs[:5])[:400])
            c.rollback()
            c.close()
            return RedirectResponse(
                f"/albums/{album_id}/editer?msg=" + quote(
                    f"{n_err} échec(s) d'écriture — base non mise à jour : "
                    + " ; ".join(erreurs[:3])), status_code=303)
        c.commit()
        c.close()
        # Vague 1, P0.4 : retour HTML (le POST vient d'un formulaire, pas d'un
        # client API) — le JSON brut naviguait la page vers du texte.
        msg = (f"enregistré — {n_ok} fichier(s) mis à jour dans les tags" if album_vals
               else "aucun champ d'album saisi — aucune écriture")
        return RedirectResponse(f"/albums/{album_id}/editer?msg=" + quote(msg),
                                status_code=303)
    except Exception as e:
        c.rollback()
        c.close()
        return RedirectResponse(f"/albums/{album_id}/editer?msg=" + quote(
            f"Échec : {str(e)[:200]}"), status_code=303)


@app.post("/pistes/{track_id}/editer")
def editer_piste(track_id: int,
                 titre: str = Form(""), num_piste: str = Form(""), num_disque: str = Form(""),
                 annee: str = Form(""), genre: str = Form(""), compositeur: str = Form("")):
    """Édition d'une piste : écriture du fichier + base + journal."""
    c = db.connect()
    t = c.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()
    if not t:
        c.close()
        return JSONResponse({"erreur": "piste introuvable"}, status_code=404)
    # champs vides = conservés tels quels ; seuls les champs saisis sont écrits
    valeurs = {}
    for champ in CHAMPS_PISTE:
        if locals().get(champ):
            valeurs[champ] = locals()[champ]
    try:
        if not _chemin_ok(t["chemin"]):
            return RedirectResponse(
                f"/albums/{t['album_id']}/editer?msg=" + quote("chemin invalide"),
                status_code=303)
        changes = tags.ecrire(db.container_path(t["chemin"]), valeurs)
        if changes:
            _journal(c, "piste", t["id"], t["chemin"], changes)
        # Base (uniquement les champs saisis)
        for champ, nv in valeurs.items():
            actuelle = t[champ] if t[champ] is not None else None
            if champ in ("num_piste", "num_disque"):
                if actuelle is None or int(nv) != actuelle:
                    c.execute(f"UPDATE tracks SET {champ}=? WHERE id=?", (int(nv), track_id))
            elif nv != actuelle:
                c.execute(f"UPDATE tracks SET {champ}=? WHERE id=?", (nv, track_id))
        # Statut piste
        titre_new = titre or t["titre"]
        num_new = int(num_piste) if num_piste.isdigit() else t["num_piste"]
        c.execute("UPDATE tracks SET statut=? WHERE id=?", (_statut_piste(titre_new, num_new, t["statut"]), track_id))
        # Statut album (si le titre de piste manquait)
        a = c.execute("SELECT * FROM albums WHERE id=?", (t["album_id"],)).fetchone()
        if a:
            c.execute("UPDATE albums SET statut=? WHERE id=?", (_statut_album(a), t["album_id"]))
        c.commit()
        c.close()
        # Vague 1, P0.4 : retour HTML au formulaire (303 + message en page)
        msg = (f"piste enregistrée — {len(changes)} champ(s) écrit(s) dans le fichier"
               if changes else "aucun changement sur cette piste")
        return RedirectResponse(
            f"/albums/{t['album_id']}/editer?msg=" + quote(msg), status_code=303)
    except Exception as e:
        logs.get("edition").error("édition piste %d : échec d'écriture : %s",
                                  track_id, str(e)[:200])
        c.rollback()
        c.close()
        return RedirectResponse(
            f"/albums/{t['album_id']}/editer?msg=" + quote(
                f"Échec : {str(e)[:200]}"), status_code=303)


# ----------------------------------------------------------------------
# Phase 3 — pochettes
# ----------------------------------------------------------------------

def _nommer_pochette(nom_album: str) -> str:
    """Nom de fichier d'une pochette : nom de l'album normalisé + .jpg (convention D3)."""
    nom = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", nom_album).strip().replace("  ", " ")
    return (nom or "pochette") + ".jpg"


@app.post("/albums/{album_id}/pochette")
def remplacer_pochette(album_id: int,
                       fichier: UploadFile = File(None),
                       integrer: str = Form("")):
    """Remplace la pochette externe de l'album (JPEG ~1000 px, nommée d'après l'album, D3).

    Si `integrer` est coché : la pochette est aussi intégrée dans les tags
    (block picture FLAC / frame APIC DSF-WAV) de toutes les pistes de l'album.
    """
    c = db.connect()
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return JSONResponse({"erreur": "album introuvable"}, status_code=404)
    if fichier is None:
        c.close()
        return RedirectResponse(
            f"/albums/{album_id}?msg=" + quote("aucun fichier envoyé"), status_code=303)
    # Vague 2 P2.2 : lecture bornée — une lecture sans plafond est une
    # porte d'entrée RAM (DoS).
    data = fichier.file.read(POUCHETTE_MAX_OCTETS + 1)
    if len(data) > POUCHETTE_MAX_OCTETS:
        c.close()
        return RedirectResponse(
            f"/albums/{album_id}?msg=" + quote(
                f"fichier trop volumineux (max {POUCHETTE_MAX_OCTETS // (1024 * 1024)} Mo)"),
            status_code=303)
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        c.close()
        return RedirectResponse(
            f"/albums/{album_id}?msg=" + quote("fichier image non reconnu"), status_code=303)
    # Normalisation : JPEG, max 1000 px
    if im.width > POUCHETTE_MAX or im.height > POUCHETTE_MAX:
        im.thumbnail((POUCHETTE_MAX, POUCHETTE_MAX))
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    jpeg = buf.getvalue()

    # Le fichier est écrit dans l'espace conteneur ; la base stocke le préfixe hôte
    dossier = db.container_path(album["dossier"])
    if not dossier.startswith(db.music_root().rstrip("/")) or not os.path.isdir(dossier):
        c.close()
        return RedirectResponse(
            f"/albums/{album_id}?msg=" + quote("dossier album inaccessible"), status_code=303)
    cible_host = os.path.join(album["dossier"], _nommer_pochette(album["titre"] or os.path.basename(album["dossier"])))
    cible = db.container_path(cible_host)
    try:
        with open(cible, "wb") as f:
            f.write(jpeg)
        logs.get("edition").info("pochette écrite : %s (%d px, %d octets)",
                                 cible_host, im.width, len(jpeg))
    except OSError as e:
        logs.get("edition").error("pochette %s : écriture échouée : %s",
                                  cible_host, str(e)[:150])
        c.close()
        return RedirectResponse(
            f"/albums/{album_id}?msg=" + quote(
                f"écriture échouée : {str(e)[:120]}"), status_code=303)

    # Base : remplacer l'image (l'ancienne image externe reste sur disque : pas de suppression, D11)
    old_img = c.execute("SELECT * FROM images WHERE album_id=?", (album_id,)).fetchone()
    if old_img:
        c.execute("UPDATE images SET chemin=?, largeur=?, hauteur=? WHERE id=?",
                  (cible_host, im.width, im.height, old_img["id"]))
    else:
        c.execute("INSERT INTO images (album_id, chemin, largeur, hauteur) VALUES (?,?,?,?)",
                  (album_id, cible_host, im.width, im.height))
    c.execute("UPDATE albums SET chemin_pochette=? WHERE id=?", (cible_host, album_id))
    infos = [f"pochette remplacée : {os.path.basename(cible_host)}"]

    # Intégration dans les tags des pistes
    if integrer:
        tracks = c.execute("SELECT * FROM tracks WHERE album_id=?", (album_id,)).fetchall()
        n_ok = n_err = 0
        for t in tracks:
            try:
                tags.pochette_integrer(db.container_path(t["chemin"]), jpeg, "image/jpeg")
                _journal(c, "piste", t["id"], t["chemin"], [("pochette", None, "intégrée")])
                n_ok += 1
            except Exception as e:
                infos.append(f"{os.path.basename(t['chemin'])} : intégration échouée ({str(e)[:80]})")
                n_err += 1
        infos.append(f"intégrée dans {n_ok} pistes" + (f", {n_err} échecs" if n_err else ""))
    c.commit()
    c.close()
    # Vague 1, P0.4 : retour HTML au formulaire (303 + message en page)
    return RedirectResponse(f"/albums/{album_id}?msg=" + quote(" · ".join(infos)),
                            status_code=303)


# ----------------------------------------------------------------------
# Phase 3 — journal des écritures (D7)
# ----------------------------------------------------------------------

@app.get("/journal")
def journal(request: Request, source: str = "", entite_type: str = "", q: str = "", limit: int = 300):
    c = db.connect()
    where, args = ["1=1"], []
    if source:
        where.append("tw.source=?")
        args.append(source)
    if entite_type:
        where.append("tw.entite_type=?")
        args.append(entite_type)
    if q:
        where.append("(tw.champ LIKE ? OR tw.ancienne_valeur LIKE ? OR tw.nouvelle_valeur LIKE ? OR tw.chemin_fichier LIKE ?)")
        args += [f"%{_q(q)}%"] * 4
    sql = f"""
        SELECT tw.*, a.titre AS album_titre, t.titre AS piste_titre, t.album_id AS t_album_id
        FROM tag_writes tw
        LEFT JOIN albums a ON a.id = tw.entite_id AND tw.entite_type='album'
        LEFT JOIN tracks t ON t.id = tw.entite_id AND tw.entite_type='piste'
        WHERE {' AND '.join(where)}
        ORDER BY tw.id DESC
        LIMIT ?"""
    rows = c.execute(sql, args + [max(1, min(limit, 2000))]).fetchall()
    total = c.execute(f"SELECT count(*) FROM tag_writes tw WHERE {' AND '.join(where)}", args).fetchone()[0]
    c.close()
    return templates.TemplateResponse(request, "journal.html",
                                      _ctx(request, rows=rows, source=source, entite_type=entite_type, q=q, total=total))


@app.post("/journal/annuler/{entry_id}")
def annuler_ecriture(entry_id: int):
    """Rétablit la valeur précédente d'une écriture journalisée.

    L'annulation elle-même est journalisée (source 'manuel') : l'historique est complet.
    """
    c = db.connect()
    entry = c.execute("SELECT * FROM tag_writes WHERE id=?", (entry_id,)).fetchone()
    if not entry:
        c.close()
        return JSONResponse({"erreur": "écriture introuvable"}, status_code=404)
    if entry["champ"] == "pochette":
        c.close()
        return JSONResponse({"erreur": "annulation non supportée pour l'intégration de pochette (réintégrez l'ancienne pochette)"}, status_code=400)
    try:
        if not _chemin_ok(entry["chemin_fichier"]):
            c.close()
            return JSONResponse({"erreur": "chemin invalide"}, status_code=400)
        champ = entry["champ"]
        if champ in CHAMPS_PISTE:
            values = {champ: entry["ancienne_valeur"]}
            changes = tags.ecrire(db.container_path(entry["chemin_fichier"]), values)
        else:
            c.close()
            return JSONResponse({"erreur": f"champ non annulable : {champ}"}, status_code=400)
        _journal(c, "piste", entry["entite_id"], entry["chemin_fichier"], changes, source="manuel")
        # Base
        if changes:
            if champ == "titre":
                c.execute("UPDATE tracks SET titre=? WHERE id=?", (entry["ancienne_valeur"], entry["entite_id"]))
            elif champ in ("annee", "genre", "compositeur"):
                c.execute(f"UPDATE tracks SET {champ}=? WHERE id=?", (entry["ancienne_valeur"], entry["entite_id"]))
            elif champ in ("num_piste", "num_disque"):
                v = int(entry["ancienne_valeur"]) if entry["ancienne_valeur"] else None
                c.execute(f"UPDATE tracks SET {champ}=? WHERE id=?", (v, entry["entite_id"]))
        t = c.execute("SELECT * FROM tracks WHERE id=?", (entry["entite_id"],)).fetchone()
        if t:
            c.execute("UPDATE tracks SET statut=? WHERE id=?",
                      (_statut_piste(t["titre"], t["num_piste"], t["statut"]), t["id"]))
        c.commit()
        c.close()
        return JSONResponse({"ok": True, "infos": [f"rétabli : {champ} -> {entry['ancienne_valeur'] or '(supprimé)'}"]})
    except Exception as e:
        c.rollback()
        c.close()
        return JSONResponse({"erreur": f"erreur : {str(e)[:200]}"}, status_code=500)


# ----------------------------------------------------------------------
# Phase 4 — module ISO (F8)
# ----------------------------------------------------------------------

@app.get("/iso")
def page_iso(request: Request):
    c = db.connect()
    iso.assurer_dossiers()
    rows_iso = c.execute("SELECT * FROM iso_files ORDER BY chemin").fetchall()
    isos = []
    for r in rows_iso:
        chemin_c = db.container_path(r["chemin"])
        existe = os.path.isfile(chemin_c)
        taille = os.path.getsize(chemin_c) if existe else r["taille"]
        job = c.execute(
            "SELECT statut, detail, pistes_ecrites FROM iso_jobs WHERE iso_id=? "
            "ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
        isos.append({**dict(r), "taille_actuelle": taille, "existe": existe,
                     "job": dict(job) if job else None})
    jobs = c.execute(
        "SELECT j.*, f.chemin AS iso_chemin FROM iso_jobs j "
        "JOIN iso_files f ON f.id=j.iso_id ORDER BY j.id DESC LIMIT 30").fetchall()
    keep_iso = iso._setting(c, "keep_iso") == "1"
    libre = iso.espace_libre()
    rescan = iso.rescan_besoin(c)
    c.close()
    return templates.TemplateResponse(request, "iso.html", _ctx(
        request, isos=isos, jobs=jobs, keep_iso=keep_iso, libre=libre, rescan=rescan))


@app.post("/iso/demarrer")
def iso_demarrer(chemin: str = Form(...)):
    c = db.connect()
    try:
        res = iso.demarrer_extraction(c, chemin)
        c.close()
        if "erreur" in res:
            return JSONResponse({"erreur": res["erreur"]}, status_code=400)
        return JSONResponse(res)
    except Exception as e:
        c.close()
        return JSONResponse({"erreur": f"erreur : {str(e)[:200]}"}, status_code=500)


@app.post("/iso/jobs/{job_id}/valider")
def iso_valider(job_id: int, action: str = Form(...)):
    return JSONResponse(iso.valider_doute(job_id, action))


@app.post("/iso/param")
def iso_param(keep_iso: str = Form(None), rescan_ack: str = Form(None)):
    c = db.connect()
    try:
        infos = []
        if keep_iso is not None:
            c.execute("INSERT INTO settings (cle, valeur) VALUES ('keep_iso', ?)"
                      " ON CONFLICT(cle) DO UPDATE SET valeur=excluded.valeur",
                      ("1" if keep_iso else "0"))
            infos.append("paramètre « conserver les ISO » " + ("activé" if keep_iso else "désactivé"))
        if rescan_ack:
            from .iso import _now
            c.execute("INSERT INTO settings (cle, valeur) VALUES ('rescan_ack', ?)"
                      " ON CONFLICT(cle) DO UPDATE SET valeur=excluded.valeur", (_now(),))
            infos.append("rescan LMS accusé")
        c.commit()
        c.close()
        return JSONResponse({"ok": True, "infos": infos})
    except Exception as e:
        c.close()
        return JSONResponse({"erreur": f"erreur : {str(e)[:200]}"}, status_code=500)


@app.get("/api/iso/etats")
def iso_etats():
    c = db.connect()
    jobs = c.execute(
        "SELECT j.id, j.statut, j.detail, j.pistes_ecrites, f.chemin AS iso_chemin "
        "FROM iso_jobs j JOIN iso_files f ON f.id=j.iso_id ORDER BY j.id DESC LIMIT 30").fetchall()
    isos = c.execute(
        "SELECT i.id, i.chemin, i.statut, i.in_depot FROM iso_files i ORDER BY i.chemin").fetchall()
    rescan = iso.rescan_besoin(c)
    libre = iso.espace_libre()
    c.close()
    return JSONResponse({
        "jobs": [dict(j) for j in jobs],
        "isos": [dict(i) for i in isos],
        "rescan_besoin": rescan,
        "espace_libre": libre,
    })


# ----------------------------------------------------------------------
# Phase 5 — enrichissement MusicBrainz (F9, D1–D3, D11)
# ----------------------------------------------------------------------

CHAMPS_ENRICH = ["artiste", "album", "annee", "genre", "pistes", "compositeur", "pochette"]


def _nom_artistes_dossier(dossier: str) -> str:
    """Artiste de repli depuis la structure Music/Genre/Artiste/Album."""
    parts = [p for p in (dossier or "").split("/") if p]
    return parts[-2] if len(parts) >= 2 else (parts[-1] if parts else "")


@app.get("/enrichissement")
def enrich_liste(request: Request, filtres: str = "", msg: str = ""):
    c = db.connect()
    elig = ("(a.statut IN ('incomplet','quarantaine') OR a.chemin_pochette IS NULL)")
    args = []
    if filtres == "exclus":
        where = "a.enrich_exclu=1"
    else:
        # Les albums « laissés tels quels » ne figurent que dans le filtre Exclus.
        where = elig + " AND a.enrich_exclu=0"
        if filtres == "candidats":
            where += " AND ec.id IS NOT NULL"
        elif filtres == "sans":
            where += " AND ec.id IS NULL"
    rows = c.execute(f"""
        SELECT a.*, ar.nom AS artiste, ec.id AS cand_id, ec.mbid AS cand_mbid,
               ec.score AS cand_score, ec.cree_le AS cand_cree
        FROM albums a
        LEFT JOIN artists ar ON ar.id=a.artist_id
        LEFT JOIN enrich_candidates ec ON ec.album_id=a.id AND ec.statut='en_attente'
        WHERE {where}
        ORDER BY (a.statut='quarantaine') DESC, a.statut, ar.nom, a.titre
        LIMIT 500""", args).fetchall()
    def _compte(extra: str) -> int:
        return c.execute("SELECT count(*) FROM albums a LEFT JOIN enrich_candidates ec"
                         " ON ec.album_id=a.id AND ec.statut='en_attente' WHERE"
                         f" {elig} AND a.enrich_exclu=0{extra}").fetchone()[0]
    stats = {
        "sans": _compte(" AND ec.id IS NULL"),
        "candidats": _compte(" AND ec.id IS NOT NULL"),
        "exclus": c.execute("SELECT count(*) FROM albums WHERE enrich_exclu=1").fetchone()[0],
    }
    c.close()
    return templates.TemplateResponse(
        request, "enrichissement.html",
        _ctx(request, rows=rows, filtres=filtres, s=stats, msg=msg))


def _candidates_api(album, pistes) -> list:
    """Recherche de candidats : MusicBrainz d'abord, puis sources de repli
    (Discogs si DISCOGS_TOKEN configuré, Apple en complément) quand MB ne
    trouve pas l'album. Chaque candidat porte sa « source » ; le MBID n'est
    écrit ni dans les tags ni dans albums.mbid que pour les candidats
    MusicBrainz (validation D11 inchangée : tout reste validé par un humain).
    """
    titre = album["titre"] or os.path.basename(album["dossier"])
    artiste = None
    if album["artist_id"]:
        c = db.connect()
        row = c.execute("SELECT nom FROM artists WHERE id=?", (album["artist_id"],)).fetchone()
        c.close()
        artiste = row["nom"] if row else None
    if not artiste:
        artiste = _nom_artistes_dossier(album["dossier"]) or None
    pistes_info = [{"titre": t["titre"], "duree_ms": t["duree_ms"]} for t in pistes]
    candidats = []
    releases_detaillées = []
    if album["mbid"]:
        # MBID connu : recherche directe (D1 — re-matching fiable)
        releases_detaillées.append(enrichissement.release_par_mbid(album["mbid"]))
    else:
        hits = enrichissement.rechercher_releases(artiste or "", titre)
        # Les résultats de recherche sont partiels (pas de media/tracks) :
        # chargement complet de chaque release candidate, dans la limite de débit.
        for ref in hits[:enrichissement.MAX_CANDIDATS]:
            time.sleep(enrichissement.INTERVALLE_MB)
            try:
                releases_detaillées.append(enrichissement.release_par_mbid(ref["id"]))
            except enrichissement.ErreurMB:
                continue
    for rel in releases_detaillées:
        cand = enrichissement.candidat_depuis_release(rel, pistes_info)
        cand["source"] = "musicbrainz"
        cand["score"] = enrichissement._score(cand, pistes_info)
        # durée totale du candidat (affichage, précalculée Python — Jinja ne
        # permet pas l'accumulation fiable dans une boucle)
        cand["duree_totale_ms"] = sum((p.get("duree_ms") or 0) for p in cand["pistes"])
        candidats.append(cand)
    # --- Sources de repli (vague 12) : seulement si MB n'a rien trouvé ---
    if not candidats and not album["mbid"]:
        candidats = sources.rechercher_repli(artiste or "", titre, pistes_info)
    candidats.sort(key=lambda x: x["score"], reverse=True)
    # Pochette disponible ? (les 2 meilleurs candidats MusicBrainz seulement —
    # les candidats de repli portent déjà leur propre pochette)
    for cand in [c for c in candidats if c.get("source") == "musicbrainz"][:enrichissement.CAA_PREMIERS]:
        time.sleep(enrichissement.INTERVALLE_MB)
        url = enrichissement.pochette_caa(cand["mbid"])
        cand["pochette"] = url is not None
        cand["pochette_url"] = url
    return candidats


@app.post("/enrichissement/{album_id}/rechercher")
def enrich_rechercher(album_id: int):
    """Recherche MusicBrainz depuis le formulaire (HTML, pas d'API) :
    redirige vers la comparaison en succès, vers la liste avec message sinon."""
    c = db.connect()
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return RedirectResponse("/enrichissement?msg=" + quote("Album introuvable"),
                                status_code=303)
    pistes = c.execute(
        "SELECT * FROM tracks WHERE album_id=? ORDER BY num_disque, num_piste, titre",
        (album_id,)).fetchall()
    try:
        candidats = _candidates_api(album, pistes)
    except enrichissement.ErreurMB as e:
        c.close()
        return RedirectResponse(
            "/enrichissement?msg=" + quote(
                f"MusicBrainz indisponible ({str(e)[:80]}) — réessayez plus tard"),
            status_code=303)
    if not candidats:
        c.close()
        return RedirectResponse(
            "/enrichissement?msg=" + quote(
                "Aucun candidat trouvé sur MusicBrainz, Discogs ni Apple — "
                "album laissé tel quel (D11)"),
            status_code=303)
    # Candidats précédents : passés en 'obsolete' (pas de suppression, D11)
    c.execute("UPDATE enrich_candidates SET statut='obsolete' WHERE album_id=? AND statut='en_attente'",
              (album_id,))
    for cand in candidats:
        c.execute(
            "INSERT INTO enrich_candidates (album_id, mbid, score, proposition, statut, cree_le)"
            " VALUES (?,?,?,?,?,?)",
            (album_id, cand["mbid"], cand["score"], json.dumps(cand, ensure_ascii=False),
             "en_attente", _now()))
    c.commit()
    c.close()
    return RedirectResponse(f"/enrichissement/album/{album_id}", status_code=303)


@app.get("/enrichissement/album/{album_id}")
def enrich_album(request: Request, album_id: int, msg: str = ""):
    c = db.connect()
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return JSONResponse({"erreur": "album introuvable"}, status_code=404)
    artist = (c.execute("SELECT * FROM artists WHERE id=?", (album["artist_id"],)).fetchone()
              if album["artist_id"] else None)
    tracks = c.execute(
        "SELECT * FROM tracks WHERE album_id=? ORDER BY num_disque, num_piste, titre",
        (album_id,)).fetchall()
    cands = c.execute(
        "SELECT * FROM enrich_candidates WHERE album_id=? AND statut='en_attente' ORDER BY score DESC",
        (album_id,)).fetchall()
    c.close()
    data = []
    for cr in cands:
        d = json.loads(cr["proposition"])
        data.append({**{k: cr[k] for k in ("id", "mbid", "score", "cree_le")}, **d})
    return templates.TemplateResponse(
        request, "enrichissement_album.html",
        _ctx(request, a=album, art=artist, tracks=tracks, candidats=data,
             champs=CHAMPS_ENRICH, msg=msg,
             pochette_url=(data[0]["pochette_url"] if data else None)))


def _demande_rescan(c):
    c.execute("INSERT INTO settings (cle, valeur) VALUES ('rescan_demande', ?)"
              " ON CONFLICT(cle) DO UPDATE SET valeur=excluded.valeur", (_now(),))


@app.post("/enrichissement/album/{album_id}/valider")
def enrich_valider(album_id: int, candidat_id: int = Form(...), champs: list = Form([])):
    """Validation humaine d'un candidat : écriture des champs cochés (D2/D7),
    MBID dans les tags (D1), pochette CAA (D3), sortie de quarantaine (§9.6)."""
    champs = set(champs) & set(CHAMPS_ENRICH)
    if not champs:
        return RedirectResponse(
            f"/enrichissement/album/{album_id}?msg=" + quote(
                "Aucun champ coché — aucune écriture"), status_code=303)
    c = db.connect()
    album = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return RedirectResponse("/enrichissement?msg=" + quote("Album introuvable"),
                                status_code=303)
    cand_row = c.execute(
        "SELECT * FROM enrich_candidates WHERE id=? AND album_id=? AND statut='en_attente'",
        (candidat_id, album_id)).fetchone()
    if not cand_row:
        c.close()
        return RedirectResponse("/enrichissement?msg=" + quote(
            "Candidat introuvable (déjà validé ou rejeté ?)"), status_code=303)
    cand = json.loads(cand_row["proposition"])
    tracks = c.execute(
        "SELECT * FROM tracks WHERE album_id=? ORDER BY num_disque, num_piste, titre",
        (album_id,)).fetchall()
    infos, erreurs = [], []
    try:
        # --- 1) écritures fichiers : champs d'album (toutes les pistes) ---
        vals_album = {}
        if "artiste" in champs and cand.get("artiste"):
            vals_album["artiste"] = cand["artiste"]
            vals_album["albumartist"] = cand["artiste"]
        if "album" in champs and cand.get("titre"):
            vals_album["album"] = cand["titre"]
        if "annee" in champs and cand.get("annee"):
            vals_album["annee"] = cand["annee"]
        if "genre" in champs and cand.get("genre"):
            vals_album["genre"] = cand["genre"]
        cand_pistes = cand.get("pistes", [])
        for i, t in enumerate(tracks):
            if not _chemin_ok(t["chemin"]):
                erreurs.append(f"chemin invalide : {t['chemin']}")
                continue
            chemin_c = db.container_path(t["chemin"])
            try:
                # 1a) champs d'album
                if vals_album:
                    changes = tags.ecrire(chemin_c, vals_album)
                    if changes:
                        _journal(c, "piste", t["id"], t["chemin"], changes, source=cand.get("source", "musicbrainz"))
                # 1b) champs de piste (appariement par position)
                vals = {}
                cp = cand_pistes[i] if i < len(cand_pistes) else None
                if cp:
                    if "pistes" in champs:
                        if cp.get("titre"):
                            vals["titre"] = cp["titre"]
                        if cp.get("num"):
                            vals["num_piste"] = str(cp["num"])
                    if "compositeur" in champs and cp.get("compositeur"):
                        vals["compositeur"] = cp["compositeur"]
                if vals:
                    changes = tags.ecrire(chemin_c, vals)
                    if changes:
                        _journal(c, "piste", t["id"], t["chemin"], changes, source=cand.get("source", "musicbrainz"))
                # 1c) MBID (D1) : l'album id est toujours écrit à la validation ;
                # le track id seulement si les pistes ont été validées (le
                # pairing par position est alors accepté par l'utilisateur).
                # Vague 12 : réservé aux candidats MusicBrainz — les identifiants
                # Discogs/Apple ne sont jamais écrits dans les tags.
                if cand.get("source", "musicbrainz") == "musicbrainz":
                    changes = tags.ecrire_mbid(
                        chemin_c, mbid_album=cand["mbid"],
                        mbid_piste=(cp.get("rec_mbid")
                                    if (cp and "pistes" in champs) else None))
                    if changes:
                        _journal(c, "piste", t["id"], t["chemin"], changes,
                                 source=cand.get("source", "musicbrainz"))
            except Exception as e:
                erreurs.append(f"{os.path.basename(t['chemin'])} : {str(e)[:120]}")
        # --- 2) base ---
        if "artiste" in champs and cand.get("artiste") and cand["artiste"] != (
                (c.execute("SELECT nom FROM artists WHERE id=?", (album["artist_id"],))
                 .fetchone()["nom"] if album["artist_id"] else None)):
            row = c.execute("SELECT id FROM artists WHERE nom=?", (cand["artiste"],)).fetchone()
            new_id = row["id"] if row else c.execute(
                "INSERT INTO artists (nom) VALUES (?)", (cand["artiste"],)).lastrowid
            c.execute("UPDATE albums SET artist_id=? WHERE id=?", (new_id, album_id))
            infos.append(f"artiste : {cand['artiste']}")
        if "album" in champs and cand.get("titre") and cand["titre"] != album["titre"]:
            c.execute("UPDATE albums SET titre=? WHERE id=?", (cand["titre"], album_id))
            infos.append(f"titre : {cand['titre']}")
        if "annee" in champs and cand.get("annee") and cand["annee"] != album["annee"]:
            c.execute("UPDATE albums SET annee=? WHERE id=?", (cand["annee"], album_id))
        if "genre" in champs and cand.get("genre") and cand["genre"] != album["genre"]:
            c.execute("UPDATE albums SET genre=? WHERE id=?", (cand["genre"], album_id))
        # Vague 12 : albums.mbid n'est mis à jour que pour les candidats
        # MusicBrainz (un id Discogs/Apple casserait le re-matching D1).
        if cand.get("source", "musicbrainz") == "musicbrainz":
            c.execute("UPDATE albums SET mbid=? WHERE id=?", (cand["mbid"], album_id))
        for i, t in enumerate(tracks):
            cp = cand_pistes[i] if i < len(cand_pistes) else None
            sets, args2 = [], []
            if cp:
                if "pistes" in champs and cp.get("titre") and cp["titre"] != t["titre"]:
                    sets.append("titre=?"); args2.append(cp["titre"])
                if "pistes" in champs and cp.get("num") and (
                        t["num_piste"] is None or int(cp["num"]) != t["num_piste"]):
                    sets.append("num_piste=?"); args2.append(int(cp["num"]))
                if "compositeur" in champs and cp.get("compositeur") and cp["compositeur"] != t["compositeur"]:
                    sets.append("compositeur=?"); args2.append(cp["compositeur"])
            if "annee" in champs and cand.get("annee") and cand["annee"] != t["annee"]:
                sets.append("annee=?"); args2.append(cand["annee"])
            if sets:
                c.execute(f"UPDATE tracks SET {', '.join(sets)} WHERE id=?",
                          args2 + [t["id"]])
        if len(cand_pistes) > len(tracks):
            infos.append(f"{len(cand_pistes) - len(tracks)} piste(s) du candidat sans fichier "
                         f"correspondant — ignorées (aucun fichier n'est créé)")
        # --- 3) pochette (D3) ---
        if "pochette" in champs and cand.get("pochette_url"):
            try:
                data = enrichissement.telecharger_pochette(cand["pochette_url"])
                im = Image.open(io.BytesIO(data))
                im.load()
                if im.width > POUCHETTE_MAX or im.height > POUCHETTE_MAX:
                    im.thumbnail((POUCHETTE_MAX, POUCHETTE_MAX))
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=90)
                titre_actuel = (c.execute("SELECT titre FROM albums WHERE id=?", (album_id,))
                                .fetchone()["titre"] or os.path.basename(album["dossier"]))
                dossier = db.container_path(album["dossier"])
                if not dossier.startswith(db.music_root().rstrip("/")) or not os.path.isdir(dossier):
                    erreurs.append("dossier album inaccessible pour la pochette")
                else:
                    cible_host = os.path.join(album["dossier"], _nommer_pochette(titre_actuel))
                    with open(db.container_path(cible_host), "wb") as f:
                        f.write(buf.getvalue())
                    old = c.execute("SELECT * FROM images WHERE album_id=?", (album_id,)).fetchone()
                    if old:
                        c.execute("UPDATE images SET chemin=?, largeur=?, hauteur=? WHERE id=?",
                                  (cible_host, im.width, im.height, old["id"]))
                    else:
                        c.execute("INSERT INTO images (album_id, chemin, largeur, hauteur)"
                                  " VALUES (?,?,?,?)", (album_id, cible_host, im.width, im.height))
                    c.execute("UPDATE albums SET chemin_pochette=? WHERE id=?",
                              (cible_host, album_id))
                    _src_poch = cand.get("source", "musicbrainz")
                    _label_poch = sources.source_label(_src_poch)
                    _journal(c, "album", album_id, cible_host,
                             [("pochette", None, f"téléchargée ({_label_poch})")],
                             source=_src_poch)
                    infos.append(f"pochette téléchargée ({_label_poch}) : "
                                 f"{os.path.basename(cible_host)}")
            except Exception as e:
                erreurs.append(f"pochette : {str(e)[:120]}")
        # --- 4) statuts + sortie de quarantaine (§9.6) ---
        was_quarantaine = album["statut"] == "quarantaine"
        for t in tracks:
            t2 = c.execute("SELECT * FROM tracks WHERE id=?", (t["id"],)).fetchone()
            c.execute("UPDATE tracks SET statut=? WHERE id=?",
                      (_statut_piste(t2["titre"], t2["num_piste"], t2["statut"]), t["id"]))
        a2 = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
        if was_quarantaine:
            ar2 = (c.execute("SELECT nom FROM artists WHERE id=?", (a2["artist_id"],)).fetchone()
                   if a2["artist_id"] else None)
            if a2["titre"] and ar2 and a2["annee"]:
                res = enrichissement.sortir_quarantaine(c, album_id)
                if res.get("ok"):
                    infos += res.get("infos", [])
                    c.execute("UPDATE albums SET statut='ok' WHERE id=?", (album_id,))
                    # Vague 1, P1.6 : lever la quarantaine = RECALCULER chaque
                    # statut (une piste sans titre/n° reste 'incomplet') —
                    # l'ancienne écriture forçait 'ok' sur toutes les pistes.
                    for t in tracks:
                        t3 = c.execute(
                            "SELECT titre, num_piste FROM tracks WHERE id=?",
                            (t["id"],)).fetchone()
                        c.execute("UPDATE tracks SET statut=? WHERE id=?",
                                  (_statut_piste(t3["titre"], t3["num_piste"], "ok"),
                                   t["id"]))
                elif res.get("conflit"):
                    erreurs.append(f"conflit de destination ({res['destination']}) — "
                                   f"album non déplacé, litige créé (reste en quarantaine)")
                else:
                    erreurs.append(res.get("erreur", "déplacement impossible"))
            else:
                erreurs.append("champs encore incomplets (titre/artiste/année) — "
                               "l'album reste en quarantaine")
            a2 = c.execute("SELECT * FROM albums WHERE id=?", (album_id,)).fetchone()
        # statut album final : les albums non quarantaine sont recalculés normalement ;
        # les quarantaines conservent leur statut (déplacé -> ok, sinon quarantaine)
        if not was_quarantaine or a2["statut"] == "quarantaine":
            if not was_quarantaine:
                c.execute("UPDATE albums SET statut=? WHERE id=?",
                          (_statut_album(a2), album_id))
        # --- 5) clôture (un candidat 'valide' par album : le précédent, s'il
        # existe — re-enrichissement — passe en 'obsolete', jamais supprimé, D11)
        c.execute("UPDATE enrich_candidates SET statut='obsolete' WHERE album_id=? AND statut='valide'",
                  (album_id,))
        c.execute("UPDATE enrich_candidates SET statut='valide' WHERE id=?", (candidat_id,))
        _demande_rescan(c)
        if erreurs:
            logs.get("enrich").warning(
                "validation album %d : %d erreur(s) : %s",
                album_id, len(erreurs), " ; ".join(erreurs[:5])[:400])
        c.commit()
        c.close()
        msg = " · ".join(infos) + (f" — {len(erreurs)} erreur(s)" if erreurs else "")
        return RedirectResponse(
            f"/enrichissement/album/{album_id}?msg=" + quote(msg), status_code=303)
    except Exception as e:
        c.rollback()
        c.close()
        return RedirectResponse(
            f"/enrichissement/album/{album_id}?msg=" + quote(
                f"Échec de la validation : {str(e)[:120]}"), status_code=303)



@app.post("/enrichissement/album/{album_id}/rejeter")
def enrich_rejeter(album_id: int):
    c = db.connect()
    n = c.execute(
        "UPDATE enrich_candidates SET statut='rejete' WHERE album_id=? AND statut='en_attente'",
        (album_id,)).rowcount
    c.commit()
    c.close()
    return RedirectResponse(
        f"/enrichissement/album/{album_id}?msg=" + quote(f"{n} candidat(s) rejeté(s)"),
        status_code=303)


@app.post("/enrichissement/{album_id}/exclure")
def enrich_exclure(album_id: int):
    """« Laisser cet album tel quel » : flag enrich_exclu=1. Aucune écriture
    sur les fichiers ni sur les métadonnées — l'album sort de la liste
    d'enrichissement, réversible via le filtre « Exclus »."""
    c = db.connect()
    album = c.execute("SELECT titre FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return RedirectResponse("/enrichissement?msg=" + quote("Album introuvable"),
                                status_code=303)
    c.execute("UPDATE albums SET enrich_exclu=1 WHERE id=?", (album_id,))
    c.commit()
    c.close()
    return RedirectResponse(
        "/enrichissement?msg=" + quote(
            f"« {album['titre']} » laissé tel quel — exclu de la liste "
            "(aucune écriture, réversible depuis le filtre « Exclus »)"),
        status_code=303)


@app.post("/enrichissement/{album_id}/inclure")
def enrich_inclure(album_id: int):
    """Ré-inclure un album préalablement exclu de la liste d'enrichissement."""
    c = db.connect()
    album = c.execute("SELECT titre FROM albums WHERE id=?", (album_id,)).fetchone()
    if not album:
        c.close()
        return RedirectResponse("/enrichissement?msg=" + quote("Album introuvable"),
                                status_code=303)
    c.execute("UPDATE albums SET enrich_exclu=0 WHERE id=?", (album_id,))
    c.commit()
    c.close()
    return RedirectResponse(
        "/enrichissement?msg=" + quote(
            f"« {album['titre']} » ré-inclu dans la liste d'enrichissement"),
        status_code=303)


@app.get("/api/enrichissement/etats")
def enrich_etats():
    c = db.connect()
    stats = {
        "sans_candidat": c.execute(
            "SELECT count(*) FROM albums a LEFT JOIN enrich_candidates ec"
            " ON ec.album_id=a.id AND ec.statut='en_attente' WHERE"
            " (a.statut IN ('incomplet','quarantaine') OR a.chemin_pochette IS NULL)"
            " AND a.enrich_exclu=0 AND ec.id IS NULL").fetchone()[0],
        "avec_candidat": c.execute(
            "SELECT count(*) FROM albums a LEFT JOIN enrich_candidates ec"
            " ON ec.album_id=a.id AND ec.statut='en_attente' WHERE"
            " (a.statut IN ('incomplet','quarantaine') OR a.chemin_pochette IS NULL)"
            " AND a.enrich_exclu=0 AND ec.id IS NOT NULL").fetchone()[0],
        "exclus": c.execute("SELECT count(*) FROM albums WHERE enrich_exclu=1").fetchone()[0],
    }
    stats["rescan_besoin"] = iso.rescan_besoin(c)
    c.close()
    return JSONResponse(stats)