# TODO — Bat-Chirp-Laboratory

## Benchmark des annotations manuelles et automatiques

- [ ] Exporter un `chirp_scores.csv` avec une ligne par chirp manuel validé. Inclure le chemin relatif du WAV, le temps de début manuel, les identifiants manuel et auto, le statut apparié ou manqué, le SNR manuel et la fragmentation. Préserver les harmoniques distinctes lors de l’appariement.
- [ ] Exporter trois scores distincts, chacun sur 100. Définir et documenter le barème des deux scores d’extrémité.
  1. **Suivi** — comparer les trajectoires le long des 20 normales locales de la [spécification géométrique](docs/SPEC_Benchmark_Chirps_Geometrie_v0.1.md). Le score de base 100 × C × Q combine la couverture et la qualité du suivi sur les points couverts. Exporter aussi (C) et (Q).
  2. **Début** — mesurer la distance entre le premier point manuel et le premier point automatique dans le même repère temps–fréquence normalisé.
  3. **Fin** — mesurer la distance entre le dernier point manuel et le dernier point automatique dans ce même repère.
  Pour un chirp manqué, indiquer le statut manqué, attribuer 0 au score de suivi et laisser vides les scores d’extrémité et les erreurs sans mesure. Exporter la pénalité de prolongement comme indicateur distinct.
- [ ] Exporter la médiane et le P90 des écarts perpendiculaires, le biais perpendiculaire signé, l’erreur fréquentielle absolue à temps égal (kHz), les écarts signés de début et de fin (ms) et la longueur du prolongement non conforme.
- [ ] Au maximum d’évidence sur la trajectoire manuelle, exporter le temps du pic (ms), les fréquences manuelle et automatique au même instant (kHz) et leur écart signé auto − manuel (kHz). Pour comparer plusieurs runs sur les mêmes références, fixer la carte d’évidence utilisée pour localiser le pic. Interpoler la trajectoire automatique à cet instant si elle le couvre. Sinon, signaler que le pic est hors couverture et laisser la fréquence automatique et l’écart vides.
- [ ] Trier par défaut du score de suivi le plus faible au plus élevé. Permettre le tri par score de début ou de fin dans le CSV. Conserver un identifiant manuel stable entre les runs et enregistrer le commit du détecteur, la configuration, le corpus et la version du protocole.
- [ ] Ajouter au rapport des scores une page de revue visuelle en grille 5 × 5. Répartir les 25 exemples sur cinq plages du score de suivi, classées du plus faible au plus élevé, avec une sélection reproductible. Dans chaque vignette, superposer les trajectoires manuelle et automatique sur le spectrogramme et afficher les scores de suivi, de début et de fin ainsi que l’identifiant du chirp. Inclure, lorsqu’ils sont disponibles, des cas où les trois scores divergent, par exemple un bon suivi avec une fin mal placée. Si le lot est trop petit, indiquer les places sans exemple et éviter les doublons.
- [ ] Vérifier l’export sur des cas de calibration représentatifs comprenant un suivi identique, un décalage fréquentiel, une trajectoire tronquée, un prolongement aligné, une dérive en fin de trajectoire et un chirp manqué.

Suivi de l’implémentation dans [l’issue #66](https://github.com/dbrouste/Bat-Chirp-Laboratory/issues/66).
