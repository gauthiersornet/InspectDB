<p align="center">
  <img src="docs/logo/inspectdb-logo.svg" width="160" alt="InspectDB">
</p>

# InspectDB

Fait travailler Copilot (Microsoft 365) sur une instance SQL Server, en boucle
agentique, sous validation humaine. Chaque session reçoit une **directive** —
ce que tu en attends — et s'appuie sur la **mémoire de l'instance** : un
**descripteur JSON** des bases, schémas, tables, colonnes, de leurs liens (y
compris entre bases), des règles de fonctionnement et des requêtes qui
marchent. Chaque session l'enrichit ; la suivante en repart.

Copilot n'a aucun accès à l'instance. Il **rédige des demandes motivées** ;
l'outil les exécute en lecture seule, et rien ne part ni ne revient sans ton
accord.

L'outil sert à **déboguer la production** — comprendre une structure, suivre
un flux, diagnostiquer un incident. Il ne sert ni à évaluer la qualité des
données, ni à sortir des données de sensibles : Copilot est cadré pour refuser
(voir « Le cadre »).

## Lancer

```powershell
.\lancer.cmd                                       # instance réelle (connexion au coffre) + Copilot dans Edge
.\lancer.cmd --simulation                          # fausse instance, faux Copilot : pour voir
```

`lancer.cmd` ne porte aucun secret : il se place dans le dossier de l'outil et
lance `venv\Scripts\python.exe -m inspectdb`, ce qu'on peut aussi faire à la
main. Au premier lancement, s'il n'y a pas de coffre, l'outil en crée un, vide,
pour ce poste (voir ci-dessous). La simulation, elle, n'a besoin de rien.

Prérequis : Python 3.12, `pip install -r requirements.txt` (pyodbc,
playwright, pykeepass), Microsoft Edge, un pilote ODBC SQL Server. Aucun
navigateur à télécharger : Playwright pilote l'Edge installé.

## Le coffre des comptes d'accès

Les comptes d'accès aux instances — URL du serveur, login, mot de passe — sont
rangés dans un **coffre KeePass** (KDBX 4, AES-256, Argon2), et se gèrent
**dans l'outil**.

```
coffre/inspectdb.kdbx   le coffre : un compte = une instance
coffre/inspectdb.key    son fichier clé (64 octets aléatoires)
```

**Un coffre est fait pour UN poste.** Son mot de passe maître est
l'**identifiant du poste** (le `MachineGuid` de Windows), que l'outil affiche ;
il faut les deux — l'identifiant et le fichier clé — pour l'ouvrir. S'il n'y a
pas de coffre au lancement, l'outil en crée un, vide, pour ce poste. Le
dossier `coffre/` est hors dépôt (`.gitignore`).

### Gérer les comptes — 🔐 Comptes…

Onglet « Instance et périmètre », bouton **🔐 Comptes…**. Un compte, c'est :

| Champ | |
|---|---|
| Identifiant | le **nom affiché** dans la liste « Base » — et le **nom du dossier** des connaissances de cette base, tel qu'il est écrit (`Easily — PROD` → `instances\Easily_PROD`) |
| URL | le serveur SQL Server (`serveur`, `serveur\instance`, `tcp:serveur,port`) |
| Login | le compte SQL ; **vide** = authentification Windows |
| Mot de passe | masqué, et **jamais relu** (voir plus bas) |
| Prompt système | ce que Copilot reçoit **en tout premier** pour cette base (voir plus bas) |

C'est l'**identifiant** qui décide de ce que fait « 💾 Enregistrer » :

| L'identifiant saisi… | « Enregistrer » fait | |
|---|---|---|
| n'existe pas | une **création** | le mot de passe est **obligatoire** (sauf login vide) |
| existe déjà | une **modification** | **confirmée**, puis l'URL et le login sont écrasés ; le mot de passe est **gardé** s'il n'est pas resaisi |

« 🗑 Supprimer » demande lui aussi confirmation, et retire le compte pour de
bon — **avec le dossier des connaissances de cette base** (mémoire, structure,
sessions et leurs traces). La confirmation le dit, nomme le dossier, et
rappelle qu'on peut d'abord les **exporter** (« 📦 Connaissances » →
« Exporter un paquet… ») : un paquet se réimporte plus tard, ici ou ailleurs.
Seul le dossier tenu par CE compte est supprimé. La casse et les espaces ne
font pas deux identifiants.

**Un prompt système par base.** Chaque compte porte le sien, dans le coffre
(propriété `prompt_systeme` de l'entrée KeePass) : qui tu es, à quoi sert la
session, et le **cadre** — ce que Copilot ne doit pas faire sur cette base. La
zone de la fenêtre des comptes le montre et le règle ; ce qui y est affiché
est ce qui sera enregistré.

- Un compte qui n'a pas le sien suit le **prompt par défaut**, le plus strict
  (ni données de sensibles, ni identités, ni qualité des données — voir « Le
  cadre »). « ↺ Prompt par défaut » le remet dans la zone.
- On le **renforce** pour une base qui porte des données de sensibles, on
  l'**allège** pour une base qui n'en porte pas. 5 000 signes au plus.
- « 👁 Message complet… » montre ce que Copilot recevra : ton prompt, puis le
  **mode d'emploi de l'outil** (forme des demandes, actions, règles), qui ne se
  règle pas — c'est le contrat que l'outil sait lire.
- Il est relu au coffre à **chaque départ de session**, envoyé en tête de
  chaque conversation, et gardé dans la trace de la session.

Un prompt personnalisé **remplace** celui par défaut : le cadre est alors
celui que tu écris. La fenêtre principale dit, sous la liste « Base », si la
base choisie a un prompt « par défaut » ou « personnalisé ».

**Un mot de passe entre, il ne ressort pas.** Le champ n'est jamais chargé
avec le mot de passe du coffre : pour un compte existant il ne porte qu'un
**leurre**, qui s'efface dès qu'on entre dans le champ. Vide, on garde le mot
de passe du coffre ; rempli, on le remplace. Rien dans l'outil ne permet de
le relire.

Ce que la fenêtre des comptes change paraît aussitôt dans la liste « Base » ;
**↻** relit le coffre s'il a été modifié ailleurs (KeePass). Les comptes ne se
touchent pas pendant une analyse.

Dans la fenêtre principale, il n'y a qu'une **liste déroulante** des
identifiants et un bouton **🔌 Se connecter** : ni l'URL ni le login ne s'y
affichent, les messages d'erreur de connexion en sont nettoyés, et une session
ne retient de sa connexion que l'identifiant.

### Équiper un collègue

Un coffre ne s'ouvre que sur son poste : on ne copie donc pas le sien, on en
**fabrique un pour le collègue**.

1. Il lance l'outil, ouvre **🔐 Comptes…** et te donne l'**identifiant de son
   poste** (bouton « Copier »).
2. Chez toi : **🔐 Comptes… › 📤 Coffre pour un collègue…** — son identifiant,
   les comptes à lui remettre, un dossier. L'outil y crée un coffre **et un
   fichier clé neufs**.
3. Tu lui remets les **deux** fichiers ; il les dépose dans le dossier
   `coffre\` de son InspectDB, à la place des siens, et relance.

Il peut alors se servir de ces comptes sans en connaître les mots de passe
par l'outil : ne lui remets que ceux auxquels il a droit.

**Ce que le coffre protège, et ce qu'il ne protège pas.** Il sort les mots de
passe de l'écran, des fichiers de l'outil et des variables d'environnement, et
un coffre copié seul, ou ouvert sur un autre poste, ne s'ouvre pas. Mais
l'identifiant du poste n'est pas un secret — le vrai secret, c'est le fichier
clé : **qui détient le coffre, sa clé et l'identifiant du poste peut l'ouvrir
dans KeePass et y lire les mots de passe.** Donc : des comptes SQL **en
lecture seule** et à privilèges minimes, et un dossier `coffre\` qui ne traîne
pas. Un poste réinstallé change d'identifiant : son coffre est à refaire.

En ligne de commande (`INSPECTDB_COFFRE` et `INSPECTDB_CLE` désignent un
coffre rangé ailleurs) :

```powershell
venv\Scripts\python.exe -m inspectdb.coffre id                       # l'identifiant de ce poste
venv\Scripts\python.exe -m inspectdb.coffre creer                    # un coffre vide pour ce poste — n'écrase jamais
venv\Scripts\python.exe -m inspectdb.coffre creer --pour <id> --dossier <où>
```

## Déroulé

1. **Instance et périmètre** — choisir la **base** (l'instance) dans la liste
   du coffre — **🔐 Comptes…** pour créer son compte la première fois —,
   **🔌 Se connecter**, cocher les bases de données que Copilot peut
   interroger. Sur une instance déjà travaillée, la liste des bases et le
   dernier périmètre reviennent de la mémoire, sans se connecter.
   Puis la **session** :
   - **Directive** — ce que tu attends de cette session, en clair : « extrais
     la liste des … », « comment sont reliés … », « décris la base X ».
     Laissée vide, Copilot **explore** l'instance : il repart de ce que la
     mémoire sait et va vers ce qu'elle ignore (bases jamais relevées, tables
     sans description, liens entre bases), base par base, d'une session à
     l'autre.
   - **Ce que tu sais de l'instance** — le contexte métier ; il est gardé
     avec l'instance et redit à chaque session.
2. **▶ Démarrer** (F5) — Edge s'ouvre sur Copilot. La **première fois**,
   connecte-toi à Microsoft 365 dans cette fenêtre ; le profil
   (`profils_navigateur/`) retient la session ensuite.
3. **Validation** — pour chaque demande de Copilot, deux arrêts :
   - la **requête** : son motif, le SQL exact (modifiable pour une requête
     libre), approuver ou refuser avec une raison ;
   - le **résultat** : la grille, les colonnes à masquer, et l'aperçu exact du
     texte qui partira chez Copilot.
   Deux sortes de requêtes s'exécutent **sans s'arrêter** (onglet Réglages,
   cochées par défaut) — leur résultat, lui, attend toujours ton accord :
   - les **relevés de catalogue** prédéfinis (rédigés par l'outil, métadonnées
     seules) ;
   - les requêtes de Copilot qui ne rendent **que des agrégats** (`COUNT`,
     `SUM`, `AVG`, `MIN`, `MAX`…). Une colonne nue, une clé de regroupement
     dans la liste, `STRING_AGG`, une fenêtre `OVER` ou une sous-requête dans
     la liste : la requête repasse devant toi. Le SQL exécuté est rappelé au
     moment de valider le résultat, et tracé au journal.
4. **Échanges** — le fil complet, et la zone **📨 Injecter** pour glisser une
   consigne dans la boucle : elle part avec le prochain message et prime sur
   le plan en cours de Copilot. Une session à directive s'y termine par le
   **compte rendu** de Copilot.
5. **Mémoire de l'instance** — l'arbre des bases, les liens, les notes de
   fonctionnement, les recettes, les sessions passées ; l'export JSON et UML,
   **📄 Fichiers de structure** (un fichier par base, voir plus bas) et
   **📦 Connaissances** (exporter ou importer un paquet, voir plus bas).
   Elle se consulte sans ouvrir de session.

## Le cadre : déboguer la production, sans données sensibles

Le **prompt système par défaut** — celui d'un compte qui n'a pas le sien (voir
« Gérer les comptes ») — pose à chaque conversation un **cadre qui s'impose à
tout**, y compris à la directive et aux consignes injectées :

- **Finalité.** Comprendre la structure et le fonctionnement de l'instance
  pour **déboguer la production** : diagnostiquer un incident, suivre un flux,
  savoir d'où vient une donnée et où elle va. Ce n'est **pas** un travail de
  **qualité des données** : ni complétude, ni taux de valeurs vides ou
  aberrantes, ni doublons, ni conformité, ni score, ni bilan. Une mesure n'est
  permise que pour prouver un lien ou cerner un dysfonctionnement précis.
- **Données de sensibles.** Aucune demande ne doit faire parvenir à Copilot des
  données de sensibles ni l'identité de personnes, patients comme professionnels.
  Il travaille sur le catalogue et sur des agrégats ; un échantillon ne se
  demande que s'il est indispensable (`TOP 5`, colonnes techniques, motif à
  l'appui) ; jamais de `SELECT *` à l'aveugle. Une table ou une colonne qui
  porte de telles données est marquée **sensible** dans la mémoire.
- **Refus.** Si la demande revient à évaluer la qualité des données, ou exige
  de lui montrer des données de sensibles ou des identités, Copilot **refuse** :
  aucune requête, une phrase pour le dire, et — s'il ne reste rien à faire
  dans le cadre — un compte rendu qui commence par « REFUS : hors cadre ».

Ce cadre est une **consigne** : Copilot la suit, l'outil ne peut pas la
garantir à sa place. Ce qui la garantit, c'est toi : chaque requête passe
devant toi avec son motif, chaque résultat aussi, avec les colonnes à masquer
et l'aperçu exact de ce qui partira. Les dispenses de validation ne portent
que sur le catalogue et les agrégats purs, et jamais sur un résultat.

## La mémoire de l'instance

L'idée : ne jamais repartir de zéro. Un dossier par instance, qui porte
l'**identifiant de son compte au coffre**, tel qu'il y est écrit (même compte,
même mémoire ; seuls les signes qu'un nom de dossier ne porte pas sont
remplacés par `_`). Renommer le compte renomme le dossier. **Supprimer le
compte supprime le dossier** — exporte d'abord les connaissances si tu veux
les garder. Une mémoire d'avant le coffre, rangée sous le nom du serveur, est
adoptée sous l'identifiant du compte qui porte cette URL.

```
instances/<instance>/
    descripteur.json    la MÉMOIRE, partagée par toutes les sessions
    structure/          la structure, versée en fichiers lisibles :
        _instance.md        vue d'ensemble — bases, liens entre bases, notes,
                            recettes, sessions
        <BASE>.md           une base — schémas, tables, colonnes, clés, liens
    contexte.txt        ce que tu sais de l'instance
    sauvegardes/        une copie de la mémoire à chaque départ de session
                        (les 10 dernières) : une session ratée ne l'abîme pas
    sessions/<nom>/     la trace et l'état d'une session
```

Au départ d'une session, Copilot reçoit, avant ta directive, un extrait de
cette mémoire : ce qui a déjà été demandé et répondu, les bases explorées, les
notes, les recettes, les liens entre bases — et, mis en avant, **ce qui touche
à ta directive** (les tables, notes et recettes dont les mots la recoupent).
Le reste, il le relit par « consulter », sans requête ni validation.

En chemin, il y **consigne** ce qui resservira :

| Il consigne | C'est |
|---|---|
| descriptions, rôles, domaines | le sens des bases, tables, colonnes |
| liens | clés implicites, colonnes homologues, flux — prouvés |
| **notes** | le fonctionnement : règle de gestion, convention de codage, piège |
| **recettes** | une requête qui marche, et ce qu'elle rend |
| synthèse | la vision d'ensemble de l'instance |

Une session à directive ne se clôt pas sans **compte rendu**, ni — si elle a
interrogé l'instance — sans avoir rien laissé dans la mémoire. Plus l'instance
est travaillée, moins Copilot a besoin de la réinterroger.

**✚** prépare la session suivante. Changer la directive d'une session déjà
commencée (même close) la lui redit comme une consigne, et la rouvre.

### La structure, en fichiers

Ce que la mémoire sait de la structure est aussi **versé en fichiers
Markdown**, dans `instances/<instance>/structure/` : un fichier par base
explorée (ses schémas, ses tables avec lignes, rôle et description, leurs
colonnes avec type, clés et sens, leurs index, leurs liens et ce qui les
fonde, les notes qui la concernent) et `_instance.md` pour la vue d'ensemble
(bases, liens **entre** bases, domaines, notes, recettes avec leur SQL,
sessions).

Ils se lisent sans l'outil — dans VS Code, un wiki, un dépôt. Ils sont
**dérivés** de la mémoire : réécrits à chaque étape où elle change (un
fichier inchangé n'est pas touché), jamais relus. Les corriger à la main ne
sert à rien : c'est la mémoire qu'on enrichit, par une session.
**📄 Fichiers de structure** (onglet Mémoire) les remet à jour et ouvre leur
dossier ; en ligne de commande :

```powershell
venv\Scripts\python.exe -m inspectdb.structure instances\<instance>\descripteur.json -o <dossier>
```

Ils contiennent la structure de l'instance et ce que Copilot en a dit, pas de
lignes de données — mais une description de colonne peut citer des valeurs
relevées : à traiter comme le descripteur lui-même.

### Emporter et recevoir les connaissances

Ce que Copilot a établi sur une instance vit sur **un** poste. Pour qu'un
collègue n'ait pas à repartir de zéro, la mémoire se met en **paquet** — un
seul fichier `.zip` — par **📦 Connaissances › Exporter un paquet…** ; il la
reçoit par **Importer un paquet…**, dans l'instance qu'il a choisie.

| Dans le paquet | |
|---|---|
| `manifeste.json` | d'où et de quand il vient, ce qu'il contient |
| `connaissances.json` | la mémoire : structure, liens, notes, recettes, vision d'ensemble, registre des sessions |
| `contexte.txt` | ce que tu savais de l'instance |
| `structure/*.md` | la même structure, lisible sans l'outil |

**N'y entrent pas** : la trace des sessions (leurs journaux portent ce qui a
été montré à Copilot), les sauvegardes, et rien de ce qui sert à se
connecter — ni compte, ni mot de passe, ni coffre. Le paquet porte en revanche
le nom de l'instance et sa structure : il ne se remet qu'à qui a le droit de
la connaître.

À l'import, trois façons :

| Mode | Effet |
|---|---|
| fusionner, garder ce qui est ici | ajoute ce que le paquet apporte de neuf ; en cas de désaccord, la mémoire locale l'emporte |
| fusionner, prendre le paquet | pareil, mais le paquet l'emporte |
| remplacer | la mémoire locale est remplacée par celle du paquet (les sessions faites ici restent reprenables) |

La mémoire d'avant est **sauvegardée** avant d'être touchée (`sauvegardes/`),
chaque recette du paquet **repasse la garde de lecture seule**, et rien n'est
déplié sur le disque. L'import attend la fin d'une analyse en cours. L'outil
ne peut pas savoir si le paquet décrit bien la même instance : à toi de le
vérifier.

```powershell
venv\Scripts\python.exe -m inspectdb.echange exporter <instance> -o paquet.zip
venv\Scripts\python.exe -m inspectdb.echange voir paquet.zip
venv\Scripts\python.exe -m inspectdb.echange importer paquet.zip <instance> --mode fusion
```

Les sessions d'avant cette organisation (`sessions/<nom>/`) sont rangées sous
leur instance au premier lancement ; le descripteur de la première devient la
mémoire, et chaque original est gardé à côté de sa session
(`descripteur_avant_migration.json`).

## Reprendre après une coupure

Tout est sur disque au fil de l'eau, dans `instances/<instance>/sessions/<nom>/` :

| Fichier | Contenu |
|---|---|
| `journal.jsonl` | la trace : chaque message, réponse, requête, décision |
| `etat.json` | la directive, où en est la boucle (message en instance, demandes en cours), le compte rendu |
| `injections.json` | les consignes injectées pas encore parties |

et, un cran au-dessus, `descripteur.json` — la mémoire, à jour à chaque étape.

Quota Copilot, session M365 expirée, fenêtre fermée, arrêt de l'outil :
rouvrir l'outil, choisir la session dans la liste, **▶ Démarrer**. Elle
repart dans une conversation neuve, réamorcée avec la mémoire de l'instance,
la directive, le carnet de Copilot et les dernières étapes. Une requête déjà
approuvée n'est pas redemandée ; un résultat non encore validé est rejoué.

Quand la mémoire de l'instance est devenue grosse, une conversation neuve
s'ouvre en **deux messages** : la consigne seule d'abord (Copilot répond
« prêt »), puis la mémoire et la directive. C'est un échange Copilot de plus
par conversation neuve, pas une anomalie.

Ne sont jamais écrits : le mot de passe SQL, les lignes brutes des résultats
(le journal garde seulement ce que tu as laissé partir) — et, avec le coffre,
ni l'adresse du serveur ni le compte. Une session faite **avant** le coffre
garde le nom du serveur dans sa propre trace ; et le nom que le serveur se
donne lui-même, relevé au catalogue, fait partie de la mémoire.

## Garde-fous

- **Le cadre** : débogage de la production, pas de qualité des données, pas
  de données sansibles ni d'identités chez Copilot — il prime sur la directive
  (voir « Le cadre »).
- **Le coffre** : les comptes d'accès y sont chiffrés, liés au poste ; un mot
  de passe enregistré ne se relit plus dans l'outil, et ni l'URL ni le login
  ne vont dans les fichiers de session.
- **Lecture seule** : une seule instruction `SELECT`/`WITH` par demande,
  mots-clés d'écriture refusés, tables de secrets refusées, transaction
  toujours annulée, `ApplicationIntent=ReadOnly`, délais et plafonds de lignes.
- **Périmètre** : une base non cochée n'est pas interrogeable — même si la
  mémoire la connaît (elle reste consultable, pas interrogeable).
- **Vérité du catalogue** : ce que Copilot consigne est confronté au catalogue
  relevé ; une table ou une colonne inventée est rejetée, et le rejet lui est
  rendu. Une recette passe la garde de lecture seule avant d'être gardée.
- **Clôture** : une exploration (session sans directive) ne se déclare pas
  terminée tant qu'une base du périmètre n'a pas été relevée — elle peut en
  revanche s'arrêter et reprendre à volonté ; une directive, tant qu'il manque
  le compte rendu.

## Le descripteur

```
instance, perimetre, serveurs_lies, synthese, couverture
bases.<base>            description, domaine
  .schemas.<schema>
    .tables.<table>     type, role, domaine, description, lignes, cle_primaire
      .colonnes.<col>   type, nullable, description, …
    .routines, .synonymes
liens[]                 id, type, inter_base, cardinalite, confiance,
                        justification, preuves, origine
  .source / .cible      base, schema, objet, colonnes
domaines.<domaine>      description, objets
notes[]                 id, sujet, texte, objets, session, preuves
recettes[]              id, titre, base, requete, description, eprouvee
sessions[]              nom, directive, etat, debut, fin, compte_rendu, carnet
```

Types de lien : `fk_declaree`, `dependance`, `synonyme` (lus dans le
catalogue) ; `fk_implicite`, `homologue`, `flux`, `autre` (établis par Copilot,
justification obligatoire). `preuves` renvoie aux étapes du journal, qualifiées
par leur session (`<session>:E0007`). Une recette est `eprouvee` quand cette
requête, à la lettre, a tourné sans erreur — dans la boucle ou par une
extraction.

## Extraire des données en CSV

La boucle ne garde aucune ligne : un résultat n'y vit que le temps d'être
validé, et plafonné (200 lignes rapatriées, 50 montrées à Copilot). Pour sortir
des données, on ne passe donc pas par Copilot : il **rédige** la requête, et
l'outil l'**exécute en entier** vers un fichier.

Le plus simple est de le demander dans la **directive** (« extrais la liste
des … ») : Copilot a pour règle de ne pas faire défiler les lignes page par
page, mais de mettre la requête au point (`COUNT(*)` pour le volume, `TOP 5`
pour la forme), de la consigner en **recette**, et de la donner dans son
compte rendu.

- **📤 Extraire en CSV…** (onglet Échanges, ou panneau de validation d'un
  résultat) : les **recettes** de la mémoire d'abord, puis les requêtes
  exécutées dans la session. On en choisit une, on la retouche au besoin
  (retirer un `TOP`, un `OFFSET … FETCH`), et ses lignes vont droit dans un CSV
  sur le poste. Rien ne part chez Copilot. Une recette ainsi exécutée devient
  « éprouvée ».
- **💾 Ces lignes en CSV…** (panneau de validation) : les lignes affichées,
  telles quelles, sans rien réexécuter.

L'extraction ouvre sa propre connexion : elle marche sans démarrer la boucle
ni Edge — sur une session choisie dans la liste, ou sans session du tout pour
rejouer une recette (bases cochées dans le périmètre) — et ne dérange pas une
analyse en cours. Mêmes garde-fous que la boucle (lecture seule, périmètre).
Le journal en garde la requête, le fichier et le nombre de lignes — jamais les
lignes. Une extraction interrompue ou en erreur ne laisse pas de fichier
incomplet.

Le CSV est fait pour Excel en français : séparateur `;`, UTF-8 avec BOM, dates
ISO, décimales au point.

## Diagramme de classes UML

Depuis l'onglet Mémoire de l'instance (**📐 Diagramme UML…**), ou en ligne de
commande à partir du JSON :

```powershell
venv\Scripts\python.exe -m inspectdb.uml instances\<instance>\descripteur.json -o schema.html
venv\Scripts\python.exe -m inspectdb.uml instances\<instance>\descripteur.json -o uml.puml --decouper base --colonnes cles
```

| Dans le descripteur | Dans le diagramme |
|---|---|
| base, schéma | paquets imbriqués |
| table, vue | classe, stéréotypée par son rôle (« vue », « référentiel »…) |
| colonne | attribut `nom : type`, marqué « PK », « FK », `[0..1]` si facultatif |
| clé étrangère déclarée | association pleine, multiplicités `*` → `1` ou `0..1` |
| clé étrangère implicite | association pointillée « implicite » |
| homologue, flux, dépendance vue → table | pointillé, étiqueté |
| lien entre deux bases | marqué inter-base (rouge en PlantUML) |

L'extension du fichier choisit la sortie : `.html` (page qui s'ouvre dans le
navigateur), `.mmd` (Mermaid), `.md` (Markdown + Mermaid), `.puml` (PlantUML).

Une instance entière ne tient pas sur un diagramme lisible : `--base`,
`--domaine`, `--colonnes cles|aucune`, `--liees`, `--decouper base|domaine`.
Une table d'en face hors de la sélection reste dessinée, vide, marquée
« externe » — les liens entre bases ne disparaissent pas d'un diagramme par
base.

La page HTML charge la bibliothèque Mermaid depuis un CDN ; le schéma, lui, ne
quitte pas le poste. PlantUML demande Java (ou un serveur PlantUML interne) :
ne pas coller le `.puml` dans le serveur PlantUML public, il recevrait la
structure de l'instance.

## Tests

```powershell
$env:PYTHONIOENCODING='utf-8'
venv\Scripts\python.exe tests\test_coeur.py     # cœur : garde, protocole et cadre, boucle, reprise, mémoire, coffre, paquets
venv\Scripts\python.exe tests\test_ui.py        # interface : simulation, mode coffre, export/import
venv\Scripts\python.exe tests\test_console.py   # Playwright dans Edge, contre une fausse page
```

## Si la page Copilot change

Tout ce qui dépend de la page est en tête de `inspectdb/console.py` :
`SAISIE`, `REPONSE`, `ARRET`, `TEMPORAIRE`. C'est le seul endroit à recalibrer.
Si un message reste bloqué dans la zone de saisie, réduire « Taille max d'un
message » dans les réglages.

## Licence — à lire avant d'intégrer

**InspectDB n'est pas open source au sens de l'OSI. Il est *source-available*.**
Le code est lisible, modifiable et redistribuable, mais son usage en production
est restreint — voir [`LICENSE`](LICENSE) (Business Source License 1.1).

| Vous êtes… | |
|---|---|
| Un **établissement sensible**, pour votre propre fonctionnement | ✅ Usage libre et gratuit |
| Un particulier, un chercheur, un enseignant | ✅ Usage libre |
| Une **ESN**, un intégrateur, un éditeur | 🔴 Licence commerciale requise |

Le 2030-08-24, cette version bascule automatiquement sous **AGPL-3.0**. La
bascule vaut version par version.

Pour une licence commerciale, un partenariat ou une intégration :
**gauthier.sornet@gmail.com**

© 2026 Gauthier Sornet
