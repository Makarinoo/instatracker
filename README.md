# InstaTracker

Suivi **local** de tes abonnés et abonnements Instagram : qui t'a suivi, qui s'est désabonné, qui ne te suit pas en retour. Tout reste sur ton ordinateur.

![Tableau de bord en mode démo](docs/apercu.png)

*Capture en mode démo : compte et abonnés fictifs.*

## Fonctionnalités

- **Scans et historique** : chaque scan lit tes listes d'abonnés et d'abonnements, puis les compare au scan précédent (nouveaux abonnés, désabonnements, comptes disparus).
- **Relations** : mutuels, comptes qui ne te suivent pas en retour, comptes que tu ne suis pas en retour, « follow / unfollow ».
- **Analyses** : abonnés fantômes et meilleurs fans, comparaison de deux profils, export CSV.
- **Import** de l'export officiel Instagram (« Exporter vos informations »).
- **Windows** : scan automatique quotidien (Planificateur de tâches) et notifications.

## Lancer

Il faut **Python 3.12 ou plus récent**. Au premier lancement, le script crée un environnement `.venv` et installe les dépendances.

| Système | Application | Mode démo (faux compte, rien n'est envoyé à Instagram) |
|---|---|---|
| Windows | double-clic sur `start.bat` | `start.bat --demo` |
| Linux / macOS | `./start.sh` | `./start.sh --demo` |

L'interface s'ouvre dans le navigateur sur `http://127.0.0.1:8765` (8766 en démo). Le bouton de connexion ouvre une fenêtre Instagram : tu te connectes normalement, InstaTracker garde la session en local.

Options : `python -m instatracker [--demo] [--port N] [--no-browser]`.

## Tes données

- Tout est stocké dans le dossier `data/` : base SQLite, session Instagram, photos de profil, journaux.
- **Ne partage jamais `data/`** : il contient ta session Instagram, qui donne accès à ton compte. Il est exclu du dépôt par `.gitignore`.
- Le serveur n'écoute que sur ta machine (`127.0.0.1`).

## À savoir

- Projet personnel, **non affilié à Instagram ni à Meta**. Il utilise l'API web d'Instagram avec ta propre session, en lecture seule.
- Les requêtes sont espacées comme un humain, mais Instagram peut quand même limiter ou bloquer un compte qui scanne trop souvent. Un scan par jour suffit. Utilise-le à tes risques.
- Les profils privés que tu ne suis pas ne peuvent pas être scannés.

## Licence

[MIT](LICENSE) © 2026 Makarin0
