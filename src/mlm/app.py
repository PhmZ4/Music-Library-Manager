"""Music-Library-Manager — application FastAPI (phase 1 : catalogue lecture seule + recherche)."""
import os
import re

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from . import config, db, formatage

app = FastAPI(title="Music-Library-Manager", version="0.1.0")
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))
templates.env.filters["duree"] = formatage.duree
templates.env.filters["intcomma"] = lambda v: f"{v:,}".replace(",", " ")
templates.env.filters["duree_totale"] = formatage.duree_totale
templates.env.filters["format_audio"] = lambda v, sr, bd, dsd: formatage.format_audio(v, sr, bd, dsd)


def _ctx(request, **extra):
    return {"version": "0.1", **extra}


def _q(pattern: str) -> str:
    """Filtre sécurisé pour LIKE."""
    return re.sub(r"[%_]", "", pattern)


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
    c.close()
    return templates.TemplateResponse(request, "tableau_de_bord.html", _ctx(request, s=stats))


@app.get("/artistes")
def liste_artistes(request: Request, q: str = ""):
    c = db.connect()
    if q:
        rows = c.execute(
            "SELECT a.*, (SELECT count(*) FROM artist_aliases al WHERE al.artist_id=a.id) AS n_alias "
            "FROM artists a WHERE a.nom LIKE ? ORDER BY a.nom LIMIT 500",
            (f"%{_q(q)}%",)).fetchall()
    else:
        rows = c.execute(
            "SELECT a.*, (SELECT count(*) FROM artist_aliases al WHERE al.artist_id=a.id) AS n_alias "
            "FROM artists a ORDER BY a.nom LIMIT 1100").fetchall()
    # Index alphabétique
    initiales = []
    for r in rows:
        ini = (r["nom"][:1] or "#").upper()
        if not initiales or initiales[-1][0] != ini:
            initiales.append((ini, r["id"]))
    c.close()
    return templates.TemplateResponse(request, "artistes.html", _ctx(request, rows=rows, q=q, initiales=initiales))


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
def page_album(request: Request, album_id: int):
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
    c.close()
    return templates.TemplateResponse(request, "album.html", _ctx(request, a=album, art=artist, tracks=tracks, img=image))


@app.get("/pochettes/{image_id}")
def pochette(image_id: int):
    c = db.connect()
    row = c.execute("SELECT i.*, a.dossier FROM images i JOIN albums a ON a.id=i.album_id WHERE i.id=?",
                    (image_id,)).fetchone()
    c.close()
    if not row:
        return JSONResponse({"erreur": "pochette introuvable"}, status_code=404)
    chemin = row["chemin"]
    root = db.music_root().rstrip("/")
    if not (chemin == root or chemin.startswith(root + "/")) or not os.path.isfile(chemin):
        return JSONResponse({"erreur": "fichier inaccessible"}, status_code=404)
    return FileResponse(chemin)


@app.get("/recherche")
def recherche(request: Request, q: str = "", genre: str = "", annee: str = "", format: str = ""):
    c = db.connect()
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
    sql = f"""
        SELECT t.id AS tid, t.titre, t.duree_ms, t.format, t.sample_rate, t.bit_depth,
               t.dsd_rate, t.statut, a.id AS aid, a.titre AS album_titre, a.annee AS album_annee,
               ar.id AS arid, ar.nom AS artiste
        FROM tracks t JOIN albums a ON a.id=t.album_id JOIN artists ar ON ar.id=a.artist_id
        WHERE {' AND '.join(where)}
        ORDER BY ar.nom, a.annee, a.titre, t.num_piste
        LIMIT 500"""
    rows = c.execute(sql, args).fetchall()
    genres = [r[0] for r in c.execute(
        "SELECT DISTINCT genre FROM albums WHERE genre IS NOT NULL AND genre != '' ORDER BY genre").fetchall()]
    formats = [r[0] for r in c.execute(
        "SELECT DISTINCT format FROM tracks ORDER BY format").fetchall()]
    c.close()
    return templates.TemplateResponse(request, "recherche.html", _ctx(request, rows=rows, q=q, genre=genre, annee=annee,
                               format=format, genres=genres, formats=formats))


@app.get("/litiges")
def litiges(request: Request, type: str = "", statut: str = "ouvert"):
    c = db.connect()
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
    rows = c.execute(sql, args).fetchall()
    types = [r[0] for r in c.execute(
        "SELECT DISTINCT type FROM issues ORDER BY type").fetchall()]
    c.close()
    return templates.TemplateResponse(request, "litiges.html", _ctx(request, rows=rows, type=type, statut=statut, types=types))
