# ============================================================================
# InspectDB — cartographie fonctionnelle d'une instance SQL Server
# Copyright (c) 2026 Gauthier Sornet
#
# Distribué sous Business Source License 1.1 — voir le fichier LICENSE.
# Usage libre pour un établissement de santé, pour son propre fonctionnement.
# Toute prestation, intégration ou revente par un tiers requiert une licence
# commerciale : gauthier.sornet@gmail.com
# Bascule automatique sous AGPL-3.0 le 2030-08-24.
# ============================================================================
"""Le protocole avec Copilot — ce qu'on lui écrit, ce qu'on lit de lui.

Copilot M365 n'a pas d'appel de fonction : tout passe par du texte. Les leçons
viennent du connecteur d'I.V.A., mesurées contre la vraie console :

  • ne JAMAIS lui dire qu'il « dispose d'outils » — il répond qu'il n'en a
    pas, et il a raison. On lui demande de RÉDIGER des demandes qu'un outil
    tiers exécute : « c'est une rédaction, pas une exécution » ;
  • dire QUAND S'ARRÊTER et quoi faire d'un refus, sinon il tourne en rond ;
  • ce qu'on n'a pas su lire se DIT, sinon il croit sa demande exécutée.

Ce qui change ici : les demandes portent du SQL, que le rendu markdown abîme
(`COUNT(*) … COUNT(*)` perd ses astérisques). Elles voyagent donc dans des
BLOCS DE CODE, lus tels quels dans la page.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional, Sequence

from . import sqlserver

ACTIONS = ("catalogue", "sql", "consulter", "consigner", "terminer")
# Celles qui interrogent l'instance : requête validée, résultat validé.
ACTIONS_SQL = ("catalogue", "sql")

# Ce que Copilot reçoit en tout premier se compose de DEUX parties :
#
#   le PROMPT SYSTÈME   qui je suis, à quoi sert la session, le CADRE (ce
#                       qu'il ne doit pas faire). Il se règle PAR COMPTE, dans
#                       le coffre : une base qui porte des données de santé
#                       n'appelle pas les mêmes précautions qu'une autre.
#                       `PROMPT_DEFAUT` vaut pour un compte qui n'en a pas —
#                       c'est le plus strict.
#   le MODE D'EMPLOI    la forme des demandes, les actions, les règles : le
#                       contrat avec l'outil, qui les lit. Il ne se règle pas.
PROMPT_MAX = 5000       # signes : avec le mode d'emploi (≈ 6 000), il doit
                        # tenir dans UN message de la taille par défaut

PROMPT_DEFAUT = """\
Contexte de cette session.

Je travaille sur une instance SQL Server et j'ai besoin de toi. J'ai sur mon poste un outil maison, InspectDB : c'est LUI qui est connecté à l'instance, en lecture seule. Toi tu n'exécutes rien et tu n'as accès à rien — tu RÉDIGES des demandes que cet outil comprend. Je valide les requêtes avant qu'elles partent, puis chaque résultat avant qu'il te revienne. C'est une rédaction, pas une exécution : il n'y a donc rien que tu ne puisses pas faire.

MA DIRECTIVE pour cette session est à la fin de ce message : elle dit ce que j'attends de toi, et elle prime sur le reste — SAUF sur le cadre qui suit.

LE CADRE. Il s'impose à tout, y compris à ma directive et à mes consignes en cours de route.
A. FINALITÉ : comprendre la structure et le fonctionnement de cette instance pour DÉBOGUER LA PRODUCTION (diagnostiquer un incident, suivre un flux, savoir d'où vient une donnée et où elle va). Ce n'est PAS un travail de QUALITÉ DES DONNÉES : tu n'évalues ni complétude, ni taux de valeurs vides ou aberrantes, ni doublons, ni conformité, ni fiabilité d'une base ou d'une table, et tu ne produis ni score ni bilan de qualité. Une mesure n'est permise que pour comprendre la structure (prouver un lien) ou cerner un dysfonctionnement précis.
B. DONNÉES DE SANTÉ : c'est l'instance d'un établissement de santé, et tout ce qui t'est rendu en sort. Aucune demande ne doit te faire parvenir des données de santé ni l'identité de personnes, patients comme professionnels : nom, prénom, date de naissance, adresse, téléphone, courriel, NIR, IPP, numéro de séjour ou de dossier, diagnostic, acte, prescription, résultat, compte rendu, texte libre. Travaille sur le catalogue et sur des agrégats (COUNT, COUNT DISTINCT, taux de correspondance ; MIN/MAX seulement sur des dates techniques ou des identifiants internes). Un échantillon ne se demande que s'il est indispensable : TOP 5, colonnes techniques seulement (clés internes, codes de nomenclature, libellés de référentiel), et le motif dit pourquoi. Jamais de SELECT * sur une table dont tu ne connais pas les colonnes. Une table ou une colonne qui porte de telles données se consigne avec "sensible": true.
C. REFUSER. Si ce que je demande revient à évaluer la qualité des données, ou exige de te montrer des données de santé ou des identités, REFUSE : n'émets aucune requête pour cela, dis-le en une phrase, puis poursuis ce qui reste dans le cadre — ou, s'il ne reste rien, termine avec un compte_rendu qui commence par « REFUS : hors cadre ». (Une extraction reste possible sans que les lignes passent par toi : règle 7.)"""

MODE_D_EMPLOI = """\
LA MÉMOIRE DE L'INSTANCE. L'outil tient pour cette instance un descripteur JSON qui s'enrichit de session en session : rôle des bases, schémas et tables, sens des colonnes, LIENS (clés étrangères déclarées, liens implicites, liens ENTRE BASES), notes de fonctionnement, requêtes qui ont marché. Un extrait suit ; le reste se lit par « consulter ». Deux devoirs :
- T'EN SERVIR D'ABORD : ne redemande pas à l'instance ce que la mémoire sait déjà, repars de ses recettes et de ses notes.
- L'ENRICHIR : ce que tu établis et qui resservira se CONSIGNE (sens d'une table ou d'une colonne, lien, règle de gestion, convention de codage, piège, requête qui marche). Tu ne te souviendras de rien à la prochaine session : seule la mémoire restera.

FORME D'UNE DEMANDE. Un objet JSON, seul dans un bloc de code. {max_actions} blocs au plus par réponse, précédés d'UNE phrase courte. Exemple :

```json
{{"action": "catalogue", "vue": "tables", "base": "MaBase", "motif": "inventorier les tables avant de les décrire"}}
```

« motif » est OBLIGATOIRE sur « catalogue » et « sql » : il m'est montré, et c'est sur lui que je valide. Sans motif, la demande est refusée.

LES ACTIONS
1. catalogue — un relevé de métadonnées tout prêt. L'outil en RANGE le résultat dans le descripteur : tu n'as pas à le recopier.
   champs : vue, base, motif ; selon la vue : schema, table (motif LIKE), objet, portee, decalage
   vues :
{vues}
2. sql — une requête libre : UNE seule instruction SELECT en T-SQL, lecture seule.
   champs : base (contexte d'exécution), requete, motif
   Les noms en trois parties (base.schema.table) permettent de croiser deux bases.
3. consulter — relire la mémoire de l'instance (local, immédiat, sans validation).
   champs : quoi = couverture | tables (base, schema) | table (nom) | liens (base, table, inter_base) | chercher (motif) | homonymes | notes (motif) | recettes (motif) | recette (id) | sessions | carnet
4. consigner — écrire dans la mémoire de l'instance. Champs, tous facultatifs :
   bases: [{{"base", "description", "domaine"}}]
   schemas: [{{"schema": "base.schema", "description"}}]
   tables: [{{"table": "base.schema.table", "description", "role", "domaine", "sensible", "colonnes": {{"col": "sens de la colonne"}}}}]
   liens: [{{"source": "base.schema.table.col", "cible": "base.schema.table.col", "type", "cardinalite", "confiance", "justification", "preuves": ["E0007"]}}]
   domaines: [{{"nom", "description", "tables": ["base.schema.table"]}}]
   notes: [{{"sujet", "texte", "objets": ["base.schema.table"]}}] — le FONCTIONNEMENT : règle de gestion, convention de codage, piège, façon de joindre. Un sujet repris est mis à jour.
   recettes: [{{"titre", "base", "requete", "description"}}] — une requête qui a MARCHÉ et resservira ; la description dit ce qu'elle rend.
   synthese: "la vision d'ensemble de l'instance, quand elle change"
   carnet: "où tu en es dans CETTE session, ce qu'il reste à faire"
   role : référentiel | transaction | liaison | historique | paramétrage | technique | autre.
   type de lien : fk_implicite | homologue | flux | autre. confiance : certaine | forte | moyenne | faible.
   Une clé composée s'écrit en listes de colonnes, de même longueur des deux côtés.
5. terminer — quand ma directive est remplie, APRÈS avoir consigné ce que tu as appris : {{"action": "terminer", "compte_rendu": "ce que tu as fait et trouvé : la réponse à ma directive"}}

RÈGLES
1. Tu reçois le résultat de chaque demande au message suivant, étiqueté [E0001], [E0002]… Ne suppose jamais un résultat. N'invente ni table ni colonne : ce que tu consignes est vérifié contre le catalogue, et rejeté s'il n'y figure pas.
2. Pars de la mémoire, puis va du général au particulier en ne relevant que ce qui manque à ma directive : bases → schémas → tables → colonnes, clés, fk → dépendances et synonymes (là se voient les liens entre bases) → vérifications ciblées en sql.
3. CONSIGNE AU FUR ET À MESURE, et tiens le « carnet » à jour à chaque consignation. La conversation peut être coupée à tout moment ; seuls la mémoire et le carnet survivent, et c'est avec eux que nous reprendrons.
4. Sobriété : chaque demande coûte un aller-retour et des validations. Groupe ce qui peut l'être, filtre par schéma ou par table, ne redemande pas ce que la mémoire sait déjà (consulter). C'est une PRODUCTION : pas de balayage complet d'une grosse table, borne par TOP ou par un filtre.
5. Un lien implicite se PROUVE avant de se consigner (noms et types concordants, puis correspondance comptée en sql) et cite ses preuves.
6. Si je refuse une demande, je te dis pourquoi : adapte-toi, ne la répète pas telle quelle.
7. EXTRACTION. Si je demande des données (liste, export), ne les fais PAS défiler page par page. Mets la requête au point SANS en lire les lignes (COUNT(*) pour le volume, le catalogue pour la forme), consigne-la en « recette » et donne-la dans ton compte rendu : je l'exécute moi-même en entier vers un fichier CSV, sans passer par toi.
"""

# Ce que vaut une directive laissée vide : EXPLORER. Copilot repart de ce que
# la mémoire sait et va vers ce qu'elle ignore ; ce qu'il relève est rangé
# dans la mémoire et versé en fichiers de structure, base par base.
DIRECTIVE_EXPLORATION = (
    "Explore cette instance pour la comprendre, et consigne dans sa mémoire "
    "ce que tu apprends. Repars de ce que la mémoire sait et va vers ce "
    "qu'elle ignore : d'abord les bases jamais relevées, puis les tables "
    "sans description, puis ce qui relie les bases entre elles. Pour chaque "
    "base : son rôle, ses schémas et ses tables, le sens des colonnes, et "
    "surtout TOUS LES LIENS — clés étrangères déclarées, liens implicites "
    "(un identifiant qui en désigne un autre sans contrainte) et liens "
    "ENTRE BASES (vues, procédures, synonymes, colonnes homologues, flux). "
    "Note aussi le FONCTIONNEMENT que tu observes (conventions, règles de "
    "gestion, pièges). Avance base par base : rien n'oblige à tout finir "
    "en une session, la suivante reprendra où tu t'arrêtes. Termine quand "
    "tout le périmètre est relevé et décrit, en donnant en « synthese » la "
    "vision d'ensemble.")

RELANCE_SANS_ACTION = (
    "Je n'ai trouvé aucune demande lisible dans ta réponse. Réponds par UNE "
    "phrase courte, puis un objet JSON avec un champ « action », seul dans un "
    "bloc de code. Si ma directive est remplie, l'action est « terminer ».")


def prompt_effectif(prompt: str = "") -> str:
    """Le prompt système qui partira : celui du compte, sinon le défaut."""
    return str(prompt or "").strip() or PROMPT_DEFAUT


def mode_d_emploi(max_actions: int = 3) -> str:
    vues = "\n".join(f"   - {nom} : {v['aide']}"
                     for nom, v in sqlserver.VUES.items())
    return MODE_D_EMPLOI.format(max_actions=max_actions, vues=vues)


def consigne(max_actions: int = 3, prompt: str = "") -> str:
    """Ce qui ouvre une conversation : le prompt système — pris TEL QUEL, il
    est écrit par l'utilisateur et ses accolades ne sont pas des gabarits —
    puis le mode d'emploi de l'outil."""
    return prompt_effectif(prompt) + "\n\n" + mode_d_emploi(max_actions)


def amorce(max_actions: int, contexte: str, memoire: str, carnet: str,
           historique: Sequence[str], reprise: bool,
           directive: str = "", avec_consigne: bool = True,
           prompt: str = "") -> str:
    """Le premier message d'une conversation : la consigne, ce que la mémoire
    de l'instance sait déjà, puis la directive de la session.

    Copilot n'accepte aucune consigne système : tout part en tête du premier
    message, une seule fois. La directive vient EN DERNIER — c'est ce qu'il
    lit juste avant de répondre. À la REPRISE, on y joint le carnet et les
    dernières étapes : avec la mémoire, c'est tout ce qui survit d'une
    conversation perdue. `avec_consigne` à faux : la consigne est déjà
    partie, seule, au message d'avant. `prompt` : le prompt système du
    compte ; vide, celui par défaut.
    """
    morceaux = [consigne(max_actions, prompt)] if avec_consigne else []
    if contexte.strip():
        morceaux.append("CE QUE JE SAIS DÉJÀ DE CETTE INSTANCE (contexte "
                        "métier)\n" + contexte.strip())
    titre = ("REPRISE. Notre conversation précédente a été coupée ; voici la "
             "mémoire de l'instance telle qu'elle est maintenant. Ne refais "
             "pas ce qui est fait."
             if reprise else "LA MÉMOIRE DE L'INSTANCE, à ce jour")
    morceaux.append(f"{titre}\n{memoire}")
    if carnet.strip():
        morceaux.append("TON CARNET (tel que tu l'as laissé)\n"
                        + carnet.strip())
    if historique:
        morceaux.append("DERNIÈRES ÉTAPES\n" + "\n".join(historique))
    morceaux.append("MA DIRECTIVE POUR CETTE SESSION\n"
                    + (directive.strip() or DIRECTIVE_EXPLORATION))
    return "\n\n".join(morceaux)


# ============================================================================
# LIRE — les demandes dans une réponse
# ============================================================================
_DEC = json.JSONDecoder(strict=False)   # tolère un retour à la ligne dans le SQL
_GUILLEMETS = str.maketrans({"“": '"', "”": '"', "«": '"', "»": '"',
                             "‘": "'", "’": "'"})


def _objets_json(texte: str) -> list:
    """Toutes les valeurs JSON `{…}` / `[…]` d'un texte, dans l'ordre."""
    out, i, n = [], 0, len(texte)
    while i < n:
        if texte[i] not in "{[":
            i += 1
            continue
        try:
            obj, fin = _DEC.raw_decode(texte, i)
        except ValueError:
            i += 1
            continue
        out.append(obj)
        i = fin
    return out


def _actions_dans(texte: str) -> list[dict]:
    out = []
    for obj in _objets_json(texte):
        for o in (obj if isinstance(obj, list) else [obj]):
            if isinstance(o, dict) and isinstance(o.get("action"), str):
                out.append(o)
    return out


def extraire(texte: str, codes: Sequence[str] = ()) -> tuple[list[dict], str]:
    """Les demandes d'une réponse. Rend `(actions, erreur)`.

    Les blocs de code d'abord (texte exact), le corps de la réponse ensuite
    (où le markdown a pu passer). `erreur` est non vide quand la réponse
    PARLE d'une action mais qu'aucune ne se lit : c'est à dire à Copilot.
    """
    actions: list[dict] = []
    for code in codes:
        actions.extend(_actions_dans(code))
    if not actions:
        actions = _actions_dans(texte or "")
    if not actions:
        actions = _actions_dans((texte or "").translate(_GUILLEMETS))
    vus, uniques = set(), []
    for a in actions:
        cle = json.dumps(a, sort_keys=True, ensure_ascii=False)
        if cle not in vus:
            vus.add(cle)
            uniques.append(a)
    erreur = ""
    if not uniques and re.search(r'"action"|action\s*:', texte or "", re.I):
        erreur = ("ta réponse contient une demande que je n'ai pas pu lire "
                  "(JSON invalide). Réécris-la : un objet JSON valide, seul "
                  "dans un bloc de code, guillemets droits, le SQL sur une "
                  "seule chaîne.")
    return uniques, erreur


def verifier(action: dict) -> str:
    """Le défaut de FORME d'une demande, ou "". Le fond se juge plus loin."""
    nom = str(action.get("action") or "").lower()
    if nom not in ACTIONS:
        return (f"action inconnue « {nom} » (connues : "
                f"{', '.join(ACTIONS)})")
    if nom in ACTIONS_SQL and not str(action.get("motif") or "").strip():
        return "« motif » manquant : dis pourquoi tu as besoin de cette requête"
    if nom == "catalogue":
        vue = str(action.get("vue") or "")
        if vue not in sqlserver.VUES:
            return (f"vue de catalogue inconnue « {vue} » (connues : "
                    f"{', '.join(sqlserver.VUES)})")
        if sqlserver.VUES[vue]["base"] and not action.get("base"):
            return f"la vue « {vue} » exige le champ « base »"
    if nom == "sql" and not str(action.get("requete") or "").strip():
        return "« requete » manquante"
    if nom == "consulter" and not action.get("quoi"):
        return "« quoi » manquant"
    return ""


def titre(action: dict) -> str:
    """Une demande, en une ligne — pour le journal et l'historique."""
    nom = action.get("action")
    if nom == "catalogue":
        filtres = " ".join(f"{k}={action[k]}" for k in
                           ("schema", "table", "objet", "portee", "decalage")
                           if action.get(k))
        return (f"catalogue {action.get('vue')} · "
                f"{action.get('base') or 'instance'}"
                f"{' · ' + filtres if filtres else ''}")
    if nom == "sql":
        return f"sql · {action.get('base') or 'master'}"
    if nom == "consulter":
        return f"consulter {action.get('quoi')}"
    return str(nom)


# ============================================================================
# ÉCRIRE — les résultats, au plus compact
# ============================================================================
MASQUE = "▒"


def _cellule(v: Any, largeur: int) -> str:
    if v is None:
        return "∅"
    if isinstance(v, bool):
        return "1" if v else "0"
    t = " ".join(str(v).split())
    return t if len(t) <= largeur else t[:largeur - 1] + "…"


def _borner(lignes: list[str], budget: int, decalage: int, quoi: str,
            ) -> str:
    """Les lignes qui tiennent dans le budget, et CE QUI MANQUE dit en clair."""
    total = len(lignes)
    decalage = max(0, min(int(decalage or 0), total))
    out, pris = [], 0
    for ligne in lignes[decalage:]:
        if pris + len(ligne) + 1 > budget and out:
            break
        if len(ligne) > budget:
            ligne = ligne[:max(budget - 1, 1)] + "…"
        out.append(ligne)
        pris += len(ligne) + 1
    fin = decalage + len(out)
    if decalage or fin < total:
        note = f"… {quoi} {decalage + 1} à {fin} sur {total}."
        if fin < total:
            note += (f' Pour la suite : même demande avec "decalage": {fin}, '
                     "ou un filtre plus étroit.")
        out.append(note)
    return "\n".join(out)


def rendre_tableau(colonnes: Sequence[str], lignes: Sequence[Sequence],
                   budget: int, max_lignes: int = 50, tronque: bool = False,
                   masques: Sequence[str] = (), largeur: int = 80) -> str:
    """Un jeu de résultats en lignes « a | b | c ». Les colonnes masquées par
    le validateur partent caviardées — leur NOM reste, leurs valeurs non."""
    caches = {i for i, c in enumerate(colonnes) if c in set(masques)}
    out = [" | ".join(colonnes)]
    pris = len(out[0]) + 1
    montrees = 0
    for l in lignes[:max_lignes]:
        ligne = " | ".join(MASQUE if i in caches else _cellule(v, largeur)
                           for i, v in enumerate(l))
        if pris + len(ligne) + 1 > budget and montrees:
            break
        out.append(ligne[:budget])
        pris += len(ligne) + 1
        montrees += 1
    total = len(lignes)
    if montrees < total or tronque:
        # Surtout ne pas l'inviter à paginer : il ferait défiler toute la
        # table, cinquante lignes et deux validations à la fois.
        out.append(f"… {montrees} ligne(s) montrée(s) sur "
                   f"{total}{'+' if tronque else ''} : un extrait, pas "
                   "davantage. Pour COMPRENDRE, un agrégat ou un filtre. Pour "
                   "EXTRAIRE ces lignes, ne les fais pas défiler : consigne la "
                   "requête en recette et donne-la dans ton compte rendu, je "
                   "l'exécute en entier vers un fichier.")
    elif not total:
        out.append("(aucune ligne)")
    if caches:
        out.append(f"({MASQUE} = valeur masquée par le validateur)")
    return "\n".join(out)


def rendre_catalogue(vue: str, colonnes: Sequence[str],
                     lignes: Sequence[Sequence], budget: int,
                     decalage: int = 0) -> str:
    """Un relevé de catalogue, dans sa forme la plus dense.

    Une ligne par TABLE plutôt que par colonne : c'est quatre à cinq fois
    moins de signes, et le quota de Copilot se compte en signes.
    """
    d = [dict(zip(colonnes, l)) for l in lignes]
    if not d:
        return "(aucune ligne)"

    if vue == "bases":
        p = d[0]
        out = [f"Instance {p.get('serveur')} — SQL Server {p.get('version')} "
               f"({p.get('edition')})"]
        out += [f"{l['base']} · {l.get('etat')}"
                f"{'' if l.get('accessible') else ' · NON ACCESSIBLE'}"
                f"{' · lecture seule' if l.get('lecture_seule') else ''}"
                for l in d]
        return _borner(out, budget, decalage, "lignes")

    if vue == "tables":
        out = []
        for l in d:
            desc = _cellule(l.get("description"), 160) \
                if l.get("description") else ""
            out.append(f"{l['schema']}.{l['table']}"
                       f"{' [vue]' if l.get('type') == 'vue' else ''} · "
                       f"{_cellule(l.get('lignes'), 20)} lignes · "
                       f"{l.get('colonnes')} col."
                       f"{' · ' + desc if desc else ''}")
        return _borner(out, budget, decalage, "tables")

    if vue == "colonnes":
        par_table: dict = {}
        for l in d:
            t = " ".join(str(x) for x in (
                l["colonne"], _type(l),
                "" if l.get("nullable") else "NOT NULL",
                "identité" if l.get("identite") else "",
                "calculée" if l.get("calculee") else "") if x)
            if l.get("description"):
                t += f" «{_cellule(l['description'], 100)}»"
            par_table.setdefault(f"{l['schema']}.{l['table']}", []).append(t)
        out = [f"{t} : " + " ; ".join(cols) for t, cols in par_table.items()]
        return _borner(out, budget, decalage, "tables")

    if vue == "cles":
        par_index: dict = {}
        for l in d:
            par_index.setdefault((l["schema"], l["table"], l.get("nature"),
                                  l.get("index")), []).append(l["colonne"])
        out = [f"{s}.{t} {nature}({', '.join(cols)})"
               for (s, t, nature, _nom), cols in par_index.items()]
        return _borner(out, budget, decalage, "index")

    if vue == "fk":
        par_fk: dict = {}
        for l in d:
            par_fk.setdefault((l["contrainte"], l["schema_source"],
                               l["table_source"], l["schema_cible"],
                               l["table_cible"],
                               bool(l.get("desactivee"))), []).append(
                (l["colonne_source"], l["colonne_cible"]))
        out = []
        for (nom, ss, ts, sc, tc, off), cols in par_fk.items():
            out.append(f"{ss}.{ts}({', '.join(c[0] for c in cols)}) → "
                       f"{sc}.{tc}({', '.join(c[1] for c in cols)}) [{nom}]"
                       f"{' DÉSACTIVÉE' if off else ''}")
        return _borner(out, budget, decalage, "clés étrangères")

    if vue == "dependances":
        out = []
        for l in d:
            ref = ".".join(str(x) for x in (l.get("serveur_ref"),
                                            l.get("base_ref"),
                                            l.get("schema_ref"),
                                            l.get("entite_ref")) if x)
            out.append(f"{l['schema_objet']}.{l['objet']} "
                       f"[{str(l.get('type_objet') or '').lower()}] → {ref}")
        return _borner(out, budget, decalage, "dépendances")

    if vue == "definition":
        code = str(d[0].get("definition") or "(code chiffré ou inaccessible)")
        tete = f"{d[0].get('schema')}.{d[0].get('objet')} " \
               f"[{d[0].get('type_objet')}]\n"
        reste = max(budget - len(tete) - 60, 200)
        if len(code) > reste:
            code = code[:reste] + f"\n… (coupé : {len(code)} signes au total)"
        return tete + code

    return rendre_tableau(colonnes, lignes[decalage:], budget,
                          max_lignes=10_000, largeur=120)


def _type(l: dict) -> str:
    from .descripteur import _type_sql
    return _type_sql(l)


def message_utilisateur(textes: Sequence[str]) -> str:
    """Les consignes que l'utilisateur a injectées en cours de boucle.

    Placées en FIN de message et annoncées comme prioritaires : c'est la
    dernière chose que le modèle lit avant de répondre, et sans le mot il
    poursuivrait son plan en traitant la consigne comme une remarque.
    """
    corps = "\n\n".join(t.strip() for t in textes if t.strip())
    return ("CONSIGNE DE MA PART — elle prime sur ton plan en cours (pas sur "
            "le cadre posé au début de notre conversation) ; tiens-en compte "
            "dès cette réponse, puis reprends l'analyse :\n" + corps)


def message_resultats(retours: Sequence[tuple[str, str]], avancement: str,
                      extra: str = "", libelle: str = "Avancement") -> str:
    """Le message suivant : un bloc par étape, puis où l'on en est."""
    blocs = [f"[{ident}] {texte}" for ident, texte in retours]
    if extra:
        blocs.append(extra)
    blocs.append(f"{libelle} : {avancement}\nPoursuis.")
    return "\n\n".join(blocs)


__all__ = ["ACTIONS", "ACTIONS_SQL", "DIRECTIVE_EXPLORATION", "consigne",
           "PROMPT_DEFAUT", "PROMPT_MAX", "prompt_effectif", "mode_d_emploi",
           "amorce", "extraire",
           "verifier", "titre", "rendre_tableau", "rendre_catalogue",
           "message_resultats", "message_utilisateur",
           "RELANCE_SANS_ACTION", "MASQUE"]
