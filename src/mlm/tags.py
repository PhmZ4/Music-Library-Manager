"""Lecture/écriture des tags audio (FLAC, DSF, WAV) via mutagen.

Champs normalisés (noms de colonnes de la base) :
    titre, artiste, albumartist, album, annee, genre, compositeur,
    num_piste, num_disque

Règles d'écriture (politique de cadrage D7) :
- une valeur vide = suppression du champ
- l'appelant est responsable de la journalisation (voir app.py)
"""
import os

from mutagen.flac import FLAC
from mutagen.dsf import DSF
from mutagen.wave import WAVE

# Mapping champ normalisé -> clé de tag par famille de format
CLES_VORBIS = {
    "titre": "title",
    "artiste": "artist",
    "albumartist": "albumartist",
    "album": "album",
    "annee": "date",
    "genre": "genre",
    "compositeur": "composer",
    "num_piste": "tracknumber",
    "num_disque": "discnumber",
}

CLES_ID3 = {
    "titre": "TIT2",
    "artiste": "TPE1",
    "albumartist": "TPE2",
    "album": "TALB",
    "annee": "TDRC",
    "genre": "TCON",
    "compositeur": "TCOM",
    "num_piste": "TRCK",
    "num_disque": "TPOS",
}


def _ouvrir(chemin: str):
    ext = os.path.splitext(chemin)[1].lower()
    if ext == ".flac":
        a = FLAC(chemin)
    elif ext == ".dsf":
        a = DSF(chemin)
    elif ext == ".wav":
        a = WAVE(chemin)
    else:
        raise ValueError(f"format non supporté : {ext}")
    return a, ext


def _cle(champ: str, ext: str) -> str:
    return CLES_VORBIS[champ] if ext == ".flac" else CLES_ID3[champ]


def _formater_valeur(champ: str, valeur, ext: str):
    """Convertit une valeur de formulaire en valeur de tag pour le format cible."""
    if valeur is None:
        return None
    s = str(valeur).strip()
    if not s:
        return None
    if champ in ("num_piste", "num_disque"):
        s = s.split("/")[0].strip()  # on ne garde pas le total
        if not s.isdigit():
            raise ValueError(f"valeur numérique attendue pour {champ} : {s!r}")
        return s
    if champ == "annee" and ext != ".flac":
        # TDRC : 4 chiffres purs
        s = s[:4]
        if not s.isdigit():
            raise ValueError(f"année invalide : {s!r}")
    return s


def _lire_valeur(a, champ: str, ext: str):
    """Valeur actuelle d'un champ dans le fichier (None si absent)."""
    t = a.tags
    if t is None:
        return None
    cle = _cle(champ, ext)
    if ext == ".flac":
        v = t.get(cle)
        if isinstance(v, (list, tuple)):
            return str(v[0]) if v else None
        return str(v) if v is not None else None
    # ID3
    try:
        frames = t.getall(cle)
    except Exception:
        return None
    if not frames:
        return None
    fr = frames[0]
    txt = getattr(fr, "text", None)
    if isinstance(txt, (list, tuple)):
        return str(txt[0]).strip() if txt else None
    if txt is not None:
        return str(txt).strip()
    return str(fr).strip()


def _id3_ajouter(a, cle: str, v: str):
    """Écrit une valeur texte dans une frame ID3 (DSF, WAV)."""
    from mutagen.id3 import TIT2, TPE1, TPE2, TALB, TDRC, TCON, TCOM, TRCK, TPOS
    cls = {
        "TIT2": TIT2, "TPE1": TPE1, "TPE2": TPE2, "TALB": TALB,
        "TDRC": TDRC, "TCON": TCON, "TCOM": TCOM, "TRCK": TRCK, "TPOS": TPOS,
    }[cle]
    a.tags[cle] = cls(encoding=3, text=v)


def ecrire(chemin: str, valeurs: dict) -> list:
    """Écrit les champs donnés dans le fichier.

    valeurs : {champ_normalise: valeur_formulaire} — None ou '' = suppression.
    Retourne la liste des changements réellement appliqués :
    [(champ, ancienne_valeur, nouvelle_valeur), ...]
    Lève ValueError (valeurs invalides) ou OSError (fichier illisible) ;
    dans ce cas le fichier n'a pas été modifié.
    """
    a, ext = _ouvrir(chemin)
    if a.tags is None:
        a.add_tags()
    plan = []
    for champ, valeur in valeurs.items():
        if champ not in CLES_VORBIS:
            raise ValueError(f"champ inconnu : {champ}")
        v = _formater_valeur(champ, valeur, ext)
        ancienne = _lire_valeur(a, champ, ext)
        if v is None and ancienne is None:
            continue
        # égalité normalisée : les numéros avec zéros superflus ne sont pas des changements
        if v is not None and ancienne is not None:
            if v == ancienne.strip():
                continue
            if champ in ("num_piste", "num_disque") and v.isdigit() and ancienne.strip().isdigit():
                if int(v) == int(ancienne.strip()):
                    continue
        plan.append((champ, ancienne, v))
    if not plan:
        return []
    for champ, ancienne, v in plan:
        cle = _cle(champ, ext)
        if v is None:
            if ext == ".flac":
                try:
                    del a.tags[cle]  # Vorbis : supprime toutes les valeurs du tag
                except KeyError:
                    pass
            else:
                try:
                    a.tags.delall(cle)
                except Exception:
                    pass
        elif ext == ".flac":
            a.tags[cle] = v
        else:
            _id3_ajouter(a, cle, v)
    a.save()
    return [(champ, ancienne, v) for champ, ancienne, v in plan]


def pochette_integrer(chemin: str, image_bytes: bytes, mime: str = "image/jpeg") -> bool:
    """Intègre une pochette dans le fichier. Retourne True si une image a été écrite."""
    a, ext = _ouvrir(chemin)
    if a.tags is None:
        a.add_tags()
    if ext == ".flac":
        from mutagen.flac import Picture
        p = Picture()
        p.data = image_bytes
        p.mime = mime
        p.desc = "cover"
        p.type = 3  # front cover
        # mutagen : 'pictures' est en lecture seule ; on remplace la liste entière
        a.clear_pictures()
        a.add_picture(p)
    else:
        from mutagen.id3 import APIC
        apic = APIC(encoding=3, mime=mime, type=3, desc="cover", data=image_bytes)
        a.tags.setall("APIC", [apic])
    a.save()
    return True


def pochette_lire(chemin: str):
    """Lecture de la pochette intégrée (vérification post-écriture) : (bytes, mime) ou None."""
    a, ext = _ouvrir(chemin)
    if ext == ".flac":
        pics = a.pictures
        if pics:
            return pics[0].data, pics[0].mime
    else:
        try:
            frames = a.tags.getall("APIC") if a.tags else []
        except Exception:
            frames = []
        if frames:
            return frames[0].data, frames[0].mime
    return None


# ----------------------------------------------------------------------
# Identifiants MusicBrainz (D1)
# ----------------------------------------------------------------------

# FLAC/Vorbis : clés conventionnelles ; DSF/WAV : frames TXXX avec description.
MBID_VORBIS = {"mbid_album": "musicbrainz albumid", "mbid_piste": "musicbrainz trackid"}
MBID_TXXX = {"mbid_album": "MusicBrainz Album Id", "mbid_piste": "MusicBrainz Track Id"}


def _txxx_value(t, desc: str):
    """Valeur d'une frame TXXX par description (insensible à la casse)."""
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


def ecrire_mbid(chemin: str, mbid_album: str | None = None,
                mbid_piste: str | None = None) -> list:
    """Écrit les identifiants MusicBrainz (D1) dans le fichier.

    Retourne les changements réellement appliqués :
    [(champ, ancienne_valeur, nouvelle_valeur), ...]
    """
    a, ext = _ouvrir(chemin)
    if a.tags is None:
        a.add_tags()
    plan = []
    for champ, mbid in (("mbid_album", mbid_album), ("mbid_piste", mbid_piste)):
        if not mbid:
            continue
        ancienne = _lire_mbid(a, champ, ext)
        if ancienne == mbid:
            continue
        plan.append((champ, ancienne, mbid))
    if not plan:
        return []
    for champ, ancienne, v in plan:
        if ext == ".flac":
            a.tags[MBID_VORBIS[champ]] = v
        else:
            # Vague 1, P1.1 : seules les frames TXXX MBID sont supprimées/
            # réécrites — les autres frames TXXX du fichier (Conductor,
            # Lyricist, champs maison) sont préservées (l'ancien delall("TXXX")
            # les effaçait silencieusement : perte irréversible hors sauvegarde).
            from mutagen.id3 import TXXX
            desc = MBID_TXXX[champ]
            # delall("TXXX") puis re-ajout des frames non-MBID : les autres
            # frames TXXX du fichier (Conductor, Lyricist, champs maison) sont
            # préservées (l'ancien code ne les re-ajoutait pas).
            txxx_existantes = []
            try:
                txxx_existantes = list(a.tags.getall("TXXX"))
                a.tags.delall("TXXX")
            except Exception:
                pass
            for fr in txxx_existantes:
                if (getattr(fr, "desc", "") or "").lower() != desc.lower():
                    a.tags.add(fr)
            a.tags.add(TXXX(encoding=3, desc=desc, text=v))
    a.save()
    return plan


def _lire_mbid(a, champ: str, ext: str):
    t = a.tags
    if t is None:
        return None
    if ext == ".flac":
        v = t.get(MBID_VORBIS[champ])
        if isinstance(v, (list, tuple)):
            return str(v[0]).strip() if v else None
        return str(v).strip() if v else None
    return _txxx_value(t, MBID_TXXX[champ])
