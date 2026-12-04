# D03.1a — Import incrémental des références

[Registre D03–D04](https://github.com/dbrouste/Bat-Lab-Control/blob/main/docs/experiments/D03-D04.md).

L'import existant `update_dataset.py` conserve les membres d'un corpus figé.
Le nouvel outil prépare un inventaire versionné des nouvelles références,
sans modifier les JSON, WAV, corpus historiques ou partitions existantes.
Il réutilise leurs contrôles de format, de trajectoire, de chemin et de hash.
Aucun détecteur ni calcul acoustique n'est exécuté.

```powershell
python tools/import_references.py --source "D:\Enregistrements" `
  --annotation "D:\Enregistrements\session_a\session_a.json" `
  --annotation "D:\Enregistrements\session_b\session_b.json" `
  --excluded-manifest "D:\CorpusHistorique\manifest.csv" `
  --output "D:\Resultats\inventory-v1.json"
```

Fournir seulement les JSON autorisés : aucune recherche récursive implicite.
L'option `--excluded-manifest` doit désigner le manifeste historique lors de
D03.1b : les sessions et chemins `test` sont exclus avant lecture des annotations
ou hash audio ; les copies audio sont exclues par leur empreinte connue.
Un manifeste absent ne protège pas contre la sélection accidentelle du test.
Les chemins source du manifeste doivent correspondre à la racine actuelle ;
une relocation nécessite une réconciliation préalable. Aucun WAV du corpus
historique n'est ouvert. Un inventaire antérieur contenant une référence réservée
est refusé et doit être réconcilié séparément.

Pour réimporter, fournir `--previous D:\Resultats\inventory-v1.json` et un
**nouveau** chemin de sortie. Les entrées non sélectionnées sont conservées,
jamais considérées comme supprimées. La racine source doit rester identique.
Un rejet conserve la dernière version admise de cette entrée s'il en existe une ;
le rapport des rejets doit donc être résolu avant tout gel de cohorte.

## Contrat `d03-inventory-v1`

- Identité WAV : hash du chemin relatif sous la racine stable. Identité référence :
  hash de cette identité et du `chirp_id` typé de l'annotateur. Une référence sans
  identifiant stable est rejetée explicitement, sans fabriquer une identité
  sensible aux déplacements de points.
- Révision : hash canonique des trajectoires manuelles validées et de leur
  couverture. Les changements de rang harmonique ou d'annotations automatiques
  ne comptent pas comme une correction géométrique. L'empreinte du JSON complet
  conserve aussi la provenance exacte. Le remplacement audio au même chemin
  est rejeté ; il nécessite une réconciliation explicite.
- Couverture : `partial` par défaut pour les positifs ; `exhaustive` seulement
  avec `annotation_exhaustive=true` ; `negative` seulement avec
  `review_status=no_chirp`. Un JSON purement négatif est accepté. Une entrée
  vide sans couverture explicite est rejetée, jamais transformée en négatif.
  Un négatif contenant un chirp manuel, même en attente, est contradictoire.
- Les duplications audio sont regroupées par SHA-256 dans `duplicates` avec
  une identité canonique déterministe. Les chemins et annotations des copies
  sont conservés pour résoudre d'éventuelles contradictions, pas comptés comme
  sessions indépendantes. Deux JSON revendiquant le même WAV sont refusés.
- Points finis, temps croissants et non négatifs, fréquences positives et unités
  ms/kHz sont exigés. Les contrôles acoustiques durée WAV/Nyquist ne sont pas
  faits ici ; ils relèvent de l'audit des références. Les rejets contiennent
  les raisons, les résumés comptent ajouts/modifications/inchangés/conservés,
  doublons et exclusions.

Toutes les entrées restent `partition=unassigned`. L'instantané contient les
trajectoires exactes, les versions et les empreintes, mais ne copie pas l'audio.
Ce format est un inventaire de préparation, pas le `manifest.csv` accepté par
le benchmark historique. D03.1b vérifiera les sources réelles et leur complétude ;
D03.1c produira les cohortes indépendantes avant toute optimisation.
Les fichiers produits contiennent des chemins et annotations privés : ne pas
les committer dans le dépôt public.

Vérification synthétique :

```powershell
python -m pytest -q tests/test_incremental_import.py tests/test_dataset_builder.py tests/test_dataset_refresh.py tests/test_frozen_dataset.py
```
