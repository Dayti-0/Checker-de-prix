# Audit de PrixMalin — décembre 2026

Objectif : rendre l'application professionnelle et fiable, en vue d'une offre par abonnement.

## 1. Synthèse

| Domaine | Avant | Après |
|---|---|---|
| Fiabilité | Un navigateur complet lancé à chaque recherche et pour chaque enseigne ; échecs mis en cache 6 h ; pas de relance | API d'Aldi en moins d'une seconde ; pool de navigateurs borné ; échecs jamais mis en cache ; relances, disjoncteur par enseigne, suivi de santé |
| Exactitude | Cache commun à tous les codes postaux ; filtre de pertinence par mots-clés | Cache par magasin/code postal ; pertinence à trois niveaux ; prix au kg/L calculés et comparables |
| Sécurité | Réglages du serveur modifiables par n'importe quel visiteur ; écoute sur toutes les interfaces avec rechargement automatique ; aucun en-tête de sécurité ; aucune limite de débit ; erreurs techniques affichées | Jeton d'administration ; écoute locale par défaut ; CSP stricte et en-têtes de sécurité ; limitation par IP ; messages d'erreur en français, sans détail technique |
| Interface | Une page de résultats basique | Résultats en flux, meilleures offres, liste de courses et comparaison de panier, historique des prix, application installable, mode sombre, accessibilité vérifiée (axe-core : 0 violation) |
| Qualité | Une vingtaine de tests unitaires ; aucune intégration continue ; dépendances sans borne supérieure | 167 tests automatisés hors ligne ; CI sous Python 3.11 et 3.13 ; lint ; versions bornées et testées (minimales et récentes) |
| Exploitation | Lancement Windows uniquement ; base de données à la racine du projet | Scripts Windows et Linux/macOS, image Docker (utilisateur non root, volume, sonde de santé), configuration documentée, migrations de base versionnées |

**Verdict.** Sur le plan technique, l'application est désormais d'un niveau professionnel pour un usage personnel ou une bêta privée. Trois sujets bloquent encore une offre payante :

1. **Juridique (bloquant)** : la source des prix. Revendre l'accès à des prix récupérés automatiquement sur les sites des enseignes expose à des risques sérieux (partie 5).
2. **Couverture** : depuis un serveur hébergé, Carrefour, Courses U et Intermarché sont bloqués par leurs protections anti-robot ; seul Aldi fonctionne de façon fiable (partie 4).
3. **Fonctions commerciales** : comptes, paiement et gestion des droits restent à construire (partie 6).

## 2. Méthode

- Lecture de tout le code (backend, scrapers, interface, scripts).
- Exécution réelle de l'application et requêtes vers les quatre sites depuis le serveur de développement.
- Parcours complets dans un vrai navigateur (Chromium piloté par Playwright) : bureau, mobile (iPhone 13), mode sombre, liste de courses, panier, historique, états d'erreur.
- Audit d'accessibilité automatisé (axe-core, règles WCAG 2.1 AA) avec la politique de sécurité (CSP) de production active.
- Tests automatisés, lint, installation avec les versions minimales et récentes des dépendances, construction et démarrage de l'image Docker.

## 3. Constats et actions

Gravité : 🔴 critique · 🟠 importante · 🟡 modérée. Statut : ✅ corrigé · ⏳ à faire.

### 3.1 Fiabilité et performance

| | Constat | Statut |
|---|---|---|
| 🔴 | Chaque recherche lançait un Chromium complet par enseigne (4 navigateurs en parallèle, sans limite) : lent, gourmand en mémoire, et le serveur s'effondre sous quelques utilisateurs simultanés. | ✅ Aldi passe par l'API de recherche publique de son site (réponse en moins d'une seconde, repli navigateur si l'API change). Les autres enseignes partagent un pool de navigateurs borné (2 par défaut), qui réutilise les sessions et se ferme après inactivité. |
| 🔴 | Les réponses vides étaient mises en cache 6 h : une page anti-robot ou une panne passagère affichait « aucun produit » pendant 6 h. | ✅ Les échecs ne sont jamais mis en cache ; les réponses vides le sont 30 min ; les pages anti-robot sont détectées et signalées comme telles. |
| 🟠 | Aucune relance ; une enseigne bloquée faisait attendre chaque utilisateur jusqu'au délai maximal (45 s, alors que la configuration prévoyait 15 s et n'était pas utilisée). | ✅ Relances avec attente exponentielle pour les erreurs passagères uniquement ; disjoncteur par enseigne (pause de 5 min à 1 h, message « Nouvel essai automatique dans N min. ») ; délais configurables et réellement appliqués. |
| 🟠 | Deux recherches identiques simultanées lançaient deux fois le même travail. | ✅ Une seule requête en cours par recherche identique (« single flight »). |
| 🟠 | Les résultats n'arrivaient qu'une fois toutes les enseignes terminées. | ✅ Flux NDJSON : chaque enseigne s'affiche dès qu'elle répond. |
| 🟡 | Base SQLite sans migrations ni purge : le cache grossissait indéfiniment. | ✅ Migrations versionnées, mode WAL, purge horaire, historique des prix (un relevé par produit et par jour), journal d'exécution des scrapers (30 jours). |
| 🟡 | Aucune visibilité sur l'état des scrapers. | ✅ Taux de réussite sur 24 h par enseigne (`/api/status` et lien « État des enseignes ») ; journaux avec identifiant de requête. |

### 3.2 Exactitude des prix

| | Constat | Statut |
|---|---|---|
| 🔴 | Le cache ne tenait pas compte du code postal : les prix d'un magasin pouvaient être servis à un utilisateur d'une autre ville. | ✅ Clé de cache = enseigne + code postal (pour les enseignes à prix locaux) + recherche normalisée. |
| 🟠 | Le code postal était un réglage unique du serveur : deux utilisateurs ne pouvaient pas avoir deux villes différentes. | ✅ Chaque navigateur garde son code postal et l'envoie à chaque recherche ; le réglage serveur n'est plus qu'une valeur par défaut. |
| 🟠 | Filtre de pertinence par mots-clés et tri par prix seul : pour « huile de tournesol », le thon à l'huile (moins cher) passait devant l'huile elle-même. | ✅ Trois niveaux (produit exact, variantes, produits qui le contiennent) et tri qui garde le produit recherché en tête. |
| 🟡 | Prix au kg/L tels qu'affichés par chaque site, formats hétérogènes, non comparables. | ✅ Analyse des quantités (« 6 x 1,5 L », « 250 g »…) et calcul d'un prix au kg/L normalisé ; promotions, prix barrés et dates de validité (Aldi) gérés. |

### 3.3 Sécurité

| | Constat | Statut |
|---|---|---|
| 🔴 | `POST /api/config/location` était ouvert à tous : n'importe quel visiteur pouvait changer le code postal utilisé pour tout le monde. | ✅ Protégé par `PRIXMALIN_ADMIN_TOKEN` (en-tête `Authorization: Bearer`) ; désactivé en production sans jeton. |
| 🔴 | Le serveur écoutait sur toutes les interfaces (`0.0.0.0`) avec le rechargement automatique de développement activé. | ✅ `127.0.0.1` par défaut, rechargement désactivé, mode production explicite (`PRIXMALIN_ENV`). |
| 🟠 | Interface construite en concaténant du HTML (`innerHTML`) ; les liens récupérés sur les sites étaient insérés sans contrôle du schéma (un lien `javascript:` aurait été exécutable). | ✅ Construction du DOM sans `innerHTML` ; URL limitées à `http(s)` côté serveur ; CSP stricte qui interdit tout script en ligne. |
| 🟠 | Aucune limite de débit : quelques requêtes suffisaient à saturer le serveur et à faire bannir son adresse IP par les enseignes. | ✅ Limite par IP sur la recherche, le panier et le géocodage (30/min par défaut, réponse 429 avec `Retry-After`). |
| 🟠 | Aucun en-tête de sécurité. | ✅ CSP, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`, HSTS en production. |
| 🟡 | Les messages d'exception techniques (texte brut de l'erreur Python) étaient renvoyés aux utilisateurs. | ✅ Erreurs typées avec message français destiné à l'utilisateur ; le détail technique reste dans les journaux. |
| 🟡 | Paramètres non validés (longueur de recherche, code postal, enseignes). | ✅ Validation systématique avec messages en français ; caractères de contrôle supprimés. |

### 3.4 Interface et accessibilité

| | Constat | Statut |
|---|---|---|
| 🟠 | Pas de liste de courses ni de comparaison de panier (fonction V1 du cahier des charges). | ✅ Liste conservée sur l'appareil, quantités, total par enseigne et enseigne la moins chère pour le panier complet. |
| 🟠 | Un utilisateur ne savait pas pourquoi une enseigne n'affichait rien. | ✅ État par enseigne (résultats, code postal requis, site qui bloque, délai dépassé…) avec message explicite. |
| 🟡 | Interface peu adaptée au mobile. | ✅ Conception mobile d'abord, vérifiée sur iPhone 13 ; application installable (PWA), mode sombre. |
| 🟡 | Accessibilité non vérifiée. | ✅ axe-core : 0 violation (clair, sombre, mobile) ; contrastes AA, navigation clavier, libellés des boutons, zones de défilement accessibles. |

### 3.5 Qualité, exploitation

| | Constat | Statut |
|---|---|---|
| 🟠 | Dépendances sans borne supérieure : une nouvelle version majeure d'une bibliothèque pouvait casser une installation neuve. | ✅ Dépendances bornées, vérifiées avec les versions minimales et les plus récentes. |
| 🟠 | Une vingtaine de tests unitaires (normalisation, pertinence, analyse des prix), rien sur le cache, l'API ou la sécurité ; aucune intégration continue. | ✅ 167 tests hors ligne (analyse des prix, pertinence, API Aldi enregistrée, extraction des pages, cache, relances, disjoncteur, panier, base, API HTTP, sécurité) ; GitHub Actions : lint, tests sous Python 3.11 et 3.13, construction et test de l'image Docker. |
| 🟡 | Lancement Windows uniquement, pas de documentation. | ✅ `lancer.sh`, `lancer.bat` amélioré, image Docker, README, `.env.example` commenté. |

## 4. Ce qui n'a pas pu être vérifié

- **Carrefour, Courses U et Intermarché** renvoient des pages anti-robot (Cloudflare, DataDome) aux adresses IP de centres de données, dont celle du serveur de développement. Leur extraction a été testée sur des pages reconstituées à partir des sélecteurs du code, pas sur les vrais sites ; la sélection automatique du magasin (Courses U, Intermarché) n'a pas pu être vérifiée de bout en bout.
  - **À faire** : lancer l'application sur un ordinateur personnel (`lancer.bat`), chercher quelques produits avec un code postal, puis consulter « État des enseignes ». Si une enseigne reste bloquée, essayer `PRIXMALIN_BROWSER_CHANNEL=chrome` ou `PRIXMALIN_BROWSER_HEADLESS=false`.
  - Les protections anti-robot ont été laissées telles quelles : aucun contournement supplémentaire (résolution de CAPTCHA, rotation de proxys…) n'a été ajouté, pour des raisons juridiques autant que techniques.
- **Hébergement réel** : l'image Docker a été construite et démarrée (sonde de santé, Chromium sous utilisateur non root), mais pas déployée derrière un vrai reverse proxy HTTPS.

## 5. Juridique : le point bloquant pour un abonnement

> Ceci n'est pas un avis juridique : ce sont les points à faire valider par un avocat (droit du numérique / propriété intellectuelle) **avant** d'encaisser le moindre abonnement.

Le cahier des charges du projet le dit lui-même : « usage personnel uniquement… Ne pas distribuer ni commercialiser ». Les risques identifiés :

1. **Droit des bases de données.** Les catalogues et prix des enseignes peuvent être protégés par le droit *sui generis* du producteur de base de données (Code de la propriété intellectuelle, articles L341-1 et suivants, issus de la directive 96/9/CE). L'extraction ou la réutilisation d'une partie substantielle, ou l'extraction répétée et systématique de parties non substantielles, peut être interdite, en particulier pour un service commercial concurrent.
2. **Conditions d'utilisation des sites.** Elles interdisent généralement la collecte automatisée. Contourner une protection anti-robot aggrave nettement le risque.
3. **Obligations des comparateurs en ligne** (Code de la consommation, article L111-7 et ses décrets) : information loyale sur les critères de classement, l'exhaustivité de l'offre comparée, la date de mise à jour des prix, l'existence de relations commerciales avec les enseignes référencées.
4. **Obligations d'un service payant** : mentions légales, CGU/CGV (droit de rétractation, résiliation de l'abonnement « en trois clics »), politique de confidentialité conforme au RGPD (comptes, paiement, géolocalisation transmise au géocodeur public de l'IGN).

**Pistes pour une offre payante solide :**

- **Sources de données licites** : partenariats ou flux fournis par les enseignes, affiliation, données participatives sous licence ouverte (Open Prices d'Open Food Facts, licence ODbL : réutilisation commerciale permise avec attribution et partage à l'identique de la base).
- **Faire payer le service, pas les données** : alertes de baisse de prix, optimisation du panier, historique, listes partagées, à partir de données dont l'usage est autorisé.
- **Collecte minimale et respectueuse** en attendant : cache long (6 h), volume faible, identification honnête, aucun contournement de protection, retrait immédiat sur demande d'une enseigne.

## 6. Feuille de route

### Priorité 1 — avant toute commercialisation

- Consultation juridique et choix de la stratégie de données (partie 5).
- Mentions légales, CGU/CGV, politique de confidentialité ; page « Comment fonctionne le classement » (obligations des comparateurs).
- Validation des trois enseignes protégées depuis un ordinateur personnel ; mise à jour des sélecteurs si nécessaire.

### Priorité 2 — socle de l'abonnement

- Comptes utilisateurs (connexion par lien envoyé par e-mail ou fournisseur d'identité), sessions sécurisées.
- Paiement et abonnements (par exemple Stripe Billing et son portail client), webhooks, gestion des droits gratuit / premium (quotas, fonctions).
- PostgreSQL à la place de SQLite et Redis pour le cache, la limitation de débit et les requêtes en cours, afin de tourner sur plusieurs instances.
- Collecte en tâche de fond des produits les plus recherchés (au lieu de tout collecter à la demande) : réponses instantanées, moins de requêtes vers les enseignes, historique plus régulier.

### Priorité 3 — exploitation professionnelle

- Supervision : suivi d'erreurs (Sentry ou équivalent), surveillance de disponibilité, alerte automatique quand le taux de réussite d'une enseigne chute (la donnée existe déjà dans `/api/status`).
- Sauvegardes automatiques de la base et procédure de restauration testée ; environnement de préproduction.
- Tests de bout en bout de l'interface (Playwright) et audit d'accessibilité dans la CI.

### Priorité 4 — produit

- Alertes de baisse de prix (e-mail, notifications), produits favoris.
- Rapprochement des produits entre enseignes (code EAN) pour comparer exactement le même article.
- Choix précis du magasin pour chaque enseigne ; suggestions de produits équivalents moins chers.
