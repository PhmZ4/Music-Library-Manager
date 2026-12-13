# Phase 5 — Module d'enrichissement MusicBrainz (F9, D1–D3)

Date : 13 décembre 2026
Déploiement : conteneur `mlm` re-créé (image v0.5), production `healthy`
Sauvegarde avant déploiement : `/home/philippe/mlm/data/backup-20261213-p5.db` (intégrité ok, 28 083 pistes)

## 1. Fonctionnalités livrées

**Nouvel onglet « Enrichir »** dans la navigation :

| Écran | Contenu |
|---|---|
| `/enrichissement` | Liste des albums éligibles (incomplets, quarantaine, sans pochette) avec 3 vues : tous / à rechercher / candidats trouvés |
| `/enrichissement/album/{id}` | Vue de comparaison : table des candidats (score, pochette), cases à cocher par champ, diff album et par piste (cellules surlignées en cas d'écart) |

**Flux** (aucune écriture sans validation humaine — cadrage §9) :
1. « Rechercher sur MusicBrainz » : requête `release:"…" AND artist:"…"` (ou accès direct par MBID si l'album en porte déjà un — D1)
2. Affichage côte à côte avec score de confiance (nb de pistes 35 % + durées 40 % + titres 25 %)
3. Validation avec sélection par champ : artiste, album, année, genre, pistes, compositeur, pochette
4. Écriture dans les fichiers (FLAC/DSF/WAV) + base + journal (source `musicbrainz`)
5. MBID dans les tags : `MUSICBRAINZ_ALBUMID` (Vorbis) / TXXX « MusicBrainz Album Id » (ID3) **toujours** à la validation ; track id seulement si le champ « pistes » (et donc le pairing) est validé
6. Pochette : téléchargée depuis Cover Art Archive, nommée d'après l'album, dans le dossier album (D3), journalisée
7. **Sortie de quarantaine** : album déplacé vers `Music/<Genre>/<Artiste>/<Album>` (repli « Divers ») — seul déplacement effectué par l'application (§9.6) ; en cas de conflit de destination : aucun déplacement, litige créé (D11)
8. Bannière « rescan LMS » déclenchée après chaque validation (setting `rescan_demande`)

**Rejet** des candidats sans écriture (`rejeter`), et re-recherche possible à tout moment (les anciens candidats passent en `obsolete`, jamais supprimés — D11).

## 2. Données en production

- **52 albums éligibles** à l'enrichissement (incomplets / quarantaine / sans pochette)
- 6 albums en quarantaine hors structure (dossiers plats `Genre/Artiste` sans sous-dossier album) — la sortie de quarantaine les normalisera vers `Genre/Artiste/Album`
- Migration de schéma exécutée sur la base de production : l'index unique `idx_enrich_uniq` ne contraint plus qu'un candidat `valide` par album (plusieurs `en_attente` permis — F9, matching ambigu)

## 3. Validation (conteneur de test isolé, volume de musique de test, zéro écriture sur la bibliothèque)

Corpus de 3 scénarios : Crooked Lines (quarantaine FLAC, 2 pistes), Samurai Samba (arbre normal, 2 pistes, sans pochette), The Wall: Live in Berlin (quarantaine, 1 piste DSF).

| Test | Résultat |
|---|---|
| Recherche combinée (titre + artiste) | ✅ 1 candidat (Crooked Lines existe bien sur MB, 17 pistes, score 34 — corpus partiel de 2 pistes, le score le reflète) |
| Rejet des candidats | ✅ statut `rejete`, aucune écriture |
| Chemin MBID direct (browse API) | ✅ 1,6 s, sans attente de débit |
| Diff côte à côte | ✅ rendu correct, cellules surlignées, cases à cocher, 300×300 affiché |
| Validation partielle (pochette seule) | ✅ MBID écrit + journalisé, **aucun** autre tag touché, pochette JPEG 300×300 posée sous le nom de l'album |
| Validation complète sur DSF (titre + année + pochette) | ✅ TALB/TDRC écrits, **TXXX MusicBrainz Album Id** écrit, pas de track id (pairing non validé), **sortie de quarantaine : dossier déplacé vers `Pop/Roger Waters/The Wall: Live in Berlin`**, chemins de base mis à jour, statuts `ok` |
| Double validation (album déjà validé) | ✅ ancien candidat `valide` → `obsolete`, nouveau `valide` |
| Journal | ✅ toutes les écritures tracées (champ, valeur, fichier, source `musicbrainz`) |
| `rescan_demande` / bannière | ✅ défini après chaque validation |
| Aucune écriture sur les originaux de la bibliothèque | ✅ (corpus en copies) |

## 4. Anomalies trouvées et corrigées pendant les tests

1. **User-Agent non ASCII** : « bibliothèque » dans le User-Agent → `UnicodeEncodeError` (les en-têtes HTTP doivent être ASCII)
2. **Détecteur « release complète » faux** : les résultats de recherche MusicBrainz contiennent déjà `artist-credit`, le code traitait donc un résultat partiel comme une release complète → 0 piste → score 0. Correction : chargement complet systématique des hits de recherche
3. **Template : `duree` appelé en fonction** alors que c'est un filtre Jinja ; et accumulation impossible dans une boucle Jinja → durée totale précalculée en Python
4. **Index unique trop restrictif** : il n'autorisait qu'UN candidat `en_attente` par album alors que F9 en requiert plusieurs → migration : unique sur `valide` seulement
5. **Backend MusicBrainz dégradé (503 « busy ») intermittent** : ajout de reprises avec backoff (3 tentatives), repli sur requête titre seul, et détection « service dégradé » (repli vide + requête combinée échouée = message d'erreur clair au lieu de « aucun candidat » trompeur)
6. **Cover Art Archive : redirect 307** vers archive.org non suivi (httpx ne suit pas par défaut) + **clés du JSON différentes** de l'attendu (`front`/`image` minuscules, pas `Front`/`Large`) — corrigé sur les deux points
7. **Double validation en échec sur l'index unique** : le candidat `valide` précédent passe désormais en `obsolete` avant de valider le nouveau
8. **Track id MBID écrit même sans validation des pistes** : risque d'écrire un id de piste faux si le pairing par position est douteux — le track id n'est maintenant écrit que si le champ « pistes » est validé

## 5. Points de vigilance

- **MB est intermittent** : le service de recherche a été dégradé plusieurs fois pendant les tests (503 répétés, récupération en quelques minutes). L'application le signale clairement ; réessayer plus tard suffit
- **Pairing par position** : si un album local est un extrait (1 piste sur 18), le pairing est trompeur et le score le signale. L'utilisateur ne doit valider « pistes » que si le diff lui semble correct
- **Pochette CAA** : la source était ici en 300×300 (limite de ce qui existe dans l'archive) ; la règle « ≤ 1000 px » est un plafond, pas un objectif

## 6. Nettoyage (à faire de votre côté — le garde-fou de la session bloque mes suppressions)

```bash
rm -rf /home/philippe/mlm-p5   # corpus de test + base de test (~550 Mo, dont 2 FLAC 34 Mo + 1 DSF 14 Mo)
```

Le conteneur de test `mlm-test` a déjà été supprimé de mon côté.
