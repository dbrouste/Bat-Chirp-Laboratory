# TODO — Bat-Chirp-Laboratory

## Benchmark des annotations manuelles et automatiques

- [ ] Exporter un `chirp_scores.csv` avec une ligne par chirp manuel validé. Inclure le chemin relatif du WAV, le temps de début manuel, les identifiants manuel et auto, le statut apparié ou manqué, le SNR manuel et la fragmentation. Préserver les harmoniques distinctes lors de l’appariement.
- [ ] Calculer le [score géométrique de référence](docs/SPEC_Benchmark_Chirps_Geometrie_v0.1.md) sur 100. Appliquer les 20 normales locales et exporter la couverture, la qualité du suivi sur les points couverts et la pénalité de prolongement. Attribuer 0 aux chirps manqués et laisser vides les erreurs qui ne peuvent pas être mesurées.
- [ ] Exporter la médiane et le P90 des écarts perpendiculaires, le biais perpendiculaire signé, l’erreur fréquentielle absolue à temps égal (kHz), les écarts signés de début et de fin (ms) et la longueur du prolongement non conforme.
- [ ] Trier les lignes du score le plus faible au plus élevé. Conserver un identifiant manuel stable entre les runs et enregistrer le commit du détecteur, la configuration, le corpus et la version du protocole.
- [ ] Vérifier l’export sur des cas de calibration représentatifs comprenant un suivi identique, un décalage fréquentiel, une trajectoire tronquée, un prolongement aligné, une dérive en fin de trajectoire et un chirp manqué.

Suivi de l’implémentation dans [l’issue #66](https://github.com/dbrouste/Bat-Chirp-Laboratory/issues/66).
