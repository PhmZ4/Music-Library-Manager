# 04 — Protocole d'audit WAV (confirmation de D8)

Document de travail de la phase 0. Objectif : inspecter un échantillon représentatif des fichiers WAV de la bibliothèque et **confirmer ou corriger** la politique de tags WAV (D8) avant de coder le gestionnaire de tags. Son livrable est une section « Politique WAV validée » qui sera reportée dans le cadrage (ou un ADR dans `docs/decisions/` si elle corrige D8).

## 1. Rappel de l'hypothèse à tester (D8)

- Écrire les métadonnées WAV en **chunk ID3v2**
- Utiliser **BWF/BEXT** seulement s'il existe déjà sur le fichier (on ne le crée pas)
- Pochette : chunk ID3 (frame APIC)
- MBID : chunk ID3 (frame TXXX)

## 2. Constitution de l'échantillon

Critères : couvrir les **origines distinctes** des fichiers (mastering, conversions, enregistrements maison, extractions éventuelles). Taille : 30 à 50 fichiers minimum, sélectionnés comme suit :

1. Inventaire automatique des WAV de la bibliothèque : répartition par dossier de genre, par taille, par année (champ tag si présent, sinon mtime)
2. Sélection stratifiée : au moins 3 fichiers par genre présent, en privilégiant les dossiers sans tag détecté (cas limite probable)
3. Ajout manuel par l'utilisateur de 3 à 5 fichiers qu'il sait atypiques

L'inventaire automatique est un script Python (`src/mlm/tools/wav_audit.py`, écrit en phase 0, commité dans le dépôt) — il sert aussi à valider la lecture `mutagen` sur le format WAV réel.

## 3. Questions que l'audit doit trancher, fichier par fichier

| # | Question | Outil | Impact sur la politique |
|---|---|---|---|
| Q1 | Y a-t-il des tags ? Si oui, quel(s) bloc(s) : chunk ID3v2, BWF/BEXT, liste de chunks, APEv2, autres ? | `python -m mutagen <f>` + `ffprobe -show_format` + dump des chunk IDs (`xxd` / script) | Fixe le standard d'écriture par origine |
| Q2 | Les champs nommés comment (ID3 : TIT2/ART/TAL/TCON/TYER/TSSE, TXXX ; BWF : description, artist…) ? | décodage `mutagen` | Table de correspondance champ → tag, par bloc |
| Q3 | Y a-t-il des fichiers avec **plusieurs blocs de tags** (ex. ID3 + BEXT) ? | dump des chunks | Fixe la règle de priorité en lecture/écriture |
| Q4 | Y a-t-il des BEXT déjà présents (fichiers BWF d'origine broadcast/mastering) ? | présence du chunk `bext` | Confirme l'exception D8 « BEXT seulement s'il existe déjà » |
| Q5 | Les en-têtes WAV sont-ils cohérents (format PCM, sample rate, bit depth, mono/stéréo) ? | `ffprobe` | Alimente le catalogue (format, échantillonnage, profondeur) ; détecte les anomalies |
| Q6 | Y a-t-il des WAV qui sont en réalité du DSD (format DSD/PCM hybride) ou des conteneurs exotiques ? | dump des headers | Détecte les cas hors périmètre à signaler |
| Q7 | Une écriture ID3v2 de test (sur **copie**) est-elle lisible par `mutagen`, `ffprobe` et LMS ? | test sur copie de travail | Valide la chaîne d'écriture bout en bout |

## 4. Méthode (sécurité d'abord)

1. **Aucune écriture sur les fichiers originaux.** Toutes les expérimentations (Q7) se font sur des **copies** dans `/data/audit/`, supprimées après
2. Les copies de travail sont horodatées et listées dans le rapport pour contrôle
3. L'audit produit **uniquement** : un rapport markdown + la table de correspondance des champs
4. Durée estimée : une demi-journée (script d'inventaire + revue de l'échantillon)

## 5. Livrable

`docs/architecture/04-rapport-audit-wav.md` (créé à la phase 0, commité) contenant :

1. **Synthèse** : distribution des blocs de tags observés (counts), origines identifiées
2. **Table de correspondance** : champ logique (titre, artiste, album, genre, année, compositeur, pochette, MBID) → tag par bloc présent, avec la priorité retenue en lecture
3. **Politique WAV validée** : version confirmée ou corrigée de D8, avec :
   - standard d'écriture par origine observée
   - règle de priorité en cas de multi-blocs
   - exception BEXT (confirmée/ajustée)
4. **Cas limites** : fichiers sans tag, fichiers G6 (hors périmètre), fichiers illisibles — avec décision de traitement (marquer « incomplet », signaler, ignorer)
5. **Décision finale** : D8 confirmée telle quelle, ou proposition de correction → **validation humaine obligatoire** avant report dans le cadrage (même principe que F9 : aucune modification du périmètre sans accord)

## 6. Critère de sortie

La politique WAV est **figée** quand : la table de correspondance couvre tous les fichiers de l'échantillon, l'écriture de test (Q7) est validée, et la décision finale est signée dans le rapport. Le gestionnaire de tags (phase 3) ne sera codé qu'après ce figement — c'est le seul blocage de la phase 0 sur les autres livrables.
