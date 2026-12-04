# A02 — Scores par chirp et contrat d’échange

[Feuille de route D03–D04](https://github.com/dbrouste/Bat-Lab-Control/blob/main/docs/experiments/D03-D04.md) · [Suivi Lab #66](https://github.com/dbrouste/Bat-Chirp-Laboratory/issues/66)

```powershell
python -m laboratory.chirp_scores tests/fixtures/a02_scores.json chemin-sortie
```

L’exemple synthétique donne quatre lignes (H1, H2 × baseline, candidat).
Le CSV et le JSON sont à conserver ensemble. Cette commande accepte aussi
un export du benchmark conforme au format d’entrée ci-dessous. Elle travaille
sur les associations et trajectoires fournies, sans ouvrir ni analyser les WAV.

## Méthodes

| Mesure | Méthode v1 |
| --- | --- |
| Suivi | 20 temps uniformes sur la référence manuelle, extrémités incluses. Géométrie canonique `square_normals_v1`, intersections ordonnées. `C` est la fraction couverte. `Q` est la moyenne de `exp(-(distance/T)^2)` sur les normales couvertes. `score_follow = 100 × C × Q`. |
| Début et fin | Deltas auto − manuel en ms et kHz entre les premiers ou derniers sommets. Distance brute `hypot(10 × delta_t_ms, delta_f_khz)` en kHz équivalents, selon `DT_REF=0,5 ms` et `DF_REF=5 kHz`. Chaque score vaut `100 × exp(-(distance/T)^2)`. Un delta temporel positif indique un début tardif ou une fin prolongée. |
| Écart fréquentiel à temps égal | Moyenne des écarts absolus sur 20 temps uniformes de l’intervalle temporel commun. Interpolation linéaire de chaque polyligne. |
| Prolongement | Durées avant le début et après la fin manuels. Pour la queue droite, on coupe la polyligne à l’instant de fin manuel puis on mesure la longueur dans le repère carré. Le rayon de référence utilise la corde sur les derniers 15 % de longueur manuelle. Un segment est conforme quand ses deux extrémités restent dans le couloir de largeur `±T` et devant la fin du manuel, avec une orientation à ±20° du rayon. La pénalité est la longueur non conforme divisée par la somme des longueurs du manuel et de la queue. `score_follow_with_extension = score_follow × (1 − pénalité)`. |
| Pic d’Evidence | L’entrée fournit les échantillons de la même carte d’Evidence, échantillonnée sur la trajectoire manuelle de chaque harmonique. Le pic est pris parmi les valeurs finies au premier instant en cas d’égalité. Une série sans échantillon positif rend la mesure indisponible. Les fréquences manuelle et auto sont interpolées linéairement à cet instant. L’auto hors intervalle reçoit `hors_couverture` et son écart reste vide. |

La tolérance `T=3 kHz_eq`, le barème exponentiel d’extrémité et la règle
de prolongement sont des choix exploratoires v1. Pour D04, utiliser les
**distances brutes** de début et fin pour classer les configurations. La
normalisation canonique du suivi dépend de la référence. Celle des deux
extrémités est fixe.

## Entrée benchmark

Voir [l’exemple complet](../tests/fixtures/a02_scores.json).

- `source` décrit le corpus, la version de la carte d’Evidence et la politique
  d’appariement. Fournir les versions et empreintes d’entrée connues.
- `configurations` fournit un `configuration_id` par run comparé, le commit
  du détecteur et les paramètres. Utiliser les mêmes références pour toutes
  les configurations.
- `references` fournit les identifiants WAV/session/manuel, la partition et
  le chemin relatif WAV normalisé avec séparateurs `/`. Le chemin se résout
  sous la racine WAV choisie à l’ouverture. `manual_points` contient les
  sommets exacts `[temps_ms, fréquence_kHz]` strictement croissants en temps.
  `evidence_samples` contient des couples `[temps_ms, evidence]`, avec
  `null` pour un échantillon indisponible. Le SNR, le groupe, le rang et la
  confiance harmonique sont renseignés par le producteur quand disponibles.
- `associations` fournit un résultat explicite par clé
  `(wav_id, manual_id, configuration_id)`. `matched` requiert un `auto_id`
  et les sommets `auto_points`. `tracking_failed` conserve l’identifiant
  du candidat. `unmatched` et `evaluation_failed` permettent d’indiquer
  `match_reason`. `fragment_count` est facultatif.
- Le benchmark DSP actuel apparie par WAV avec une affectation temps–fréquence
  un-à-un. Le contrat conserve ses associations. Il rejette les doublons de
  références ou de résultats, la réutilisation d’une même identité auto dans
  le même WAV et run et les associations entre rangs harmoniques connus
  différents. Le producteur attribue des identités stables à chaque
  trajectoire, y compris aux harmoniques d’un même candidat.

Le rapport standard du benchmark DSP contient actuellement un index de candidat
et des mesures agrégées. L’alimentation de ce contrat depuis un run réel
requiert la capture des trajectoires et d’Evidence au moment du benchmark.

## Lecture pour l’Analyser

`chirp_scores.csv` est en UTF-8 et trié par score de suivi croissant.
Un manqué reçoit un score de suivi de 0 et des valeurs d’extrémité vides.
Une évaluation en erreur laisse aussi le score vide. Un match sans normale
couverte peut conserver des distances d’extrémité. Un champ vide indique une
mesure indisponible. Les taux d’appariement du JSON sont par configuration et
restent vides si une évaluation a échoué.

`chirp_trajectories.json` donne le schéma `chirp_scores_v1`, les unités, les
versions, les paramètres, le SHA-256 du CSV et les trajectoires exactes.
Joindre CSV et JSON sur `(wav_id, manual_id, configuration_id)` puis
rapprocher baseline et candidat sur `(wav_id, manual_id)`. Vérifier le
SHA-256 du CSV avant d’associer les lignes aux polylignes. Un lecteur peut
trouver la position à ouvrir grâce à `wav_path` et `manual_start_ms`.
L’import dans la fenêtre de diagnostic et la revue graphique sont suivis
en D04.2a et D04.2b.
