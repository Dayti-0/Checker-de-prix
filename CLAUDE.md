# PrixMalin - Comparateur de prix supermarchés français

## Objectif

Application web permettant de comparer les prix de produits alimentaires courants entre différents supermarchés français. L'utilisateur entre simplement un nom de produit (ex: "Huile de tournesol", "Farine", "Eau", "Vinaigre") et l'app affiche les prix trouvés chez chaque enseigne, triés du moins cher au plus cher.

## Enseignes cibles

| Enseigne | URL de recherche | Méthode | Notes |
|----------|-----------------|---------|-------|
| **Aldi** | `https://www.aldi.fr/recherche.html?query={query}` | API de recherche Algolia du site (repli Playwright) | Prix nationaux, pas de sélection de magasin nécessaire |
| **Carrefour** | `https://www.carrefour.fr/s?q={query}` | Playwright (Cloudflare 403) | Peut nécessiter un magasin pour les prix locaux |
| **Courses U** (Hyper U / Super U) | `https://www.coursesu.com/recherche?q={query}` | Playwright | **Prix visibles uniquement après sélection d'un magasin** — nécessite de configurer un magasin via cookie/session |
| **Intermarché** | `https://www.intermarche.com/recherche/{query}` | Playwright | **Prix liés au magasin sélectionné** — même contrainte que Courses U |

## Architecture technique

### Stack recommandé

- **Backend** : Python 3.11+
- **Scraping** : Playwright (async) — tous les sites utilisent du rendu JS ou du Cloudflare
- **API** : FastAPI
- **Frontend** : Interface web simple (HTML/CSS/JS ou React)
- **Base de données** : SQLite (stockage produits, prix historiques, magasins)
- **Cache** : Cache fichier ou Redis pour éviter de re-scraper trop souvent (TTL ~6h)

### Structure du projet

```
Checker-de-prix/
├── CLAUDE.md
├── README.md                 # Documentation utilisateur (FR)
├── requirements.txt          # Dépendances d'exécution (bornées)
├── requirements-dev.txt      # + pytest, ruff
├── pyproject.toml            # Configuration pytest et ruff
├── Dockerfile / .dockerignore
├── .env.example              # Tous les réglages PRIXMALIN_* documentés
├── lancer.bat / lancer.sh    # Installation + lancement (Windows / Linux, macOS)
├── .github/workflows/ci.yml  # Lint, tests (Python 3.11 et 3.13), image Docker
├── docs/AUDIT.md             # Audit, limites connues, feuille de route
├── backend/
│   ├── main.py               # Application FastAPI (API + front, middlewares, cycle de vie)
│   ├── api.py                # Routes /api
│   ├── config.py             # Réglages (pydantic-settings, PRIXMALIN_*, .env)
│   ├── database.py           # SQLite : cache, historique des prix, suivi des scrapers, migrations
│   ├── errors.py             # Messages d'erreur en français
│   ├── security.py           # En-têtes de sécurité, limitation de débit, journal des requêtes
│   ├── logging_config.py
│   ├── models.py             # Modèles Pydantic
│   ├── scrapers/
│   │   ├── base.py           # BaseScraper, SearchContext, erreurs typées (blocked, location_required…)
│   │   ├── aldi.py           # API Algolia + repli navigateur
│   │   ├── retail.py         # Socle commun Carrefour / Courses U / Intermarché
│   │   ├── carrefour.py, coursesu.py, intermarche.py
│   │   ├── browser.py        # Pool Playwright (thread dédié), détection des pages anti-robot
│   │   ├── parsing.py        # Prix, quantités, prix au kg/L, JSON-LD, état embarqué
│   │   └── registry.py       # Enseignes actives
│   └── services/
│       ├── search.py         # Cache, single flight, relances, disjoncteur, flux NDJSON, panier
│       ├── relevance.py      # Pertinence (3 niveaux)
│       ├── location.py       # Code postal par défaut, géocodage (IGN)
│       └── monitoring.py     # Santé des enseignes
├── frontend/
│   ├── index.html, style.css
│   ├── js/                   # Modules ES (app, api, list, chart, dom, format, storage)
│   └── sw.js, manifest.webmanifest, icons/   # PWA
└── tests/                    # pytest, hors ligne (aucun réseau ni navigateur réel)
```

## Fonctionnalités

### V1 - MVP

1. **Recherche simple** : L'utilisateur tape un nom de produit → les scrapers cherchent en parallèle sur chaque enseigne
2. **Affichage comparatif** : Tableau/cartes montrant pour chaque enseigne les résultats trouvés avec :
   - Nom du produit
   - Prix (€)
   - Prix au kg/L si disponible
   - Image du produit si disponible
   - Lien direct vers la page produit
3. **Tri** : Par prix croissant par défaut
4. **Liste de courses** : Pouvoir ajouter plusieurs produits et voir le total par enseigne
5. **Configuration lieu** : Entrer un code postal pour paramétrer les magasins de proximité (surtout pour Courses U et Intermarché)

### V2 - Améliorations

- Historique des prix (graphique d'évolution)
- Notifications si un prix baisse
- Suggestions de produits similaires moins chers
- Mode panier : calculer où faire ses courses pour le panier le moins cher globalement

## Détails d'implémentation des scrapers

### Pattern commun (BaseScraper)

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass

@dataclass
class ScrapedProduct:
    name: str
    price: float | None          # Prix en euros
    price_per_unit: str | None   # Ex: "2,50 €/kg"
    image_url: str | None
    product_url: str
    store_name: str

class BaseScraper(ABC):
    @abstractmethod
    async def search(self, query: str) -> list[ScrapedProduct]:
        """Recherche un produit et retourne la liste des résultats."""
        pass
    
    @abstractmethod
    async def setup_location(self, postal_code: str) -> bool:
        """Configure le magasin le plus proche pour cette enseigne."""
        pass
```

### Aldi (le plus simple)

- URL : `https://www.aldi.fr/recherche.html?query={query}`
- Les prix sont **nationaux** (pas de variation par magasin)
- **Implémenté** : appel direct de l'API de recherche Algolia utilisée par le site (clé publique,
  redécouverte automatiquement dans les scripts du site si elle change), repli sur le rendu
  navigateur si l'API ne répond plus.

### Carrefour

- URL : `https://www.carrefour.fr/s?q={query}`
- Renvoie 403 sans headers/cookies appropriés
- **Stratégie** : Playwright en mode headed ou avec `stealth` plugin pour contourner Cloudflare
- Alternative : intercepter les requêtes API internes (XHR) qui renvoient du JSON structuré — plus fiable si on identifie l'endpoint

### Courses U

- URL : `https://www.coursesu.com/recherche?q={query}`
- **Les prix ne s'affichent qu'après sélection d'un magasin**
- Nécessite de persister un cookie/session de magasin
- **Stratégie** : 
  1. Naviguer vers la page d'accueil
  2. Sélectionner un magasin via le sélecteur de magasin (code postal)
  3. Sauvegarder le contexte navigateur (cookies)
  4. Réutiliser ce contexte pour les recherches suivantes

### Intermarché

- URL : `https://www.intermarche.com/recherche/{query}`
- Même contrainte que Courses U — prix liés au magasin
- **Stratégie** : Similaire à Courses U, configurer le magasin puis scraper

## Gestion de la géolocalisation

```python
# L'utilisateur entre son code postal au premier lancement
# Le système identifie les magasins les plus proches pour chaque enseigne

# Pour Aldi : pas nécessaire (prix nationaux)
# Pour Carrefour : optionnel mais recommandé  
# Pour Courses U : OBLIGATOIRE pour voir les prix
# Pour Intermarché : OBLIGATOIRE pour voir les prix

# Stocker la config dans SQLite ou un fichier JSON local
{
    "postal_code": "34000",
    "stores": {
        "coursesu": {"store_id": "xxx", "store_name": "Super U Montpellier"},
        "intermarche": {"store_id": "yyy", "store_name": "Intermarché Montpellier"},
        "carrefour": {"store_id": "zzz", "store_name": "Carrefour Montpellier"}
    }
}
```

## Robustesse et bonnes pratiques

### Anti-détection

- Utiliser `playwright-stealth` pour éviter la détection bot
- Varier les user-agents
- Ajouter des délais aléatoires entre les requêtes (1-3s)
- Ne pas scraper plus d'une fois par produit par 6h (cache)
- Réutiliser les contextes navigateur (cookies persistants)

### Gestion d'erreurs

- Si un scraper échoue, afficher les résultats des autres (dégradation gracieuse)
- Retry avec backoff exponentiel (max 2 retries)
- Logger les erreurs pour debug
- Timeout par scraper : 15 secondes max

### Performance

- Lancer les scrapers en **parallèle** (asyncio.gather)
- Cache des résultats (SQLite ou fichier) avec TTL de 6h
- Possibilité de rafraîchir manuellement

## API Endpoints

```
GET  /api/search?q=&stores=&postal_code=&refresh=  → Recherche multi-enseignes
GET  /api/search/stream?q=…                        → Même recherche en flux NDJSON (start, store×n, done)
POST /api/basket/compare                           → Coût d'une liste de courses par enseigne
GET  /api/products/{id}/history                    → Historique des prix d'un produit
GET  /api/stores                                   → Enseignes disponibles
GET  /api/status                                   → Santé des enseignes (24 h)
GET  /api/geo/communes?postal_code= · /api/geo/reverse?lat=&lon=
GET  /api/config/stores                            → Configuration du serveur
POST /api/config/location                          → Code postal par défaut (jeton administrateur)
GET  /api/health                                   → Sonde de disponibilité
```

À venir (V2) : produits suivis et alertes (`GET/POST /api/products`).

## Interface utilisateur

### Page principale

- Barre de recherche en haut (grande, centrée)
- Bouton "Configurer ma localisation" (code postal)
- Résultats en cartes côte à côte par enseigne
- Badge couleur par enseigne (Aldi=bleu, Carrefour=bleu foncé, U=rouge, Intermarché=jaune)
- Indication du meilleur prix en vert

### Design

- Clean, moderne, responsive
- Couleurs : fond clair, accents par enseigne
- Mobile-first (beaucoup d'usage mobile pour les courses)

## Installation et lancement

```bash
# Installer les dépendances
pip install -r requirements.txt
python -m playwright install chromium

# Lancer (ou lancer.bat / ./lancer.sh)
python -m backend.main
# → http://localhost:8000 (documentation de l'API : /api/docs)

# Docker
docker build -t prixmalin . && docker run -p 8000:8000 -v prixmalin-data:/data prixmalin
```

## Qualité

```bash
pip install -r requirements-dev.txt
python -m pytest     # tests hors ligne : jamais de réseau ni de vrai navigateur
ruff check .
```

- Toute modification du backend s'accompagne de tests (`tests/conftest.py` fournit des réglages isolés, une base temporaire, `FakeScraper` et `make_registry`).
- L'interface doit rester compatible avec la CSP stricte : pas de script ni de style en ligne, pas d'`innerHTML`.
- Messages destinés aux utilisateurs en français.

## Dépendances

Voir `requirements.txt` (versions bornées, testées avec les versions minimales et récentes) : fastapi, uvicorn, pydantic, pydantic-settings, httpx, aiosqlite, beautifulsoup4, playwright, playwright-stealth, tzdata (Windows).

## Notes importantes

- **Légalité** : Ce projet est à usage personnel uniquement. Le scraping de ces sites peut violer leurs CGU. Ne pas distribuer ni commercialiser.
- **Fragilité** : Les sélecteurs CSS/XPath peuvent casser si les sites changent leur HTML. Prévoir un système de monitoring qui alerte si un scraper ne retourne plus de résultats.
- **Commencer petit** : Implémenter Aldi en premier (le plus simple), puis ajouter les autres un par un.
- **Alternative API** : Avant de scraper, vérifier si les sites ont des API internes (requêtes XHR dans l'onglet Network du navigateur). Les API retournent du JSON structuré et sont plus stables que le HTML.
