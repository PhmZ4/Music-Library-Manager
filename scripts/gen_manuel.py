#!/usr/bin/env python3
"""Génération du manuel utilisateur PDF (v1.1+).

Source   : docs/manuel.html
Cible    : src/mlm/static/manuel-music-library-manager.pdf

Deux moteurs de rendu, au choix (--backend) ou automatiques (auto) :

- gotenberg : HTML -> PDF via Gotenberg (Chromium headless). URL configurable
  avec --gotenberg (défaut http://localhost:3000). C'est le moteur de référence
  pour la fidelity CSS ; il tourne sur le serveur (Mac mini).
- weasyprint : rendu local en Python (pip install weasyprint). Repli sans
  dépendance externe à Gotenberg, utilisé pour générer depuis n'importe où.

Usage (depuis la racine du dépôt) :
    python3 scripts/gen_manuel.py                              # auto : Gotenberg si joignable, sinon WeasyPrint
    python3 scripts/gen_manuel.py --backend weasyprint
    python3 scripts/gen_manuel.py --backend gotenberg --gotenberg http://192.168.0.190:3000

Le PDF produit est un binaire versionné dans le dépôt (servi par l'app sur
/static/manuel-music-library-manager.pdf, lien depuis le tableau de bord).
Après régénération : commit + push, puis redéploiement du conteneur mlm
(stop + rm + run ; un simple restart ne recharge pas les fichiers statiques).
"""
import argparse
import json
import sys
import urllib.request
import uuid
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
SOURCE = RACINE / "docs" / "manuel.html"
CIBLE = RACINE / "src" / "mlm" / "static" / "manuel-music-library-manager.pdf"


def _html() -> str:
    if not SOURCE.exists():
        sys.exit(f"source introuvable : {SOURCE}")
    return SOURCE.read_text(encoding="utf-8")


def gotenberg_joignable(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def rendu_gotenberg(url: str, cible: Path) -> None:
    """POST multipart vers /forms/chromium/convert/html (stdlib uniquement)."""
    html = _html()
    bordure = uuid.uuid4().hex
    parties = []
    entete = (
        f"--{bordure}\r\n"
        'Content-Disposition: form-data; name="filesHtml"; filename="manuel.html"\r\n'
        "Content-Type: text/html; charset=utf-8\r\n\r\n"
    ).encode("utf-8")
    parties.append(entete + html.encode("utf-8") + f"\r\n--{bordure}--\r\n".encode("utf-8"))
    corps = b"".join(parties)
    req = urllib.request.Request(
        f"{url.rstrip('/')}/forms/chromium/convert/html",
        data=corps,
        headers={
            "Content-Type": f"multipart/form-data; boundary={bordure}",
            "Prefer": "wait=true",  # attendre la fin du rendu (PDF complet)
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            if r.status != 200:
                sys.exit(f"Gotenberg : HTTP {r.status}")
            cible.write_bytes(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"Gotenberg : HTTP {e.code} — {e.read()[:300]!r}")


def rendu_weasyprint(cible: Path) -> None:
    try:
        from weasyprint import HTML
    except ImportError:
        sys.exit("WeasyPrint absent : pip install weasyprint (ou --backend gotenberg).")
    HTML(string=_html(), base_url=str(SOURCE.parent)).write_pdf(target=str(cible))


def resume(cible: Path) -> None:
    taille = cible.stat().st_size
    pages = "?"
    try:
        from pypdf import PdfReader
        pages = len(PdfReader(str(cible)).pages)
    except Exception:
        pass
    print(f"PDF généré : {cible}")
    print(f"  taille : {taille} octets — pages : {pages}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--backend", choices=["auto", "gotenberg", "weasyprint"], default="auto")
    p.add_argument("--gotenberg", default="http://localhost:3000",
                   help="URL de l'instance Gotenberg (défaut : %(default)s)")
    p.add_argument("--out", default=None, help="chemin de sortie (défaut : la cible du dépôt)")
    args = p.parse_args()

    cible = Path(args.out) if args.out else CIBLE
    backend = args.backend
    if backend == "auto":
        if gotenberg_joignable(args.gotenberg):
            backend = "gotenberg"
            print(f"Gotenberg joignable ({args.gotenberg}) — rendu Chromium.")
        else:
            backend = "weasyprint"
            print(f"Gotenberg injoignable ({args.gotenberg}) — repli WeasyPrint.")

    if backend == "gotenberg":
        rendu_gotenberg(args.gotenberg, cible)
    else:
        rendu_weasyprint(cible)
    resume(cible)


if __name__ == "__main__":
    main()