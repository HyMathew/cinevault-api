# Identité graphique et sources

La composition reprend l'encre nocturne, le violet lavande et l’ivoire d’Auteur Edition. Les blocs montrent le rôle du Web, le service API et le choix exclusif d'adaptateur Enterprise. Les flèches décrivent les flux logiques. La réponse de santé est celle du profil académique JSON, observée par le [rejeu synthétique](http-examples.json).

- Bannière et aperçu social prévu : `banner.png`, 1280 × 640, fichier PNG sous 1 Mo.
- Source reproductible : `build-banner.py`, Pillow 13.0.0, polices Georgia, Georgia italique, Arial et Consolas. Les polices ne sont pas redistribuées.
- Architecture et contraintes : [source API universitaire](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/architecture.md).

Pour régénérer la bannière, exécuter depuis ce dossier, dans un environnement Python où Pillow 13.0.0 est installé :

```sh
python build-banner.py --fonts /chemin/vers/polices
```

Le répertoire doit contenir les fichiers `georgia.ttf`, `georgiai.ttf`, `arial.ttf`, `arialbd.ttf` et `consola.ttf` sous leur nom exact. Le fichier `banner.png` est consultable indépendamment des outils de génération.
