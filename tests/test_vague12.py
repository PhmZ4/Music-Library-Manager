"""Batterie vague 12 — fallback Discogs/Apple (tests avec stubs, sans réseau).

Exécution (depuis la racine du dépôt) : python3 tests/test_vague12.py
Les fixtures Discogs reflètent le FORMAT RÉEL des réponses API (vérifié
décembre 2026) : images « uri »/« uri150 » (jamais « uri120 »), genre/style
en listes, positions vinyle « A »/« A1 », durées vides.
"""
import io
import json
import os
import sqlite3
import struct
import sys
import tempfile
import types
import wave

# ----------------------------------------------------------------------
# 1. Environnement de test (avant tout import mlm.*)
# ----------------------------------------------------------------------
TESTDIR = tempfile.mkdtemp(prefix="mlm-v12-")
os.environ["MLM_DATA_DIR"] = TESTDIR
os.environ["MLM_DB_PATH"] = os.path.join(TESTDIR, "test.db")
os.environ["MLM_MUSIC_ROOT"] = os.path.join(TESTDIR, "music")
os.environ["MLM_MUSIC_HOST_PREFIX"] = "/host/music"
os.environ.pop("DISCOGS_TOKEN", None)
os.makedirs(os.environ["MLM_MUSIC_ROOT"], exist_ok=True)

# Dépôt : tests/ -> ../src. Sinon (copie hors dépôt), chemin absolu.
_ICI = os.path.dirname(os.path.abspath(__file__))
_POUR_SRC = os.path.join(_ICI, "..", "src")
if os.path.isdir(os.path.join(_POUR_SRC, "mlm")):
    sys.path.insert(0, _POUR_SRC)
else:
    sys.path.insert(0, "/data/hermes-depots/Music-Library-Manager/src")

# ----------------------------------------------------------------------
# 2. Stubs : httpx (fausses routes), mutagen, fastapi
# ----------------------------------------------------------------------
HTTP_CALLS = []
FAKE_ROUTES = {}


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.content = b""

    def json(self):
        if self._payload is None:
            raise ValueError("pas de json")
        return self._payload


def fake_get(url, params=None, timeout=None, headers=None, follow_redirects=None):
    HTTP_CALLS.append({"url": url, "params": params, "headers": headers or {}})
    for key, resp in FAKE_ROUTES.items():
        if key in url:
            return resp(params) if callable(resp) else resp
    raise AssertionError(f"URL inattendue dans les tests : {url}")


httpx_stub = types.ModuleType("httpx")
httpx_stub.get = fake_get


class HTTPError(Exception):
    pass


httpx_stub.HTTPError = HTTPError
sys.modules["httpx"] = httpx_stub

mutagen_stub = types.ModuleType("mutagen")
for _sub, _cls in (("flac", "FLAC"), ("dsf", "DSF"), ("wave", "WAVE")):
    _m = types.ModuleType(f"mutagen.{_sub}")
    setattr(_m, _cls, type(_cls, (), {"__init__": lambda self, *a, **k: None}))
    sys.modules[f"mutagen.{_sub}"] = _m
    setattr(mutagen_stub, _sub, _m)
sys.modules["mutagen"] = mutagen_stub

fastapi_stub = types.ModuleType("fastapi")


class _FakeApp:
    def __init__(self, **kw):
        pass

    def get(self, *a, **k):
        return lambda f: f

    def post(self, *a, **k):
        return lambda f: f

    def mount(self, *a, **k):
        pass

    def middleware(self, *a, **k):
        return lambda f: f


fastapi_stub.FastAPI = _FakeApp
fastapi_stub.Request = object
fastapi_stub.UploadFile = object
fastapi_stub.File = lambda *a, **k: None
fastapi_stub.Form = lambda *a, **k: None
sys.modules["fastapi"] = fastapi_stub

responses_stub = types.ModuleType("fastapi.responses")


class RedirectResponse:
    def __init__(self, url, status_code=303):
        self.url = url
        self.status_code = status_code


class JSONResponse:
    def __init__(self, content, status_code=200):
        self.content = content
        self.status_code = status_code


class FileResponse:
    def __init__(self, *a, **k):
        pass


responses_stub.RedirectResponse = RedirectResponse
responses_stub.JSONResponse = JSONResponse
responses_stub.FileResponse = FileResponse
sys.modules["fastapi.responses"] = responses_stub

staticfiles_stub = types.ModuleType("fastapi.staticfiles")
staticfiles_stub.StaticFiles = lambda *a, **k: None
sys.modules["fastapi.staticfiles"] = staticfiles_stub

templating_stub = types.ModuleType("fastapi.templating")


class _FakeEnv:
    def __init__(self):
        self.filters = {}


class Jinja2Templates:
    def __init__(self, directory=None):
        self.env = _FakeEnv()


templating_stub.Jinja2Templates = Jinja2Templates
sys.modules["fastapi.templating"] = templating_stub

# ----------------------------------------------------------------------
# 3. Imports mlm
# ----------------------------------------------------------------------
from mlm import db, enrichissement, sources  # noqa: E402
import mlm.app as app_mod  # noqa: E402
import mlm_index  # noqa: E402

sources.INTERVALLE_DISCOGS = 0.0  # pas d'attente réelle entre les appels en test

# ----------------------------------------------------------------------
# 4. Harnais
# ----------------------------------------------------------------------
RESULTATS = []


def test(nom):
    def deco(fn):
        try:
            fn()
            RESULTATS.append((nom, True, ""))
            print(f"  PASS  {nom}")
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            RESULTATS.append((nom, False, f"{type(e).__name__}: {e}"))
            print(f"  FAIL  {nom} : {type(e).__name__}: {e}")
            print(tb)
        return fn
    return deco


def base_fraiche():
    """Base SQLite temporaire avec le schéma complet — et config.DB_PATH y
    pointe pour que db.connect() (utilisé par _candidates_api / enrich_valider)
    ouvre bien cette base de test."""
    from mlm import config
    chemin = os.path.join(TESTDIR, f"base-{len(RESULTATS)}-{os.getpid()}.db")
    c = sqlite3.connect(chemin)
    c.row_factory = sqlite3.Row
    c.executescript(mlm_index.SCHEMA)
    # les migrations créent les tables hors schéma (settings, jobs) et les
    # colonnes ajoutées après coup (tracks.mtime/taille) — sans cela,
    # _demande_rescan() échouerait (« no such table: settings »)
    db._migrations(c)
    c.commit()
    config.DB_PATH = chemin
    return c, chemin


def wav_silencieux(chemin, secondes=1):
    """Vrai fichier WAV (module wave, stdlib)."""
    with wave.open(chemin, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(struct.pack("<" + "h" * (8000 * secondes), *([0] * (8000 * secondes))))


def reinitialiser_http():
    HTTP_CALLS.clear()
    FAKE_ROUTES.clear()


DISCOGS_SEARCH = {"results": [
    # Format réel : genre/style sont des LISTES de chaînes.
    {"id": 777, "title": "Mon Artiste - Mon Album", "year": "1999",
     "genre": ["Rock"], "style": ["Alt Rock"], "type": "release"},
]}
DISCOGS_DETAILS = {
    "id": 777, "title": "Mon Album", "year": 1999, "genres": ["Rock"], "styles": [],
    "artists": [{"name": "Mon Artiste"}],
    "tracklist": [
        {"position": "1", "title": "Piste Alpha", "duration": "3:45"},
        {"position": "2", "title": "Piste Bêta", "duration": "1:02:03"},
        {"position": "3", "title": None, "duration": "0:30"},
    ],
    # Format réel vérifié : « uri » (pleine résolution) + « uri150 » (vignette).
    # L'image SECONDARY est listée en premier : la PRIMARY doit gagner.
    "images": [
        {"type": "secondary", "uri": "https://img.discogs.com/x/sec_full.jpg",
         "uri150": "https://img.discogs.com/x/sec_150.jpg"},
        {"type": "primary", "uri": "https://img.discogs.com/x/full.jpg",
         "uri150": "https://img.discogs.com/x/thumb150.jpg"},
    ],
}
APPLE_SEARCH = {"resultCount": 1, "results": [
    {"wrapperType": "collection", "collectionType": "Album", "collectionId": 123456,
     "collectionName": "Mon Album", "artistName": "Mon Artiste",
     "releaseDate": "1999-09-11T07:00:00Z", "primaryGenreName": "Rock",
     "artworkUrl100": "https://music.apple.com/x/100x100bb.jpg"},
]}

# ----------------------------------------------------------------------
# 5. Tests
# ----------------------------------------------------------------------
print("== Utilitaires purs ==")


@test("duree_discogs_vers_ms : formats variés")
def _():
    assert sources.duree_discogs_vers_ms("3:45") == 225000
    assert sources.duree_discogs_vers_ms("1:02:03") == 3723000
    assert sources.duree_discogs_vers_ms("45") == 45000
    assert sources.duree_discogs_vers_ms(None) is None
    assert sources.duree_discogs_vers_ms("abc") is None
    assert sources.duree_discogs_vers_ms("") is None


@test("separer_titre_discogs : « Artiste - Album »")
def _():
    assert sources.separer_titre_discogs("Daft Punk - Discovery") == ("Daft Punk", "Discovery")
    assert sources.separer_titre_discogs("Sans séparateur") == (None, "Sans séparateur")
    assert sources.separer_titre_discogs("") == (None, None)


@test("annee_apple : extraction année")
def _():
    assert sources.annee_apple("2001-09-11T07:00:00Z") == "2001"
    assert sources.annee_apple(None) is None
    assert sources.annee_apple("pas une date") is None


@test("agrandir_pochette_apple : 100x100 -> 600x600")
def _():
    assert sources.agrandir_pochette_apple("https://x/a/100x100bb.jpg") == "https://x/a/600x600bb.jpg"
    assert sources.agrandir_pochette_apple(None) is None


@test("jeton_discogs : absent par défaut, lu depuis l'env")
def _():
    os.environ.pop("DISCOGS_TOKEN", None)
    assert sources.jeton_discogs() is None
    os.environ["DISCOGS_TOKEN"] = "  abc123  "
    assert sources.jeton_discogs() == "abc123"
    os.environ.pop("DISCOGS_TOKEN")


@test("_get_discogs sans jeton : ErreurSource, aucun appel réseau")
def _():
    reinitialiser_http()
    os.environ.pop("DISCOGS_TOKEN", None)
    try:
        sources._get_discogs("/database/search")
        raise AssertionError("aurait dû lever ErreurSource")
    except sources.ErreurSource:
        pass
    assert HTTP_CALLS == []


@test("source_label : libellés")
def _():
    assert sources.source_label("musicbrainz") == "MusicBrainz"
    assert sources.source_label("discogs") == "Discogs"
    assert sources.source_label("apple") == "Apple"
    assert sources.source_label(None) == "MusicBrainz"


print("== Construction des candidats ==")


@test("candidat_depuis_apple : score borné 39, sans pistes, mbid préfixé")
def _():
    # resultat au format normalisé (tel que produit par rechercher_apple)
    resultat = {"id": 123456, "titre": "Mon Album", "artiste": "Mon Artiste",
                "annee": "1999", "genre": "Rock",
                "pochette_url": "https://music.apple.com/x/600x600bb.jpg"}
    c = sources.candidat_depuis_apple(resultat, "Mon Album")
    assert c["source"] == "apple"
    assert c["mbid"] == "apple:123456"
    assert c["pistes"] == []
    assert c["score"] <= 39
    assert c["score"] >= 30  # titre identique (25) + artiste (5)
    assert c["pochette"] and "600x600bb" in c["pochette_url"]
    # sans titre local : score plus bas
    c2 = sources.candidat_depuis_apple(resultat, None)
    assert c2["score"] < c["score"]


@test("candidat_depuis_discogs : champs normalisés, mbid préfixé")
def _():
    # payload au format normalisé (tel que produit par details_discogs)
    payload = {
        "id": 777, "titre": "Mon Album", "artiste": "Mon Artiste",
        "annee": "1999", "genre": "Rock",
        "pochette_url": "https://img.discogs.com/x/thumb.jpg",
        "pistes": [
            {"titre": "Piste Alpha", "num": 1, "compositeur": None, "duree_ms": 225000, "rec_mbid": None},
            {"titre": "Piste Bêta", "num": 2, "compositeur": None, "duree_ms": 3723000, "rec_mbid": None},
        ],
    }
    c = sources.candidat_depuis_discogs(payload, 42)
    assert c["source"] == "discogs"
    assert c["mbid"] == "discogs:777"
    assert len(c["pistes"]) == 2
    assert c["score"] == 42
    assert c["pochette"] is True


print("== Chaîne de repli (rechercher_repli) ==")


@test("repli Discogs : pistes parsées, Apple non appelé, jeton dans l'en-tête")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    FAKE_ROUTES["database/search"] = FakeResponse(200, DISCOGS_SEARCH)
    FAKE_ROUTES["releases/777"] = FakeResponse(200, DISCOGS_DETAILS)
    enrichissement.INTERVALLE_MB = 0
    pistes_info = [{"titre": "Piste Alpha", "duree_ms": 225000},
                   {"titre": "Piste Bêta", "duree_ms": 3723000}]
    cands = sources.rechercher_repli("Mon Artiste", "Mon Album", pistes_info)
    assert len(cands) == 1, cands
    c = cands[0]
    assert c["source"] == "discogs"
    assert c["mbid"] == "discogs:777"
    # la piste 3 (sans titre) est ignorée -> 2 pistes
    assert len(c["pistes"]) == 2
    assert c["pistes"][0]["titre"] == "Piste Alpha"
    assert c["pistes"][1]["duree_ms"] == 3723000
    assert c["score"] > 0  # appariement par position réussi
    assert c["duree_totale_ms"] == 225000 + 3723000
    # Pochette : image PRIMARY au format réel (« uri », jamais « uri120 »)
    assert c["pochette_url"] == "https://img.discogs.com/x/full.jpg"
    assert c["pochette"] is True
    # Genre : liste -> première chaîne
    assert c["genre"] == "Rock"
    # en-tête d'authentification Discogs
    appel_search = [h for h in HTTP_CALLS if "database/search" in h["url"]][0]
    assert appel_search["headers"].get("Authorization") == "Discogs token=***"
    # Apple n'a PAS été appelé
    assert not any("itunes.apple.com" in h["url"] for h in HTTP_CALLS)
    os.environ.pop("DISCOGS_TOKEN")


@test("repli sans jeton Discogs : Apple prend le relais")
def _():
    reinitialiser_http()
    os.environ.pop("DISCOGS_TOKEN", None)
    FAKE_ROUTES["itunes.apple.com"] = FakeResponse(200, APPLE_SEARCH)
    enrichissement.INTERVALLE_MB = 0
    cands = sources.rechercher_repli("Mon Artiste", "Mon Album",
                                     [{"titre": "Piste Alpha", "duree_ms": 225000}])
    assert len(cands) == 1, cands
    c = cands[0]
    assert c["source"] == "apple"
    assert c["pistes"] == []
    assert c["annee"] == "1999"
    assert c["genre"] == "Rock"
    # Discogs n'a jamais été appelé (pas de jeton -> pas de réseau)
    assert not any("api.discogs.com" in h["url"] for h in HTTP_CALLS)


@test("repli : les deux sources en échec -> liste vide, aucune exception")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    FAKE_ROUTES["api.discogs.com"] = FakeResponse(500)
    FAKE_ROUTES["itunes.apple.com"] = FakeResponse(500)
    cands = sources.rechercher_repli("X", "Y", [{"titre": "Z", "duree_ms": 1000}])
    assert cands == []


@test("repli : Discogs détail en échec sur une release -> les autres passent")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    FAKE_ROUTES["database/search"] = FakeResponse(200, {"results": [
        {"id": 1, "title": "A - Un", "year": "2000", "type": "release"},
        {"id": 2, "title": "A - Deux", "year": "2001", "type": "release"},
    ]})

    def _details(params):
        return FakeResponse(200, DISCOGS_DETAILS)

    # la release 1 renvoie 500, la 2 un détail valide
    def route_release(url_key):
        pass

    FAKE_ROUTES.clear()

    class RouteFn:
        def __call__(self, params):
            return FakeResponse(200, DISCOGS_DETAILS)

    # simulation ciblée : on monkeypatche details_discogs directement
    orig = sources.details_discogs

    def fake_details(rid):
        if rid == 1:
            raise sources.ErreurSource(" HTTP 500")
        return {"id": 2, "titre": "Deux", "artiste": "A", "annee": "2001",
                "genre": "Rock", "pistes": [], "pochette_url": None}

    sources.details_discogs = fake_details
    try:
        FAKE_ROUTES["database/search"] = FakeResponse(200, {"results": [
            {"id": 1, "title": "A - Un", "type": "release"},
            {"id": 2, "title": "A - Deux", "type": "release"},
        ]})
        cands = sources.rechercher_repli("A", "Un", [])
        assert len(cands) == 1 and cands[0]["mbid"] == "discogs:2", cands
    finally:
        sources.details_discogs = orig
    os.environ.pop("DISCOGS_TOKEN")


@test("recherche Discogs : genre/style en LISTES (format réel) -> chaîne normalisée")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    FAKE_ROUTES["database/search"] = FakeResponse(200, DISCOGS_SEARCH)
    refs = sources.rechercher_discogs("Mon Artiste", "Mon Album")
    assert refs[0]["genre"] == "Rock", refs
    assert refs[0]["titre"] == "Mon Album"
    assert refs[0]["artiste"] == "Mon Artiste"
    # titre sans séparateur -> artiste local en repli
    FAKE_ROUTES["database/search"] = FakeResponse(200, {"results": [
        {"id": 9, "title": "Album Seul", "year": "2005", "type": "release"}]})
    refs = sources.rechercher_discogs("Mon Artiste", "Album Seul")
    assert refs[0]["artiste"] == "Mon Artiste", refs
    os.environ.pop("DISCOGS_TOKEN")


@test("détail Discogs : pochette « uri » primary ; replis uri150 / première image")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    # 1) primary -> « uri » pleine résolution (pas uri150, pas uri120)
    FAKE_ROUTES["releases/1"] = FakeResponse(200, DISCOGS_DETAILS)
    assert sources.details_discogs(1)["pochette_url"] == "https://img.discogs.com/x/full.jpg"
    # 2) pas de primary -> première image
    FAKE_ROUTES["releases/2"] = FakeResponse(200, {
        **DISCOGS_DETAILS, "id": 2,
        "images": [{"type": "secondary", "uri": "https://img.discogs.com/x/s.jpg"}]})
    assert sources.details_discogs(2)["pochette_url"] == "https://img.discogs.com/x/s.jpg"
    # 3) image sans « uri -> « uri150 »
    FAKE_ROUTES["releases/3"] = FakeResponse(200, {
        **DISCOGS_DETAILS, "id": 3,
        "images": [{"type": "primary", "uri150": "https://img.discogs.com/x/t150.jpg"}]})
    assert sources.details_discogs(3)["pochette_url"] == "https://img.discogs.com/x/t150.jpg"
    os.environ.pop("DISCOGS_TOKEN")


@test("détail Discogs : positions vinyle « A »/« A1 » -> num None ; durée « » -> None")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    FAKE_ROUTES["releases/4"] = FakeResponse(200, {
        **DISCOGS_DETAILS, "id": 4,
        "tracklist": [
            {"position": "A", "title": "Face A", "duration": ""},
            {"position": "A1", "title": "Face A piste 1", "duration": "4:00"},
            {"position": "2", "title": "Piste 2", "duration": "3:45"},
        ],
    })
    d = sources.details_discogs(4)
    assert [p["titre"] for p in d["pistes"]] == ["Face A", "Face A piste 1", "Piste 2"]
    assert [p["num"] for p in d["pistes"]] == [None, None, 2]
    assert d["pistes"][0]["duree_ms"] is None
    assert d["pistes"][1]["duree_ms"] == 240000
    assert d["pistes"][2]["duree_ms"] == 225000
    os.environ.pop("DISCOGS_TOKEN")


print("== _candidates_api : MB d'abord, repli seulement si vide ==")


def _album_pistes(statut_mb=False):
    c, _chemin = base_fraiche()
    c.execute("INSERT INTO artists (nom) VALUES ('Mon Artiste')")
    aid = c.execute("SELECT id FROM artists WHERE nom='Mon Artiste'").fetchone()[0]
    c.execute("INSERT INTO albums (titre, artist_id, statut, dossier, n_pistes)"
              " VALUES ('Mon Album', ?, 'ok', '/host/music/Rock/Mon Artiste/Mon Album', 2)", (aid,))
    alid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    for i, t in enumerate(("Piste Alpha", "Piste Bêta"), 1):
        c.execute("INSERT INTO tracks (album_id, titre, num_piste, statut, chemin, duree_ms, format)"
                  " VALUES (?,?,?,'ok',?,225000,'FLAC')",
                  (alid, t, i, f"/host/music/Rock/Mon Artiste/Mon Album/{i}.flac"))
    c.commit()
    album = c.execute("SELECT * FROM albums WHERE id=?", (alid,)).fetchone()
    pistes = c.execute("SELECT * FROM tracks WHERE album_id=?", (alid,)).fetchall()
    c.close()
    return album, pistes


RELEASE_MB = {
    "id": "mbid-1", "title": "Mon Album", "date": "1999",
    "artist-credit": [{"name": "Mon Artiste"}],
    "media": [{"tracks": [
        {"title": "Piste Alpha", "number": "1", "recording": {"length": 225000, "id": "r1"}},
        {"title": "Piste Bêta", "number": "2", "recording": {"length": 225000, "id": "r2"}},
    ]}],
    "genres": [{"name": "Rock", "count": 5}],
}


@test("_candidates_api : MB trouve -> aucun appel de repli")
def _():
    reinitialiser_http()
    album, pistes = _album_pistes()
    orig_rech, orig_rel, orig_caa = (enrichissement.rechercher_releases,
                                     enrichissement.release_par_mbid,
                                     enrichissement.pochette_caa)
    enrichissement.rechercher_releases = lambda a, t: [{"id": "mbid-1"}]
    enrichissement.release_par_mbid = lambda m: RELEASE_MB
    enrichissement.pochette_caa = lambda m: None
    enrichissement.INTERVALLE_MB = 0
    try:
        cands = app_mod._candidates_api(album, pistes)
        assert len(cands) == 1
        assert cands[0]["source"] == "musicbrainz"
        assert cands[0]["mbid"] == "mbid-1"
        assert HTTP_CALLS == []  # aucun appel réseau (tout est stubbé)
    finally:
        enrichissement.rechercher_releases = orig_rech
        enrichissement.release_par_mbid = orig_rel
        enrichissement.pochette_caa = orig_caa


@test("_candidates_api : MB vide + jeton -> candidats Discogs")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    album, pistes = _album_pistes()
    orig_rech, orig_caa = enrichissement.rechercher_releases, enrichissement.pochette_caa
    enrichissement.rechercher_releases = lambda a, t: []
    enrichissement.pochette_caa = lambda m: None
    enrichissement.INTERVALLE_MB = 0
    FAKE_ROUTES["database/search"] = FakeResponse(200, DISCOGS_SEARCH)
    FAKE_ROUTES["releases/777"] = FakeResponse(200, DISCOGS_DETAILS)
    try:
        cands = app_mod._candidates_api(album, pistes)
        assert len(cands) == 1, cands
        assert cands[0]["source"] == "discogs"
        assert len(cands[0]["pistes"]) == 2
        assert not any("itunes.apple.com" in h["url"] for h in HTTP_CALLS)
    finally:
        enrichissement.rechercher_releases = orig_rech
        enrichissement.pochette_caa = orig_caa
        os.environ.pop("DISCOGS_TOKEN")


@test("_candidates_api : MB vide sans jeton -> candidats Apple")
def _():
    reinitialiser_http()
    os.environ.pop("DISCOGS_TOKEN", None)
    album, pistes = _album_pistes()
    orig_rech, orig_caa = enrichissement.rechercher_releases, enrichissement.pochette_caa
    enrichissement.rechercher_releases = lambda a, t: []
    enrichissement.pochette_caa = lambda m: None
    enrichissement.INTERVALLE_MB = 0
    FAKE_ROUTES["itunes.apple.com"] = FakeResponse(200, APPLE_SEARCH)
    try:
        cands = app_mod._candidates_api(album, pistes)
        assert len(cands) == 1, cands
        assert cands[0]["source"] == "apple"
        assert cands[0]["pistes"] == []
    finally:
        enrichissement.rechercher_releases = orig_rech
        enrichissement.pochette_caa = orig_caa


@test("_candidates_api : MBID connu -> pas de repli même si la release MB échoue")
def _():
    reinitialiser_http()
    os.environ["DISCOGS_TOKEN"] = "***"
    c, _chemin = base_fraiche()
    c.execute("INSERT INTO artists (nom) VALUES ('Mon Artiste')")
    aid = c.execute("SELECT id FROM artists WHERE nom='Mon Artiste'").fetchone()[0]
    c.execute("INSERT INTO albums (titre, artist_id, statut, dossier, mbid, n_pistes)"
              " VALUES ('Mon Album', ?, 'ok', '/host/music/Rock/Mon Artiste/Mon Album', 'mbid-connu', 1)", (aid,))
    alid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    c.execute("INSERT INTO tracks (album_id, titre, num_piste, statut, chemin, duree_ms, format)"
              " VALUES (?, 'Piste Alpha', 1, 'ok', '/host/music/Rock/Mon Artiste/Mon Album/1.flac', 225000, 'FLAC')", (alid,))
    c.commit()
    album = c.execute("SELECT * FROM albums WHERE id=?", (alid,)).fetchone()
    pistes = c.execute("SELECT * FROM tracks WHERE album_id=?", (alid,)).fetchall()
    c.close()
    orig_rel = enrichissement.release_par_mbid

    def boom(mbid):
        raise enrichissement.ErreurMB("indisponible")

    enrichissement.release_par_mbid = boom
    try:
        # avec MBID connu, l'exception remonte (comportement existant préservé)
        try:
            app_mod._candidates_api(album, pistes)
            raise AssertionError("aurait dû propager ErreurMB")
        except enrichissement.ErreurMB:
            pass
        assert not any("discogs" in h["url"] or "apple" in h["url"] for h in HTTP_CALLS)
    finally:
        enrichissement.release_par_mbid = orig_rel
        os.environ.pop("DISCOGS_TOKEN")


print("== Migration tag_writes (contrainte CHECK étendue) ==")


@test("migration : ancienne contrainte -> reconstruction, sources discogs/apple acceptées")
def _():
    c, chemin = base_fraiche()
    # on redescend l'ancienne contrainte CHECK (reconstruction manuelle)
    c.executescript("""
        ALTER TABLE tag_writes RENAME TO tag_writes_old;
        CREATE TABLE tag_writes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quand TEXT NOT NULL,
            entite_type TEXT NOT NULL CHECK (entite_type IN ('album','piste')),
            entite_id INTEGER NOT NULL,
            champ TEXT NOT NULL,
            ancienne_valeur TEXT,
            nouvelle_valeur TEXT,
            source TEXT NOT NULL CHECK (source IN ('manuel','musicbrainz','import')),
            chemin_fichier TEXT NOT NULL
        );
        INSERT INTO tag_writes (quand, entite_type, entite_id, champ, source, chemin_fichier)
        VALUES ('2026-01-01', 'piste', 1, 'titre', 'manuel', '/h/a.flac');
        DROP TABLE tag_writes_old;
    """)
    c.commit()
    # l'ancienne contrainte refuse 'discogs'
    try:
        c.execute("INSERT INTO tag_writes (quand, entite_type, entite_id, champ, source, chemin_fichier)"
                  " VALUES ('x','piste',1,'titre','discogs','/h/a.flac')")
        raise AssertionError("l'ancienne contrainte aurait dû refuser 'discogs'")
    except sqlite3.IntegrityError:
        pass
    # migration
    db._migrations(c)
    c.commit()
    sql = c.execute("SELECT sql FROM sqlite_master WHERE name='tag_writes'").fetchone()[0]
    assert "discogs" in sql and "apple" in sql
    # l'ancienne ligne est préservée
    assert c.execute("SELECT COUNT(*) FROM tag_writes").fetchone()[0] == 1
    # les nouvelles sources sont acceptées
    c.execute("INSERT INTO tag_writes (quand, entite_type, entite_id, champ, source, chemin_fichier)"
              " VALUES ('x','piste',1,'titre','discogs','/h/a.flac')")
    c.execute("INSERT INTO tag_writes (quand, entite_type, entite_id, champ, source, chemin_fichier)"
              " VALUES ('x','piste',1,'titre','apple','/h/a.flac')")
    c.commit()
    # idempotence : une 2e migration ne casse rien
    db._migrations(c)
    c.commit()
    assert c.execute("SELECT COUNT(*) FROM tag_writes").fetchone()[0] == 3
    c.close()
    os.unlink(chemin)


@test("schéma neuf : tag_writes créé avec les 5 sources")
def _():
    c, chemin = base_fraiche()
    sql = c.execute("SELECT sql FROM sqlite_master WHERE name='tag_writes'").fetchone()[0]
    for s in ("manuel", "musicbrainz", "import", "discogs", "apple"):
        assert s in sql, s
    c.close()
    os.unlink(chemin)


print("== Validation humaine : le MBID n'est écrit que pour MusicBrainz ==")


def _prep_valider(source_cand):
    """Base + album + fichier WAV + candidat en_attente. Retourne (c, album_id, cand_id, wav_host)."""
    c, chemin = base_fraiche()
    c.execute("INSERT INTO artists (nom) VALUES ('Mon Artiste')")
    aid = c.execute("SELECT id FROM artists WHERE nom='Mon Artiste'").fetchone()[0]
    dossier_host = "/host/music/Rock/Mon Artiste/Mon Album"
    c.execute("INSERT INTO albums (titre, artist_id, statut, dossier, n_pistes, annee, genre)"
              " VALUES ('Ancien Titre', ?, 'ok', ?, 1, '1990', 'Pop')", (aid, dossier_host))
    alid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    # fichier WAV réel côté « conteneur »
    wav_host = f"{dossier_host}/01-piste.flac"
    wav_c = db.container_path(wav_host)
    os.makedirs(os.path.dirname(wav_c), exist_ok=True)
    wav_silencieux(wav_c)
    c.execute("INSERT INTO tracks (album_id, titre, num_piste, statut, chemin, duree_ms, format)"
              " VALUES (?, 'Piste locale', 1, 'ok', ?, 60000, 'FLAC')", (alid, wav_host))
    tid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    c.commit()
    prop = {
        "mbid": "discogs:999" if source_cand == "discogs" else "mbid-verite",
        "source": source_cand,
        "titre": "Nouvel Album", "artiste": "Mon Artiste", "annee": "1999",
        "genre": "Rock", "score": 50, "pochette": False, "pochette_url": None,
        "pistes": [{"titre": "Piste X", "num": 1, "compositeur": None,
                    "duree_ms": 60000, "rec_mbid": "rec-1"}],
        "duree_totale_ms": 60000,
    }
    c.execute("INSERT INTO enrich_candidates (album_id, mbid, score, proposition, statut, cree_le)"
              " VALUES (?,?,?,?,'en_attente','2026-12-20')",
              (alid, prop["mbid"], 50, json.dumps(prop)))
    cand_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    c.commit()
    return c, alid, cand_id, tid, wav_host, wav_c, chemin


@test("valider candidat Discogs : ni tags MBID, ni albums.mbid, journal source=discogs")
def _():
    c, alid, cand_id, tid, wav_host, wav_c, chemin = _prep_valider("discogs")
    appels_mbid, appels_ecrire = [], []
    orig_mbid, orig_ecrire = app_mod.tags.ecrire_mbid, app_mod.tags.ecrire
    app_mod.tags.ecrire_mbid = lambda *a, **k: appels_mbid.append((a, k)) or []
    app_mod.tags.ecrire = lambda p, v: (appels_ecrire.append((str(p), dict(v)))
                                        or [("album", "Ancien Titre", v.get("album"))])
    try:
        app_mod.enrich_valider(alid, cand_id, ["album", "annee", "genre"])
    finally:
        app_mod.tags.ecrire_mbid = orig_mbid
        app_mod.tags.ecrire = orig_ecrire
    # 1) aucun MBID écrit dans les tags
    assert appels_mbid == [], f"ecrire_mbid appelé : {appels_mbid}"
    # 2) albums.mbid inchangé (NULL)
    mbid = c.execute("SELECT mbid FROM albums WHERE id=?", (alid,)).fetchone()[0]
    assert mbid is None, f"albums.mbid pollué : {mbid}"
    # 3) les champs album/année/genre ont bien été écrits (tags + base)
    assert appels_ecrire, "aucune écriture de tags"
    assert c.execute("SELECT titre FROM albums WHERE id=?", (alid,)).fetchone()[0] == "Nouvel Album"
    assert tuple(c.execute("SELECT annee, genre FROM albums WHERE id=?", (alid,)).fetchone()) == ("1999", "Rock")
    # 4) journal avec source=discogs
    sources_j = [r[0] for r in c.execute("SELECT source FROM tag_writes").fetchall()]
    assert "discogs" in sources_j, sources_j
    c.close()
    os.unlink(chemin)


@test("valider candidat MusicBrainz : MBID écrit (contrôle négatif)")
def _():
    c, alid, cand_id, tid, wav_host, wav_c, chemin = _prep_valider("musicbrainz")
    appels_mbid = []
    orig_mbid, orig_ecrire = app_mod.tags.ecrire_mbid, app_mod.tags.ecrire
    app_mod.tags.ecrire_mbid = lambda *a, **k: appels_mbid.append((a, k)) or [("mbid_album", "x", "y")]
    app_mod.tags.ecrire = lambda p, v: [("album", "a", "b")]
    try:
        app_mod.enrich_valider(alid, cand_id, ["album"])
    finally:
        app_mod.tags.ecrire_mbid = orig_mbid
        app_mod.tags.ecrire = orig_ecrire
    assert appels_mbid, "ecrire_mbid aurait dû être appelé pour un candidat MusicBrainz"
    mbid = c.execute("SELECT mbid FROM albums WHERE id=?", (alid,)).fetchone()[0]
    assert mbid == "mbid-verite", mbid
    c.close()
    os.unlink(chemin)


# ----------------------------------------------------------------------
# 6. Bilan
# ----------------------------------------------------------------------
n_ok = sum(1 for _, ok, _ in RESULTATS if ok)
n_ko = len(RESULTATS) - n_ok
print(f"\n== BILAN : {n_ok}/{len(RESULTATS)} tests passent ==")
if n_ko:
    for nom, ok, err in RESULTATS:
        if not ok:
            print(f"  ÉCHEC {nom} : {err}")
    sys.exit(1)
print("TOUS LES TESTS PASSENT")