# DocAgent — Architecture et technologies

**Projet : Musée 2046 · Défi DocAgent · État du code au 4 décembre 2026**

## 1. Objectif du produit

DocAgent accompagne le conservateur dans la transformation de notes brutes en
fiches d’exposition : analyser le contenu, proposer des améliorations, signaler
les incohérences, produire une synthèse et préparer un résultat exploitable.
La personne reste responsable de la validation et de la publication.

Le code source est disponible dans le
[dépôt Musée 2046](https://github.com/ImMeed/musee-2046).

## 2. Périmètre actuel

Le dépôt contient deux parcours dont les responsabilités sont distinctes :

| Partie | Implémentation | État d’intégration |
| --- | --- | --- |
| Bureau du conservateur dans le musée | React et backend TypeScript Cloudflare | Le panneau appelle `/api/docagent/review`, puis publie avec `addExhibit()` |
| Atelier autonome Intelligent Curator Studio | HTML/CSS/JavaScript natif servi par FastAPI sur `/demo/` | Utilise directement `/api/docagent/v1/*`, sans frontend ni base du musée |
| Microservice documentaire spécialisé | FastAPI, LangGraph et stockage local | Alimente l’atelier autonome ; le raccordement au panneau principal du musée reste distinct |

Les capacités de recherche externe et de RAG décrites plus bas appartiennent au
microservice Python et sont accessibles depuis l’atelier autonome. Le panneau
du musée conserve son parcours TypeScript. Le déploiement public du microservice
et son raccordement au musée restent à valider.

L’atelier autonome comporte trois zones : import des notes, document/constats/
propositions/fiche, et assistant conversationnel. Il utilise Fetch sur la même
origine, conserve le jeton de session en mémoire, consulte les tâches en cours,
affiche les citations et exige les décisions d’approbation prévues par l’API.
Le bouton « Charger un exemple » fournit uniquement des notes volontairement
erronées ; toutes les analyses et propositions proviennent du backend réel.

## 3. Parcours web existant

```mermaid
flowchart TD
    User[Conservateur] --> Panel[Panneau React]
    Panel -->|Texte, fiche et consigne| API[POST /api/docagent/review]
    API --> Draft[Extraction et correction avec Groq]
    Draft --> Rules[Validation du format et règles du musée]
    Rules --> Review[Relecture avec contexte des expositions]
    Review --> Preview[Fiche structurée, alertes et synthèse]
    Preview --> Panel
    Panel --> Diff[Comparaison des modifications]
    Diff --> Approval[Validation humaine]
    Approval --> Museum[addExhibit puis POST /api/exhibits]
    Museum --> KV[Stockage partagé du musée]
    Panel --> Export[Export Markdown ou JSON]
```

Le visiteur colle un texte ou importe un fichier TXT/Markdown. Une première
étape Groq extrait une fiche et améliore sa rédaction. Des règles déterministes
contrôlent les champs, la période du musée, les sources requises et les
doublons. Une seconde étape Groq recherche des contradictions possibles avec
un contexte borné d’expositions de la même salle et produit des points clés.

Le panneau permet une demande en langage naturel sur la fiche courante, par
exemple « raccourcis le titre ». Il affiche les différences entre les versions
avant validation. La publication passe par le mécanisme commun du musée :
`useMuseum().addExhibit()`. Les exports Markdown/JSON sont générés dans le
navigateur.

La fiche contient `title`, `year`, `room`, `kind`, `summary`, `body` et `sources`.
Les URL proposées sont limitées à celles fournies dans les données. Leur
présence ne constitue pas une vérification factuelle externe. Certaines
valeurs manquantes reçoivent une valeur de repli accompagnée d’une alerte.

## 4. Architecture du microservice Python

```mermaid
flowchart TD
    Client[Client avec jeton de session] --> API[FastAPI et validation Pydantic]
    API --> DB[(SQLite : documents, révisions et tâches)]
    API --> Files[Originaux et exports sur disque]
    DB --> Worker[Worker Python : bail et contrôle de propriété]
    Worker --> Graph[Workflow LangGraph]
    Graph --> Groq[Groq : réponses JSON validées]
    Graph --> Tavily[Tavily : recherche et extraction]
    Worker --> E5[E5 multilingue local]
    E5 --> FAISS[(Index FAISS persistants)]
    Graph --> Results[Constats, citations, propositions et brouillons]
    Results --> DB
    API -->|Consultation et décisions| Human[Revue humaine]
    Human --> Revision[Nouvelle révision ou sortie approuvée]
    Revision --> Export[Export de version explicite]
```

### API, tâches et stockage

FastAPI reçoit les documents, vérifie les droits associés au jeton de session
et enregistre les opérations longues dans SQLite. Le client reçoit un
identifiant de tâche et consulte son état : `queued`, `running`, `completed`
ou `failed`, avec sa phase, ses avertissements et ses résultats.

Un worker exécute les tâches en arrière-plan. La prise de tâche utilise une
transaction SQLite `BEGIN IMMEDIATE`. Les baux, leur renouvellement et un
numéro de tentative contrôlent la propriété de l’exécution. Une tentative
obsolète ne doit pas publier de résultats. Le déploiement local documenté
utilise un seul worker.

SQLite conserve les documents, révisions, tâches, preuves et décisions. Les
fichiers originaux restent disponibles ; les modifications créent des
révisions. FAISS est un index dérivé et reconstructible. Ses générations sont
écrites dans des fichiers temporaires, validées, puis publiées par remplacement
atomique d’un manifeste. La disponibilité d’un document suit cette publication.
SQLite et le système de fichiers ne forment pas une transaction unique : une
commande de reconstruction traite les interruptions et les index invalides.

### Spécialistes et orchestration

| Composant | Responsabilité |
| --- | --- |
| Routage | Choisir le parcours demandé : analyse, question, réécriture, synthèse ou vérification |
| Analyzer | Examiner les blocs, extraire des affirmations et relever problèmes rédactionnels, contradictions et informations manquantes |
| Researcher | Formuler des recherches ciblées et collecter des passages documentaires ou externes autorisés |
| Verifier | Évaluer les affirmations à partir des preuves et produire des verdicts avec leurs limites |
| Editor | Proposer des modifications de blocs ou une synthèse, sans appliquer ni approuver les changements |
| Validation déterministe | Contrôler les identifiants, citations, droits, passages exacts et références de version |

LangGraph organise ces composants dans un **workflow à transitions définies**.
Les modèles ne disposent pas d’une boucle autonome de sélection d’outils.
L’analyse complète suit le chemin Analyzer → Researcher → Verifier → Editor →
Validation. Les questions et synthèses empruntent des chemins plus courts.

### Recherche documentaire augmentée — RAG

Les blocs sont découpés en passages de 350 tokens maximum avec un recouvrement
de 40 tokens. `intfloat/multilingual-e5-small` produit des vecteurs normalisés de
384 dimensions ; les préfixes `query:` et `passage:` distinguent questions et
documents. Le modèle utilise le cache Hugging Face et reste chargé après sa
première utilisation dans le processus.

SQLite sélectionne d’abord les passages autorisés pour l’espace de travail,
le document, la révision et les sources. La recherche combine ensuite :

- une similarité sémantique exacte sur les vecteurs admissibles de FAISS ;
- une recherche lexicale BM25 sur les mêmes passages ;
- une fusion des classements par Reciprocal Rank Fusion.

Les passages retenus servent de contexte au modèle. Les réponses doivent
référencer des identifiants de passages connus. La cohérence globale du
document est examinée séparément, car une recherche de quelques passages ne
peut pas garantir la découverte de contradictions éloignées.

### Preuves, validation et maîtrise des coûts

Tavily recherche puis extrait des pages. Les extraits de recherche seuls ne
sont pas des preuves : le service conserve des instantanés du texte extrait,
des citations exactes, leurs positions et les métadonnées de source.

Les contrôles vérifient la correspondance entre citations et instantanés ainsi
que leur autorisation. Une citation valide ne garantit pas que le jugement du
modèle soit correct. Les réponses peuvent signaler des preuves insuffisantes ;
les affirmations non vérifiées restent visibles dans la couverture du résultat.

Les appels et attentes après limitation de débit sont bornés par le budget et
le délai de la tâche. Les journaux exposent phases, identifiants, compteurs et
durées. Les clés Groq/Tavily restent côté serveur et hors du dépôt.

## 5. Technologies et fichiers de référence

| Technologie | Usage |
| --- | --- |
| React, TypeScript, Vite, Tailwind CSS | Interface du musée et revue des propositions |
| Cloudflare Workers et KV | API TypeScript et persistance partagée des expositions |
| FastAPI et Pydantic | API et validation du microservice Python |
| LangGraph | Orchestration des spécialistes |
| Groq | Génération, analyse et réécriture par LLM |
| Tavily | Recherche et extraction de sources dans le microservice |
| SQLite | Métadonnées, révisions, preuves et tâches |
| FAISS, BM25 et E5 multilingue | Recherche hybride locale |
| uv et Docker Compose | Environnement Python isolé et option de déploiement du service |

Sources principales : [panneau web](../../../web/src/defis/docagent/Panel.tsx),
[parcours TypeScript](../../../server/src/docagent/agent.ts),
[règles de cohérence](../../../server/src/docagent/checks.ts),
[graphe Python](../docagent/ai/workflows.py),
[spécialistes Python](../docagent/ai/agents.py) et
[recherche documentaire](../docagent/services/knowledge.py).

## 6. Exécution, vérification et limites

Depuis `services/docagent/`, créer son propre environnement avec
`uv sync --locked`, copier `.env.example` vers `.env` et renseigner les clés.
Initialiser le modèle avec `uv run python -m docagent.cli init-model`, puis
lancer `uv run python -m docagent.cli serve` et, dans un autre terminal,
`uv run python -m docagent.worker`. Les commandes et options Docker sont
détaillées dans le [README](../README.md).

Le microservice exige un hôte Python avec disque persistant ; il ne s’exécute
pas dans le Worker Cloudflare existant. Son raccordement implique de gérer les
sessions, la consultation des tâches et la conversion des sorties approuvées
vers le contrat de fiche du musée. La publication reste une décision humaine.

La dernière validation du microservice comprend **95 tests hors ligne réussis**
et des vérifications HTTP de démarrage, authentification, création, lecture,
suppression et CORS. L’initialisation locale du modèle a réussi hors ligne.
Le chargement en contexte worker rencontre toutefois une limite de mémoire
virtuelle Windows ; l’indexation complète après déplacement reste à valider.
Ces résultats ne prouvent pas le fonctionnement du parcours Python sur une
URL publique. Le détail daté des contrôles figure dans
[l’état d’implémentation](IMPLEMENTATION_STATUS.md).

Pour le rendu, joindre l’adresse publique du musée et démontrer le parcours
réellement accessible : saisie/import → analyse → demande en langage naturel →
proposition de modification → revue humaine → fiche structurée et export.
Le [guide d’intégration](INTEGRATION.md) et les
[notes de raccordement au musée](RELOCATION.md) décrivent le travail restant
pour utiliser le microservice Python depuis ce panneau.
