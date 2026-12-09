# PrixMalin

Comparateur de prix des supermarchés français. On tape un produit (« huile de tournesol », « farine »…) et PrixMalin interroge les enseignes en parallèle, puis affiche les offres de la moins chère à la plus chère, avec le prix au kilo ou au litre.

Enseignes : **Aldi**, **Carrefour**, **Courses U** (Hyper U / Super U), **Intermarché**.

> ⚠️ **Usage personnel uniquement.** Les prix proviennent des sites des enseignes. Récupérer ces données automatiquement peut être contraire à leurs conditions d'utilisation. Ne pas commercialiser sans avoir lu [docs/AUDIT.md](docs/AUDIT.md) (partie juridique) et pris conseil auprès d'un juriste.

## Fonctionnalités

- **Recherche multi-enseignes en flux** : chaque enseigne s'affiche dès qu'elle répond, avec son état (résultats, code postal requis, site indisponible…).
- **Meilleures offres** : prix le plus bas et meilleur prix au kg/L, badges promotion, tri par pertinence, prix ou prix au kg/L, filtres par enseigne.
- **Liste de courses** : total estimé par enseigne et enseigne la moins chère pour le panier complet.
- **Historique des prix** : un relevé par produit et par jour, affiché en graphique.
- **Localisation** : code postal (avec nom de la commune) ou géolocalisation, gardé dans le navigateur de chaque utilisateur.
- **Application installable (PWA)** : mode sombre, interface mobile, consultable hors ligne (les prix nécessitent une connexion).
- **Fiabilité** : cache de 6 h, relances automatiques, mise en pause d'une enseigne qui bloque, suivi de santé des enseignes.
- **Sécurité** : politique CSP stricte, limitation du nombre de requêtes par IP, réglages serveur protégés par jeton.

## Démarrage rapide

Prérequis : **Python 3.11 ou plus récent**.

- **Windows** : double-cliquer sur `lancer.bat`.
- **Linux / macOS** : `./lancer.sh`

Ces scripts créent l'environnement virtuel, installent les dépendances et Chromium, puis lancent le serveur sur <http://localhost:8000>.

Installation manuelle :

```bash
python -m venv venv
source venv/bin/activate            # Windows : venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
python -m backend.main
```

## Docker

```bash
docker build -t prixmalin .
docker run -d --name prixmalin -p 8000:8000 -v prixmalin-data:/data prixmalin
```

L'image tourne en mode `production` avec un utilisateur non root ; les données (base SQLite, sessions navigateur) sont dans le volume `/data`.

## Configuration

Tous les réglages se font par variables d'environnement préfixées par `PRIXMALIN_`, ou dans un fichier `.env` à la racine (voir [.env.example](.env.example), qui documente chaque réglage). Les principaux :

| Variable | Défaut | Rôle |
|---|---|---|
| `PRIXMALIN_ENV` | `development` | `production` : HSTS, réglages serveur protégés |
| `PRIXMALIN_HOST` / `PRIXMALIN_PORT` | `127.0.0.1` / `8000` | Adresse d'écoute |
| `PRIXMALIN_DATA_DIR` | `./data` | Base SQLite et sessions navigateur |
| `PRIXMALIN_ENABLED_STORES` | toutes | Enseignes actives (`aldi,carrefour,coursesu,intermarche`) |
| `PRIXMALIN_CACHE_TTL_SECONDS` | `21600` | Durée du cache (6 h) |
| `PRIXMALIN_RATE_LIMIT_PER_MINUTE` | `30` | Recherches par minute et par IP |
| `PRIXMALIN_ADMIN_TOKEN` | — | Jeton pour modifier les réglages du serveur |
| `PRIXMALIN_TRUST_PROXY_HEADERS` | `false` | À activer derrière un reverse proxy |
| `PRIXMALIN_BROWSER_CHANNEL` | — | `chrome` ou `msedge` pour utiliser un navigateur installé |

## État des enseignes

| Enseigne | Méthode | Code postal |
|---|---|---|
| Aldi | API de recherche publique du site (repli navigateur) | Non (prix nationaux) |
| Carrefour | Navigateur (Playwright) | Conseillé |
| Courses U | Navigateur, magasin choisi d'après le code postal | **Obligatoire** |
| Intermarché | Navigateur, magasin choisi d'après le code postal | **Obligatoire** |

Carrefour, Courses U et Intermarché sont protégés par des services anti-robot (Cloudflare, DataDome). Depuis un serveur hébergé (adresse IP de centre de données), ils sont souvent bloqués : l'application l'indique clairement et met l'enseigne en pause quelques minutes au lieu de faire attendre l'utilisateur. Depuis un ordinateur personnel, les résultats sont bien meilleurs ; en cas de blocage, essayer `PRIXMALIN_BROWSER_CHANNEL=chrome` ou `PRIXMALIN_BROWSER_HEADLESS=false`.

Le lien **État des enseignes**, en bas de l'interface (et `GET /api/status`), indique le taux de réussite de chaque enseigne sur 24 h : c'est le premier endroit à regarder si une enseigne ne renvoie plus rien (sélecteurs à mettre à jour après une refonte du site).

## API

Documentation interactive : <http://localhost:8000/api/docs>.

| Méthode | Route | Rôle |
|---|---|---|
| `GET` | `/api/search?q=…&stores=…&postal_code=…&refresh=…` | Recherche multi-enseignes |
| `GET` | `/api/search/stream?q=…` | Même recherche en flux NDJSON (`start`, un `store` par enseigne, `done`) |
| `POST` | `/api/basket/compare` | Coût d'une liste de courses par enseigne |
| `GET` | `/api/products/{id}/history` | Historique de prix d'un produit |
| `GET` | `/api/stores` | Enseignes disponibles |
| `GET` | `/api/status` | Santé des enseignes (24 h) |
| `GET` | `/api/geo/communes?postal_code=…` | Communes d'un code postal |
| `GET` | `/api/geo/reverse?lat=…&lon=…` | Code postal à partir de coordonnées |
| `GET` | `/api/config/stores` | Configuration du serveur |
| `POST` | `/api/config/location` | Code postal par défaut du serveur (administrateur) |
| `GET` | `/api/health` | Sonde de disponibilité |

Les erreurs sont renvoyées en JSON (`{"detail": "…"}`) avec un message en français.

## Développement

```bash
pip install -r requirements-dev.txt
python -m pytest          # tests (hors ligne : ni réseau ni navigateur)
ruff check .              # qualité du code
```

L'intégration continue (GitHub Actions) lance le lint et les tests sous Python 3.11 et 3.13, puis construit et teste l'image Docker.

```
backend/
├── main.py            application FastAPI (API + interface, middlewares)
├── api.py             routes /api
├── config.py          réglages (PRIXMALIN_*, .env)
├── database.py        SQLite : cache, historique des prix, suivi des enseignes, migrations
├── errors.py          messages d'erreur en français
├── security.py        en-têtes de sécurité, limitation de débit, journal des requêtes
├── models.py          modèles de données (Pydantic)
├── scrapers/
│   ├── base.py        interface commune et erreurs typées
│   ├── aldi.py        API de recherche d'Aldi (repli navigateur)
│   ├── retail.py      socle des enseignes rendues par navigateur
│   ├── carrefour.py · coursesu.py · intermarche.py
│   ├── browser.py     pool de navigateurs Playwright, détection des pages anti-robot
│   ├── parsing.py     prix, quantités, prix au kg/L, JSON-LD
│   └── registry.py    enseignes actives
└── services/
    ├── search.py      orchestration : cache, relances, disjoncteur, flux, panier
    ├── relevance.py   pertinence des résultats
    ├── location.py    code postal, géocodage (Géoplateforme IGN)
    └── monitoring.py  santé des enseignes
frontend/              interface (HTML, CSS, modules JavaScript, service worker, icônes)
tests/                 tests automatisés (pytest)
```

## Mise en production

- Placer l'application derrière un reverse proxy HTTPS (Caddy, nginx, Traefik) et définir `PRIXMALIN_ENV=production` et `PRIXMALIN_TRUST_PROXY_HEADERS=true`.
- Définir `PRIXMALIN_ADMIN_TOKEN` pour pouvoir modifier les réglages du serveur.
- Une seule instance à la fois : le cache de requêtes en cours et la limitation de débit sont en mémoire (voir la feuille de route dans [docs/AUDIT.md](docs/AUDIT.md) pour passer à plusieurs instances).
- Sauvegarder le dossier de données (`/data` dans Docker).
