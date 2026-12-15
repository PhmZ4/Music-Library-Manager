"""Aides d'affichage (durées, formats audio, statuts)."""

STATUTS = {
    "ok": "ok",
    "quarantaine": "quarantaine",
    "incomplet": "incomplet",
    "manquant": "manquant",
}


def duree(ms) -> str:
    if not ms:
        return "—"
    s = ms // 1000
    return f"{s // 60}:{s % 60:02d}"


def duree_album(sec) -> str:
    """Durée totale d'un album, en SECONDES (albums.duree_totale stocke des
    secondes — vague 1, P0.3 : l'ancien filtre attendait des ms et affichait
    la durée divisée par 1000)."""
    if not sec:
        return "—"
    s = int(sec)
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min {s:02d}"


def format_audio(format, sample_rate, bit_depth, dsd_rate) -> str:
    if (format or "").upper() == "DSF":
        # Vague 1, P0.2 : la base stocke "dsf" minuscule, et dsd_rate en kHz
        # (indexateur : sample_rate // 1000 — 2822 = DSD64, 5644 = DSD128).
        # Plages tolérantes aux arrondis du //1000.
        for m, lo, hi in ((64, 2820, 2824), (128, 5640, 5650),
                          (256, 11285, 11295), (512, 22570, 22590)):
            if lo <= (dsd_rate or 0) <= hi:
                return f"DSD{m}"
        return f"DSD {dsd_rate} kHz"
    return f"PCM {bit_depth} bits / {sample_rate} Hz"
