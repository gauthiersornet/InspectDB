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
"""Le DESCRIPTEUR — le livrable : la vision 360° de l'instance, en JSON.

Deux sources l'alimentent, et elles ne se confondent jamais :

  • le CATALOGUE (`ingerer`) : ce que l'instance déclare — bases, schémas,
    tables, colonnes, clés, clés étrangères, dépendances, synonymes. C'est un
    fait, rangé mécaniquement ;
  • COPILOT (`consigner`) : le sens — rôle d'une table, signification d'une
    colonne, lien implicite, domaine fonctionnel. C'est une analyse, et elle
    porte sa justification et ses preuves (les étapes qui la fondent).

Forme générale :

    instance, perimetre, serveurs_lies
    bases → schemas → tables → colonnes          (arborescence, par NOM)
    liens[]                                       (à plat, extrémités qualifiées
                                                   base.schema.objet.colonnes —
                                                   c'est ce qui rend les liens
                                                   ENTRE BASES de même rang que
                                                   les autres)
    domaines, synthese, couverture
    notes[]      le FONCTIONNEMENT : règles de gestion, conventions, pièges
    recettes[]   les requêtes qui ont marché, et ce qu'elles rendent
    sessions[]   ce qui a déjà été demandé à cette instance, et répondu

Ce que Copilot consigne est VÉRIFIÉ contre le catalogue : une table ou une
colonne qui n'existe pas est refusée, et le refus lui est rendu.

Le descripteur est la MÉMOIRE de l'instance : il appartient à l'instance, pas
à une session. Chaque session le relit en partant, s'en sert, et l'enrichit —
c'est ce qui fait qu'on ne repart jamais de zéro. Une preuve y est donc
qualifiée par sa session (`session:E0007`) : les numéros d'étape recommencent
à chaque session.
"""

from __future__ import annotations

import copy
import datetime as _dt
import json
import logging
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Optional

from . import garde_sql
from .disque import ecrire_atomique

logger = logging.getLogger("inspectdb.descripteur")

FORMAT = "inspectdb.descripteur/1"

TYPES_LIEN_COPILOT = ("fk_implicite", "homologue", "flux", "autre")
CONFIANCES = ("certaine", "forte", "moyenne", "faible")
# Les deux types qui décrivent une même réalité — une colonne qui en désigne
# une autre. Un lien implicite consigné sur une FK déclarée la COMPLÈTE.
_FAMILLE_RELATION = ("fk_declaree", "fk_implicite")


def maintenant() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def decouper(nom: str) -> list[str]:
    """`base.schema.[ta.ble].col` → ses parties. Les crochets protègent un point."""
    parties, courant, i, n = [], [], 0, len(nom or "")
    while i < n:
        c = nom[i]
        if c == "[":
            j = i + 1
            while j < n:
                if nom[j] == "]":
                    if nom[j:j + 2] == "]]":
                        courant.append("]")
                        j += 2
                        continue
                    break
                courant.append(nom[j])
                j += 1
            i = j + 1
        elif c == ".":
            parties.append("".join(courant).strip())
            courant = []
            i += 1
        else:
            courant.append(c)
            i += 1
    parties.append("".join(courant).strip())
    return parties


def qualifie(*parties: str) -> str:
    return ".".join(p if "." not in p else f"[{p}]" for p in parties if p)


def _cle(d: dict, nom: str) -> Optional[str]:
    """La clé de `d` qui vaut `nom` à la casse près (collations CI)."""
    if nom in d:
        return nom
    bas = (nom or "").lower()
    for k in d:
        if k.lower() == bas:
            return k
    return None


def _type_sql(l: dict) -> str:
    t = str(l.get("type") or "")
    lg, pr, ec = l.get("longueur"), l.get("precision"), l.get("echelle")
    if t in ("varchar", "char", "varbinary", "binary"):
        return f"{t}({'max' if lg == -1 else lg})"
    if t in ("nvarchar", "nchar"):
        return f"{t}({'max' if lg == -1 else (lg or 0) // 2})"
    if t in ("decimal", "numeric"):
        return f"{t}({pr},{ec})"
    if t in ("datetime2", "time", "datetimeoffset") and ec not in (None, 7):
        return f"{t}({ec})"
    return t


def _motif_like(motif: str) -> re.Pattern:
    """Un motif à la LIKE (`%`, `_`) ; sans joker, une simple contenance."""
    m = (motif or "").strip()
    if "%" not in m and "_" not in m.replace("\\_", ""):
        return re.compile(re.escape(m), re.I)
    out = []
    for c in m:
        out.append(".*" if c == "%" else "." if c == "_" else re.escape(c))
    return re.compile("^" + "".join(out) + "$", re.I)


class Descripteur:
    """Le document, son verrou, et les deux façons d'y écrire."""

    def __init__(self, chemin: Optional[Path] = None):
        self.chemin = Path(chemin) if chemin else None
        self.verrou = threading.RLock()
        self.version = 0                      # incrémenté à chaque écriture
        # La session qui écrit en ce moment. Non vide quand le descripteur est
        # la mémoire PARTAGÉE d'une instance : ses preuves en sont qualifiées.
        self.origine = ""
        # Où verser la structure en fichiers lisibles, base par base, à
        # chaque enregistrement (`structure.py`). Posé par l'instance.
        self.dossier_structure: Optional[Path] = None
        self.d: dict = self._neuf()
        if self.chemin and self.chemin.is_file():
            self.charger()

    @staticmethod
    def _neuf() -> dict:
        return {"format": FORMAT, "genere_le": maintenant(), "instance": {},
                "perimetre": [], "serveurs_lies": {}, "bases": {},
                "liens": [], "domaines": {}, "synthese": "",
                "notes": [], "recettes": [], "sessions": []}

    def _preuve(self, p: Any) -> str:
        """Une étape citée, qualifiée par sa session : E0007 → session:E0007."""
        p = str(p).strip()
        if not self.origine or not re.fullmatch(r"E\d+", p):
            return p
        return f"{self.origine}:{p}"

    # ------------------------------------------------------------------
    # Disque
    # ------------------------------------------------------------------
    def charger(self) -> None:
        with self.verrou:
            brut = json.loads(self.chemin.read_text(encoding="utf-8"))
            base = self._neuf()
            base.update(brut)
            self.d = base
            self.version += 1

    def enregistrer(self) -> None:
        """Écriture ATOMIQUE : un fichier à moitié écrit ne remplace jamais
        le précédent — c'est ce qui rend la reprise possible après une coupure."""
        if not self.chemin:
            return
        with self.verrou:
            doc = self.exporter()
            ecrire_atomique(self.chemin, json.dumps(
                doc, ensure_ascii=False, indent=1))
            if self.dossier_structure is not None:
                # La structure, versée en fichiers. Ils sont DÉRIVÉS de ce
                # qui vient d'être écrit : un raté ici n'arrête rien, le
                # prochain enregistrement les refera.
                from . import structure
                try:
                    structure.verser(doc, self.dossier_structure)
                except OSError:
                    logger.warning("fichiers de structure non écrits",
                                   exc_info=True)

    def exporter(self) -> dict:
        """Le document complet, avec ses sections calculées."""
        with self.verrou:
            doc = copy.deepcopy(self.d)
            doc["genere_le"] = maintenant()
            doc["couverture"] = self.couverture()
            membres: dict = {}
            for b, s, t, table in self._tables():
                dom = table.get("domaine")
                if dom:
                    membres.setdefault(dom, []).append(qualifie(b, s, t))
            for nom, objets in membres.items():
                doc["domaines"].setdefault(nom, {"description": ""})
                doc["domaines"][nom]["objets"] = sorted(objets)
            return doc

    def _touche(self) -> None:
        self.version += 1

    # ------------------------------------------------------------------
    # Accès
    # ------------------------------------------------------------------
    def definir_perimetre(self, bases: Iterable[str]) -> None:
        with self.verrou:
            self.d["perimetre"] = list(bases)
            for nom in self.d["perimetre"]:
                self._base(nom)
            self._touche()

    def _base(self, nom: str) -> dict:
        bases = self.d["bases"]
        k = _cle(bases, nom)
        if k is None:
            k = nom
            bases[k] = {"description": "", "domaine": "", "releves": {},
                        "schemas": {}}
        return bases[k]

    def _schema(self, base: str, nom: str) -> dict:
        schemas = self._base(base)["schemas"]
        k = _cle(schemas, nom)
        if k is None:
            k = nom
            schemas[k] = {"description": "", "tables": {}, "routines": {},
                          "synonymes": {}}
        return schemas[k]

    def _table(self, base: str, schema: str, nom: str) -> dict:
        tables = self._schema(base, schema)["tables"]
        k = _cle(tables, nom)
        if k is None:
            k = nom
            tables[k] = {"type": "table", "description": "", "role": "",
                         "domaine": "", "cle_primaire": [], "index": [],
                         "colonnes": {}}
        return tables[k]

    def base_connue(self, nom: str) -> Optional[str]:
        """Le nom de la base tel que la mémoire l'écrit, ou `None`."""
        with self.verrou:
            return _cle(self.d["bases"], str(nom or ""))

    def _tables(self):
        for b, base in self.d["bases"].items():
            for s, schema in base["schemas"].items():
                for t, table in schema["tables"].items():
                    yield b, s, t, table

    def resoudre(self, nom: str, colonne: bool = False):
        """Un nom qualifié → `(base, schema, table, colonne|None)` CANONIQUES.

        Lève `LookupError` avec un motif lisible quand l'objet n'est pas au
        catalogue — c'est ce motif qui revient à Copilot.
        """
        p = decouper(nom)
        attendu = 4 if colonne else 3
        if len(p) != attendu:
            raise LookupError(
                f"« {nom} » : nom qualifié attendu en {attendu} parties "
                f"({'base.schema.table.colonne' if colonne else 'base.schema.table'})")
        bases = self.d["bases"]
        b = _cle(bases, p[0])
        if b is None:
            raise LookupError(f"« {nom} » : base « {p[0]} » inconnue du "
                              "descripteur")
        s = _cle(bases[b]["schemas"], p[1])
        if s is None:
            raise LookupError(f"« {nom} » : schéma « {p[1]} » inconnu dans "
                              f"{b} — relève d'abord le catalogue "
                              "(vue « tables »)")
        tables = bases[b]["schemas"][s]["tables"]
        t = _cle(tables, p[2])
        if t is None:
            raise LookupError(f"« {nom} » : table « {p[2]} » inconnue dans "
                              f"{b}.{s} — relève d'abord le catalogue "
                              "(vue « tables »)")
        if not colonne:
            return b, s, t, None
        cols = tables[t]["colonnes"]
        if not cols:
            raise LookupError(f"« {nom} » : les colonnes de {b}.{s}.{t} ne "
                              "sont pas encore relevées (vue « colonnes »)")
        c = _cle(cols, p[3])
        if c is None:
            raise LookupError(f"« {nom} » : colonne « {p[3]} » absente de "
                              f"{b}.{s}.{t}")
        return b, s, t, c

    # ------------------------------------------------------------------
    # INGÉRER — ce que le catalogue déclare
    # ------------------------------------------------------------------
    def ingerer(self, vue: str, base: str, lignes: list[dict], preuve: str,
                complet: bool = True) -> str:
        """Range un relevé de catalogue. Rend une phrase de bilan."""
        preuve = self._preuve(preuve)
        with self.verrou:
            f = getattr(self, f"_ing_{vue}", None)
            if f is None:
                return "non rangé dans le descripteur"
            bilan = f(base, lignes, preuve)
            if base:
                rel = self._base(base)["releves"].setdefault(
                    vue, {"complet": False, "preuves": []})
                rel["complet"] = rel["complet"] or complet
                if preuve not in rel["preuves"]:
                    rel["preuves"].append(preuve)
            self._touche()
            return bilan

    def _ing_bases(self, _base, lignes, preuve) -> str:
        for l in lignes:
            if not self.d["instance"] and l.get("serveur"):
                self.d["instance"] = {"serveur": l.get("serveur"),
                                      "version": l.get("version"),
                                      "edition": l.get("edition"),
                                      "releve": preuve}
            nom = l["base"]
            b = self._base(nom)
            b.update({"etat": l.get("etat"), "collation": l.get("collation"),
                      "compatibilite": l.get("compatibilite"),
                      "creee_le": l.get("creee_le"),
                      "accessible": bool(l.get("accessible")),
                      "dans_perimetre": _cle(
                          {p: 1 for p in self.d["perimetre"]}, nom) is not None})
        return f"{len(lignes)} base(s) connues de l'instance"

    def _ing_serveurs_lies(self, _base, lignes, preuve) -> str:
        for l in lignes:
            self.d["serveurs_lies"][l["serveur_lie"]] = {
                "produit": l.get("produit"),
                "fournisseur": l.get("fournisseur"),
                "source": l.get("source"), "catalogue": l.get("catalogue"),
                "preuve": preuve}
        return f"{len(lignes)} serveur(s) lié(s)"

    def _ing_schemas(self, base, lignes, _preuve) -> str:
        for l in lignes:
            s = self._schema(base, l["schema"])
            s.update({"nb_tables": l.get("tables"), "nb_vues": l.get("vues"),
                      "nb_routines": l.get("routines")})
        return f"{len(lignes)} schéma(s) dans {base}"

    def _ing_tables(self, base, lignes, _preuve) -> str:
        for l in lignes:
            t = self._table(base, l["schema"], l["table"])
            t.update({"type": l.get("type") or "table",
                      "lignes": l.get("lignes"),
                      "nb_colonnes": l.get("colonnes"),
                      "creee_le": l.get("creee_le"),
                      "modifiee_le": l.get("modifiee_le")})
            if l.get("description"):
                t["description_catalogue"] = l["description"]
        return f"{len(lignes)} table(s)/vue(s) rangée(s) dans {base}"

    def _ing_colonnes(self, base, lignes, _preuve) -> str:
        vues = set()
        for l in lignes:
            t = self._table(base, l["schema"], l["table"])
            vues.add((l["schema"], l["table"]))
            cols = t["colonnes"]
            k = _cle(cols, l["colonne"]) or l["colonne"]
            c = cols.setdefault(k, {"description": "", "semantique": ""})
            c.update({"position": l.get("position"), "type": _type_sql(l),
                      "nullable": bool(l.get("nullable")),
                      "identite": bool(l.get("identite")),
                      "calculee": bool(l.get("calculee"))})
            if l.get("defaut"):
                c["defaut"] = l["defaut"]
            if l.get("description"):
                c["description_catalogue"] = l["description"]
        return (f"{len(lignes)} colonne(s) de {len(vues)} table(s) rangées "
                f"dans {base}")

    def _ing_cles(self, base, lignes, _preuve) -> str:
        groupes: dict = {}
        for l in lignes:
            groupes.setdefault((l["schema"], l["table"]), {}).setdefault(
                (l.get("index") or "", l.get("nature")), []).append(
                    (l.get("ordre") or 0, l["colonne"]))
        for (schema, table), index in groupes.items():
            t = self._table(base, schema, table)
            t["index"], t["cle_primaire"] = [], []
            for (nom, nature), cols in index.items():
                colonnes = [c for _, c in sorted(cols)]
                t["index"].append({"nom": nom, "nature": nature,
                                   "colonnes": colonnes})
                if nature == "PK":
                    t["cle_primaire"] = colonnes
        return f"clés et index de {len(groupes)} table(s) rangés dans {base}"

    def _ing_fk(self, base, lignes, preuve) -> str:
        groupes: dict = {}
        for l in lignes:
            groupes.setdefault((l["contrainte"], l["schema_source"],
                                l["table_source"]), []).append(l)
        for (nom, ss, ts), ls in groupes.items():
            ls.sort(key=lambda l: l.get("ordre") or 0)
            p = ls[0]
            self._poser_lien({
                "type": "fk_declaree",
                "source": {"base": base, "schema": ss, "objet": ts,
                           "colonnes": [l["colonne_source"] for l in ls]},
                "cible": {"base": base, "schema": p["schema_cible"],
                          "objet": p["table_cible"],
                          "colonnes": [l["colonne_cible"] for l in ls]},
                "cardinalite": "N:1", "contrainte": nom,
                "confiance": "certaine", "origine": "catalogue",
                "sur_suppression": p.get("sur_suppression"),
                "desactivee": bool(p.get("desactivee")),
                "non_verifiee": bool(p.get("non_verifiee")),
                "preuves": [preuve]})
        return f"{len(groupes)} clé(s) étrangère(s) déclarée(s) dans {base}"

    def _ing_dependances(self, base, lignes, preuve) -> str:
        n = 0
        for l in lignes:
            self._schema(base, l["schema_objet"])["routines"].setdefault(
                l["objet"], {})["type"] = l.get("type_objet")
            cible = {"base": l.get("base_ref") or base,
                     "schema": l.get("schema_ref") or "",
                     "objet": l["entite_ref"], "colonnes": []}
            if l.get("serveur_ref"):
                cible["serveur"] = l["serveur_ref"]
            self._poser_lien({
                "type": "dependance",
                "source": {"base": base, "schema": l["schema_objet"],
                           "objet": l["objet"], "colonnes": [],
                           "nature": l.get("type_objet")},
                "cible": cible, "confiance": "certaine",
                "origine": "catalogue", "preuves": [preuve]})
            n += 1
        return f"{n} dépendance(s) d'objets rangée(s) pour {base}"

    def _ing_synonymes(self, base, lignes, preuve) -> str:
        for l in lignes:
            p = decouper(l.get("cible") or "")
            p = [""] * (4 - len(p)) + p[-4:]
            cible = {"base": p[1] or base, "schema": p[2], "objet": p[3],
                     "colonnes": []}
            if p[0]:
                cible["serveur"] = p[0]
            self._schema(base, l["schema"])["synonymes"][l["synonyme"]] = {
                "cible": l.get("cible")}
            self._poser_lien({
                "type": "synonyme",
                "source": {"base": base, "schema": l["schema"],
                           "objet": l["synonyme"], "colonnes": []},
                "cible": cible, "confiance": "certaine",
                "origine": "catalogue", "preuves": [preuve]})
        return f"{len(lignes)} synonyme(s) rangé(s) pour {base}"

    def _ing_routines(self, base, lignes, _preuve) -> str:
        for l in lignes:
            r = self._schema(base, l["schema"])["routines"].setdefault(
                l["objet"], {})
            r.update({"type": l.get("type_objet"),
                      "modifiee_le": l.get("modifiee_le"),
                      "taille_code": l.get("taille_code")})
            if l.get("table_parente"):
                r["table_parente"] = qualifie(l.get("schema_parent") or "",
                                              l["table_parente"])
        return f"{len(lignes)} routine(s)/vue(s) rangée(s) pour {base}"

    # ------------------------------------------------------------------
    # Liens
    # ------------------------------------------------------------------
    @staticmethod
    def _cle_lien(lien: dict) -> tuple:
        def bout(e):
            return (str(e.get("serveur") or "").lower(),
                    str(e.get("base") or "").lower(),
                    str(e.get("schema") or "").lower(),
                    str(e.get("objet") or "").lower(),
                    tuple(str(c).lower() for c in e.get("colonnes") or ()))
        t = lien.get("type")
        famille = "relation" if t in _FAMILLE_RELATION else t
        return (famille, bout(lien["source"]), bout(lien["cible"]))

    def _poser_lien(self, lien: dict) -> tuple[dict, bool]:
        """Ajoute le lien ou complète celui qui existe. Rend `(lien, neuf)`."""
        s, c = lien["source"], lien["cible"]
        lien["inter_base"] = bool(
            c.get("serveur")
            or str(s.get("base") or "").lower() != str(c.get("base") or "").lower())
        cle = self._cle_lien(lien)
        for existant in self.d["liens"]:
            if self._cle_lien(existant) == cle:
                preuves = existant.setdefault("preuves", [])
                for p in lien.get("preuves") or ():
                    if p not in preuves:
                        preuves.append(p)
                for k, v in lien.items():
                    if k in ("type", "preuves", "origine", "id"):
                        continue
                    # Le catalogue fait foi sur ce qu'il déclare ; l'analyse
                    # complète sans écraser.
                    if existant.get("origine") == "catalogue" \
                            and lien.get("origine") != "catalogue" \
                            and k in ("confiance", "cardinalite") \
                            and existant.get(k):
                        continue
                    if v not in (None, "", []):
                        existant[k] = v
                if lien.get("origine") == "catalogue":
                    existant["origine"] = "catalogue"
                    existant["type"] = lien["type"]
                return existant, False
        lien["id"] = f"L{len(self.d['liens']) + 1:04d}"
        self.d["liens"].append(lien)
        return lien, True

    # ------------------------------------------------------------------
    # CONSIGNER — ce que Copilot établit
    # ------------------------------------------------------------------
    def consigner(self, charge: dict, preuve: str,
                  executees: Optional[set] = None) -> tuple[list, list]:
        """Écrit l'analyse de Copilot. Rend `(acceptés, rejets)` en phrases.

        Rien n'est accepté sur parole : chaque objet cité doit exister au
        catalogue. Un rejet ne bloque pas le reste de la consignation.
        `executees` : les requêtes (normalisées par `norme_sql`) qui ont
        tourné sans erreur dans la session — une recette qui en fait partie
        est marquée éprouvée.
        """
        preuve = self._preuve(preuve)
        acceptes, rejets = [], []
        compte = {"bases": 0, "schemas": 0, "tables": 0, "colonnes": 0,
                  "liens": 0, "domaines": 0, "notes": 0, "recettes": 0}
        with self.verrou:
            for e in _liste(charge.get("bases")):
                try:
                    nom = e.get("base") or e.get("nom") or ""
                    k = _cle(self.d["bases"], nom)
                    if k is None:
                        raise LookupError(f"base « {nom} » inconnue")
                    _poser(self.d["bases"][k], e, ("description", "domaine",
                                                   "role", "remarques"))
                    compte["bases"] += 1
                except LookupError as x:
                    rejets.append(str(x))

            for e in _liste(charge.get("schemas")):
                try:
                    nom = e.get("schema") or ""
                    p = decouper(nom)
                    b = e.get("base") or (p[0] if len(p) == 2 else "")
                    s = p[-1]
                    kb = _cle(self.d["bases"], b)
                    ks = _cle(self.d["bases"][kb]["schemas"], s) if kb else None
                    if ks is None:
                        raise LookupError(f"schéma « {b}.{s} » inconnu")
                    _poser(self.d["bases"][kb]["schemas"][ks], e,
                           ("description", "domaine", "remarques"))
                    compte["schemas"] += 1
                except LookupError as x:
                    rejets.append(str(x))

            for e in _liste(charge.get("tables")):
                try:
                    b, s, t, _ = self.resoudre(e.get("table") or e.get("nom")
                                               or "")
                    table = self.d["bases"][b]["schemas"][s]["tables"][t]
                    _poser(table, e, ("description", "role", "domaine",
                                      "remarques", "sensible"))
                    self._joindre_preuves(table, e, preuve)
                    compte["tables"] += 1
                    cols = e.get("colonnes")
                    if isinstance(cols, dict):
                        cols = [dict(v if isinstance(v, dict)
                                     else {"description": v},
                                     colonne=qualifie(b, s, t, c))
                                for c, v in cols.items()]
                    for ce in _liste(cols):
                        if "colonne" in ce and len(decouper(ce["colonne"])) == 1:
                            ce = dict(ce, colonne=qualifie(b, s, t,
                                                           ce["colonne"]))
                        self._consigner_colonne(ce, compte, rejets)
                except LookupError as x:
                    rejets.append(str(x))

            for e in _liste(charge.get("colonnes")):
                self._consigner_colonne(e, compte, rejets)

            for e in _liste(charge.get("liens")):
                try:
                    self._consigner_lien(e, preuve)
                    compte["liens"] += 1
                except LookupError as x:
                    rejets.append(str(x))

            for e in _liste(charge.get("domaines")):
                nom = str(e.get("nom") or e.get("domaine") or "").strip()
                if not nom:
                    rejets.append("domaine sans « nom »")
                    continue
                dom = self.d["domaines"].setdefault(nom, {"description": ""})
                _poser(dom, e, ("description", "remarques"))
                for objet in _liste_noms(e.get("tables") or e.get("objets")):
                    try:
                        b, s, t, _ = self.resoudre(objet)
                        self.d["bases"][b]["schemas"][s]["tables"][t][
                            "domaine"] = nom
                    except LookupError as x:
                        rejets.append(str(x))
                compte["domaines"] += 1

            for e in _liste(charge.get("notes")):
                try:
                    self._consigner_note(e, preuve)
                    compte["notes"] += 1
                except LookupError as x:
                    rejets.append(str(x))

            for e in _liste(charge.get("recettes")):
                try:
                    self._consigner_recette(e, preuve, executees)
                    compte["recettes"] += 1
                except LookupError as x:
                    rejets.append(str(x))

            if isinstance(charge.get("synthese"), str) \
                    and charge["synthese"].strip():
                self.d["synthese"] = charge["synthese"].strip()
                acceptes.append("synthèse")
            self._touche()

        for quoi, n in compte.items():
            if n:
                acceptes.append(f"{n} {quoi}")
        return acceptes, rejets

    def _consigner_colonne(self, e: dict, compte: dict, rejets: list) -> None:
        try:
            b, s, t, c = self.resoudre(e.get("colonne") or e.get("nom") or "",
                                       colonne=True)
            col = self.d["bases"][b]["schemas"][s]["tables"][t]["colonnes"][c]
            _poser(col, e, ("description", "semantique", "valeurs", "unite",
                            "sensible", "remarques"))
            compte["colonnes"] += 1
        except LookupError as x:
            rejets.append(str(x))

    def _bout(self, valeur: Any, role: str) -> dict:
        """Une extrémité de lien : `base.schema.table[.col]`, ou une liste de
        colonnes de la MÊME table (clé composée)."""
        noms = _liste_noms(valeur)
        if not noms:
            raise LookupError(f"lien sans « {role} »")
        table, colonnes, hors = None, [], False
        for nom in noms:
            p = decouper(nom)
            if len(p) not in (3, 4):
                raise LookupError(f"« {nom} » : attendu base.schema.table"
                                  "[.colonne]")
            kb = _cle(self.d["bases"], p[0])
            connue = kb is not None and bool(
                self.d["bases"][kb]["releves"].get("tables"))
            if connue:
                b, s, t, c = self.resoudre(nom, colonne=len(p) == 4)
            else:
                # Base hors périmètre ou pas encore relevée : on ne peut pas
                # vérifier, donc on le DIT dans le lien plutôt que de refuser
                # un lien inter-base par ailleurs juste.
                b, s, t = kb or p[0], p[1], p[2]
                c = p[3] if len(p) == 4 else None
                hors = True
            if table and table != (b, s, t):
                raise LookupError(f"« {role} » : les colonnes d'une extrémité "
                                  "doivent appartenir à la même table")
            table = (b, s, t)
            if c:
                colonnes.append(c)
        bout = {"base": table[0], "schema": table[1], "objet": table[2],
                "colonnes": colonnes}
        if hors:
            bout["non_verifie"] = True
        return bout

    def _consigner_lien(self, e: dict, preuve: str) -> None:
        source = self._bout(e.get("source"), "source")
        cible = self._bout(e.get("cible"), "cible")
        if source["colonnes"] and cible["colonnes"] \
                and len(source["colonnes"]) != len(cible["colonnes"]):
            raise LookupError("lien : source et cible n'ont pas le même "
                              "nombre de colonnes")
        t = str(e.get("type") or "fk_implicite").lower()
        if t in ("fk", "fk_declaree"):
            t = "fk_implicite"       # seul le catalogue DÉCLARE une FK
        if t not in TYPES_LIEN_COPILOT:
            t = "autre"
        conf = str(e.get("confiance") or "moyenne").lower()
        lien = {"type": t, "source": source, "cible": cible,
                "cardinalite": str(e.get("cardinalite") or ""),
                "confiance": conf if conf in CONFIANCES else "moyenne",
                "origine": "copilot",
                "justification": str(e.get("justification") or ""),
                "preuves": [self._preuve(p) for p in
                            _liste_noms(e.get("preuves"))] + [preuve]}
        if not lien["justification"]:
            raise LookupError(f"lien {qualifie(*_fq(source))} → "
                              f"{qualifie(*_fq(cible))} : « justification » "
                              "obligatoire")
        self._poser_lien(lien)

    def _joindre_preuves(self, cible: dict, source: dict, preuve: str) -> None:
        preuves = cible.setdefault("preuves", [])
        for p in [self._preuve(p) for p in
                  _liste_noms(source.get("preuves"))] + [preuve]:
            if p not in preuves:
                preuves.append(p)

    # ------------------------------------------------------------------
    # Le FONCTIONNEMENT — notes, recettes, sessions
    # ------------------------------------------------------------------
    def _objet_canonique(self, nom: str) -> str:
        """Le nom tel que le catalogue l'écrit, quand il le connaît. Une note
        est du texte libre : un objet inconnu n'y est pas un motif de refus."""
        p = decouper(nom)
        try:
            if len(p) in (3, 4):
                return qualifie(*[x for x in self.resoudre(
                    nom, colonne=len(p) == 4) if x])
            if len(p) == 1:
                return _cle(self.d["bases"], p[0]) or nom
        except LookupError:
            pass
        return nom

    def _consigner_note(self, e: dict, preuve: str) -> None:
        sujet = " ".join(str(e.get("sujet") or e.get("titre") or "").split())
        texte = str(e.get("texte") or e.get("note") or "").strip()
        if not sujet or not texte:
            raise LookupError("note : « sujet » et « texte » obligatoires")
        objets = [self._objet_canonique(o) for o in
                  _liste_noms(e.get("objets") or e.get("tables"))]
        note = next((n for n in self.d["notes"]
                     if n["sujet"].lower() == sujet.lower()), None)
        if note is None:
            note = {"id": f"N{len(self.d['notes']) + 1:04d}",
                    "sujet": sujet[:160], "objets": [], "preuves": []}
            self.d["notes"].append(note)
        # Un même sujet se MET À JOUR : c'est ainsi qu'une note se corrige.
        note.update({"texte": texte[:2000], "session": self.origine,
                     "le": maintenant()})
        for o in objets:
            if o not in note["objets"]:
                note["objets"].append(o)
        if preuve and preuve not in note["preuves"]:
            note["preuves"].append(preuve)

    def _consigner_recette(self, e: dict, preuve: str,
                           executees: Optional[set]) -> None:
        titre = " ".join(str(e.get("titre") or e.get("nom") or "").split())
        requete = str(e.get("requete") or e.get("sql") or "").strip()
        if not titre or not requete:
            raise LookupError("recette : « titre » et « requete » "
                              "obligatoires")
        verdict = garde_sql.analyser(requete)
        if not verdict:
            raise LookupError(f"recette « {titre} » refusée : "
                              f"{verdict.motif}")
        base = str(e.get("base") or "").strip()
        base = _cle(self.d["bases"], base) or base
        recette = next((r for r in self.d["recettes"]
                        if r["titre"].lower() == titre.lower()), None)
        if recette is None:
            recette = {"id": f"R{len(self.d['recettes']) + 1:04d}",
                       "titre": titre[:160]}
            self.d["recettes"].append(recette)
        # Éprouvée : cette requête, à la lettre, a tourné sans erreur — dans
        # la session, ou avant (reconsigner la même ne lui retire rien).
        deja = bool(recette.get("eprouvee")) and norme_sql(
            recette.get("requete") or "") == norme_sql(verdict.sql)
        recette.update({
            "base": base, "requete": verdict.sql,
            "description": str(e.get("description") or
                               recette.get("description") or "").strip()[:1200],
            "eprouvee": deja or bool(executees is not None
                                     and norme_sql(verdict.sql) in executees),
            "session": self.origine, "le": maintenant(), "preuve": preuve})

    # ------------------------------------------------------------------
    # FONDRE — les connaissances venues d'ailleurs (un paquet importé)
    # ------------------------------------------------------------------
    def fusionner(self, doc: dict, priorite: str = "ici") -> dict:
        """Fond dans cette mémoire celle d'un paquet de connaissances.

        Tout ce que le paquet apporte de NEUF est pris : bases, tables,
        colonnes, liens, notes, recettes, sessions passées. Là où les deux
        disent quelque chose de différent, `priorite` tranche : « ici » garde
        ce que cette mémoire savait, « paquet » prend ce que le paquet dit.
        Ce que le catalogue a relevé ici n'est jamais écrasé.

        Une recette repasse la garde de lecture seule : un paquet vient
        d'ailleurs, et une recette s'exécute. Rend le bilan, en compteurs,
        et ses rejets.
        """
        if not isinstance(doc, dict) or not isinstance(doc.get("bases", {}),
                                                       dict):
            raise ValueError("ce n'est pas une mémoire InspectDB")
        paquet_prime = priorite == "paquet"
        bilan = {"bases": 0, "tables": 0, "colonnes": 0, "descriptions": 0,
                 "liens": 0, "notes": 0, "recettes": 0, "sessions": 0,
                 "rejets": []}
        vide = (None, "", [], {})

        def completer(ici: dict, la: dict, champs: tuple) -> None:
            """Ce qui manque ici se prend ; rien n'est écrasé."""
            for k in champs:
                if la.get(k) not in vide and ici.get(k) in vide:
                    ici[k] = copy.deepcopy(la[k])

        def fondre(ici: dict, la: dict, champs: tuple) -> None:
            """Ce que Copilot a ÉTABLI : la priorité tranche un désaccord."""
            for k in champs:
                v = la.get(k)
                if v in vide or ici.get(k) == v:
                    continue
                if ici.get(k) in vide or paquet_prime:
                    ici[k] = copy.deepcopy(v)
                    bilan["descriptions"] += 1

        def joindre(ici: dict, la: dict, cle: str = "preuves") -> None:
            liste = ici.setdefault(cle, [])
            for p in la.get(cle) or ():
                if p not in liste:
                    liste.append(p)

        with self.verrou:
            if not self.d["instance"] and isinstance(doc.get("instance"),
                                                     dict):
                self.d["instance"] = copy.deepcopy(doc["instance"])
            if not self.d["perimetre"]:
                self.d["perimetre"] = [str(p) for p in
                                       doc.get("perimetre") or ()]
            for k, v in (doc.get("serveurs_lies") or {}).items():
                self.d["serveurs_lies"].setdefault(k, copy.deepcopy(v))

            for nb, base in doc["bases"].items():
                if not isinstance(base, dict):
                    continue
                bilan["bases"] += _cle(self.d["bases"], nb) is None
                b = self._base(nb)
                completer(b, base, ("etat", "collation", "compatibilite",
                                    "creee_le"))
                fondre(b, base, ("description", "domaine", "role",
                                 "remarques"))
                for vue, r in (base.get("releves") or {}).items():
                    if not isinstance(r, dict):
                        continue
                    rel = b["releves"].setdefault(
                        vue, {"complet": False, "preuves": []})
                    rel["complet"] = rel["complet"] or bool(r.get("complet"))
                    joindre(rel, r)
                for ns, schema in (base.get("schemas") or {}).items():
                    if not isinstance(schema, dict):
                        continue
                    s = self._schema(nb, ns)
                    completer(s, schema, ("nb_tables", "nb_vues",
                                          "nb_routines"))
                    fondre(s, schema, ("description", "domaine", "remarques"))
                    for nom, r in (schema.get("routines") or {}).items():
                        s["routines"].setdefault(nom, copy.deepcopy(r))
                    for nom, r in (schema.get("synonymes") or {}).items():
                        s["synonymes"].setdefault(nom, copy.deepcopy(r))
                    for nt, table in (schema.get("tables") or {}).items():
                        if not isinstance(table, dict) or not isinstance(
                                table.get("colonnes", {}), dict):
                            bilan["rejets"].append(
                                f"table {qualifie(nb, ns, nt)} illisible")
                            continue
                        if _cle(s["tables"], nt) is None:
                            s["tables"][nt] = dict(
                                self._table(nb, ns, nt),
                                **copy.deepcopy(table))
                            bilan["tables"] += 1
                            bilan["colonnes"] += len(table.get("colonnes")
                                                     or ())
                            continue
                        t = self._table(nb, ns, nt)
                        completer(t, table, (
                            "lignes", "nb_colonnes", "creee_le",
                            "modifiee_le", "description_catalogue",
                            "cle_primaire", "index"))
                        fondre(t, table, ("description", "role", "domaine",
                                          "remarques", "sensible"))
                        joindre(t, table)
                        for nc, col in (table.get("colonnes") or {}).items():
                            if not isinstance(col, dict):
                                continue
                            kc = _cle(t["colonnes"], nc)
                            if kc is None:
                                t["colonnes"][nc] = copy.deepcopy(col)
                                bilan["colonnes"] += 1
                                continue
                            completer(t["colonnes"][kc], col, (
                                "position", "type", "defaut",
                                "description_catalogue"))
                            fondre(t["colonnes"][kc], col, (
                                "description", "semantique", "valeurs",
                                "unite", "sensible", "remarques"))

            connus = {self._cle_lien(l): l for l in self.d["liens"]}
            for l in doc.get("liens") or ():
                try:
                    lien = copy.deepcopy(l)
                    cle = self._cle_lien(lien)
                except (TypeError, KeyError, AttributeError):
                    bilan["rejets"].append("un lien illisible")
                    continue
                existant = connus.get(cle)
                if existant is None:
                    lien.pop("id", None)
                    connus[cle] = self._poser_lien(lien)[0]
                    bilan["liens"] += 1
                    continue
                joindre(existant, lien)
                if lien.get("origine") == "catalogue":
                    existant["origine"], existant["type"] = ("catalogue",
                                                             lien["type"])
                elif existant.get("origine") != "catalogue":
                    fondre(existant, lien, ("type", "cardinalite",
                                            "confiance", "justification"))

            for nom, dom in (doc.get("domaines") or {}).items():
                if isinstance(dom, dict):
                    fondre(self.d["domaines"].setdefault(
                        nom, {"description": ""}), dom,
                        ("description", "remarques"))
            if isinstance(doc.get("synthese"), str):
                fondre(self.d, doc, ("synthese",))

            for n in doc.get("notes") or ():
                if not (isinstance(n, dict) and str(n.get("sujet") or "")
                        .strip() and str(n.get("texte") or "").strip()):
                    bilan["rejets"].append("une note sans sujet ou sans texte")
                    continue
                ici = next((x for x in self.d["notes"] if x["sujet"].lower()
                            == str(n["sujet"]).strip().lower()), None)
                if ici is None:
                    neuve = copy.deepcopy(n)
                    neuve.update(
                        id=f"N{len(self.d['notes']) + 1:04d}",
                        sujet=str(n["sujet"]).strip()[:160],
                        texte=str(n["texte"]).strip()[:2000],
                        objets=_liste_noms(n.get("objets")),
                        preuves=_liste_noms(n.get("preuves")))
                    self.d["notes"].append(neuve)
                    bilan["notes"] += 1
                    continue
                joindre(ici, n)
                joindre(ici, n, "objets")
                if paquet_prime and str(n["texte"]).strip() != ici["texte"]:
                    ici.update(texte=str(n["texte"]).strip()[:2000],
                               session=n.get("session", ""),
                               le=n.get("le", maintenant()))
                    bilan["notes"] += 1

            for r in doc.get("recettes") or ():
                titre = " ".join(str((r or {}).get("titre") or "").split()) \
                    if isinstance(r, dict) else ""
                verdict = garde_sql.analyser(str(r.get("requete") or "")) \
                    if titre else None
                if not titre or not verdict:
                    bilan["rejets"].append(
                        f"recette « {titre or '?'} » refusée"
                        + (f" : {verdict.motif}" if verdict is not None
                           else ""))
                    continue
                ici = next((x for x in self.d["recettes"]
                            if x["titre"].lower() == titre.lower()), None)
                if ici is None:
                    neuve = copy.deepcopy(r)
                    neuve.update(
                        id=f"R{len(self.d['recettes']) + 1:04d}",
                        titre=titre[:160], requete=verdict.sql,
                        base=str(r.get("base") or ""),
                        description=str(r.get("description") or "")[:1200],
                        eprouvee=bool(r.get("eprouvee")))
                    self.d["recettes"].append(neuve)
                    bilan["recettes"] += 1
                elif norme_sql(ici.get("requete") or "") == norme_sql(
                        verdict.sql):
                    completer(ici, r, ("description", "base"))
                    ici["eprouvee"] = bool(ici.get("eprouvee")
                                           or r.get("eprouvee"))
                elif paquet_prime:
                    ici.update(requete=verdict.sql,
                               base=str(r.get("base") or ici.get("base")
                                        or ""),
                               description=str(r.get("description") or ici
                                               .get("description") or ""
                                               )[:1200],
                               eprouvee=bool(r.get("eprouvee")),
                               session=r.get("session", ""),
                               le=r.get("le", maintenant()))
                    bilan["recettes"] += 1

            noms = {s["nom"] for s in self.d["sessions"]}
            for s in doc.get("sessions") or ():
                if isinstance(s, dict) and s.get("nom") \
                        and s["nom"] not in noms:
                    # Une session faite AILLEURS : ce qu'on lui a demandé et
                    # ce qu'elle a rendu, sans sa trace.
                    self.d["sessions"].append(
                        dict(copy.deepcopy(s), importee=True))
                    noms.add(s["nom"])
                    bilan["sessions"] += 1
            self._touche()
        return bilan

    def ouvrir_session(self, nom: str, directive: str) -> None:
        """Inscrit la session au registre de l'instance (ou la rouvre)."""
        with self.verrou:
            s = next((x for x in self.d["sessions"] if x["nom"] == nom), None)
            if s is None:
                s = {"nom": nom, "debut": maintenant(), "compte_rendu": ""}
                self.d["sessions"].append(s)
            s.update({"directive": directive.strip(), "etat": "en_cours"})
            self._touche()

    def noter_session(self, nom: str, **champs: Any) -> None:
        with self.verrou:
            for s in self.d["sessions"]:
                if s["nom"] == nom:
                    s.update(champs)
                    self._touche()

    def clore_session(self, nom: str, compte_rendu: str) -> None:
        self.noter_session(nom, etat="terminee", fin=maintenant(),
                           compte_rendu=compte_rendu.strip()[:4000])

    def notes_de(self, motif: str = "") -> list[str]:
        rx = _motif_like(motif) if motif.strip() else None
        with self.verrou:
            out = []
            for n in reversed(self.d["notes"]):
                foin = " ".join([n["sujet"], n["texte"], *n["objets"]])
                if rx is None or rx.search(foin):
                    out.append(phrase_note(n))
            return out

    def recettes_de(self, motif: str = "") -> list[str]:
        rx = _motif_like(motif) if motif.strip() else None
        with self.verrou:
            return [phrase_recette(r) for r in reversed(self.d["recettes"])
                    if rx is None or rx.search(" ".join(
                        [r["titre"], r.get("description") or "",
                         r.get("base") or "", r["requete"]]))]

    def recette(self, ident: str) -> str:
        ident = str(ident).strip().lower()
        with self.verrou:
            for r in self.d["recettes"]:
                if ident in (r["id"].lower(), r["titre"].lower()):
                    return (f"{phrase_recette(r)}\nbase : "
                            f"{r.get('base') or '(non précisée)'}\n"
                            f"{r['requete']}")
        raise LookupError(f"recette « {ident} » inconnue (consulter recettes)")

    def eprouver(self, requete: str) -> list[str]:
        """Cette requête vient de tourner en entier (une extraction) : les
        recettes qui la portent, à la lettre, sont désormais éprouvées. Rend
        leurs identifiants."""
        cible = norme_sql(requete)
        with self.verrou:
            faites = [r for r in self.d["recettes"]
                      if not r.get("eprouvee")
                      and norme_sql(r["requete"]) == cible]
            for r in faites:
                r["eprouvee"] = True
            if faites:
                self._touche()
            return [r["id"] for r in faites]

    def sessions_passees(self, sauf: str = "") -> list[str]:
        with self.verrou:
            out = []
            for s in reversed(self.d["sessions"]):
                if s["nom"] == sauf:
                    continue
                if s.get("compte_rendu"):
                    issue = _bref(s["compte_rendu"], 260)
                else:
                    issue = ("terminée, sans compte rendu"
                             if s.get("etat") == "terminee"
                             else "non terminée")
                    if s.get("carnet"):
                        issue += (" — où elle en était : "
                                  + _bref(s["carnet"], 200))
                directive = _bref(s.get("directive"), 160) \
                    or "exploration de l'instance"
                out.append(f"{(s.get('debut') or '')[:10]} « {directive} » "
                           f"→ {issue}")
            return out

    def rappel(self, texte: str, limite: int = 12) -> dict:
        """Ce que la mémoire contient EN RAPPORT avec un texte (la directive) :
        tables, notes et recettes, les plus citées d'abord. Une recherche par
        mots, sans plus — elle évite à Copilot de redemander ce qu'on sait."""
        mots = _mots(texte)
        if not mots:
            return {"tables": [], "notes": [], "recettes": []}

        def poids(foin: str, facteur: int = 1) -> int:
            bas = _sans_accent(foin)
            entiers = set(re.split(r"[^a-z0-9]+", bas))
            # Un mot court (UF, CR, RDV) ne compte que s'il est là EN ENTIER :
            # « uf » se lit dans uf_code, pas dans « buffer ». Un nom
            # d'objet (rv_id, T_3) se cherche tel quel.
            return facteur * sum(
                1 for m in mots
                if (m in bas if len(m) > 3 or "_" in m else m in entiers))
        with self.verrou:
            tables = []
            for b, s, t, table in self._tables():
                p = (poids(t, 3) + poids(table.get("description") or "", 2)
                     + poids(table.get("domaine") or "")
                     + poids(" ".join(table["colonnes"])))
                if p:
                    tables.append((p, bool(table.get("description")),
                                   qualifie(b, s, t),
                                   table.get("description") or ""))
            tables.sort(key=lambda x: (-x[0], not x[1], x[2]))
            notes = sorted(((poids(" ".join([n["sujet"], n["texte"],
                                             *n["objets"]])), n)
                            for n in self.d["notes"]),
                           key=lambda x: -x[0])
            recettes = sorted(((poids(" ".join(
                [r["titre"], r.get("description") or ""])), r)
                for r in self.d["recettes"]), key=lambda x: -x[0])
            return {
                "tables": [f"{nom}" + (f" — {_bref(d, 110)}" if d else "")
                           for _p, _d, nom, d in tables[:limite]],
                "notes": [phrase_note(n) for p, n in notes[:limite] if p],
                "recettes": [phrase_recette(r) for p, r in recettes[:limite]
                             if p]}

    def ligne_memoire(self) -> str:
        """Où en est la mémoire de l'instance, TOUTES bases confondues."""
        with self.verrou:
            tables = decrites = 0
            for _b, _s, _t, table in self._tables():
                tables += 1
                decrites += bool(table.get("description"))
            explorees = sum(1 for b in self.d["bases"].values()
                            if b["releves"].get("tables"))
            return (f"{explorees} base(s) explorée(s) · {decrites}/{tables} "
                    f"table(s) décrite(s) · {len(self.d['liens'])} lien(s) "
                    f"dont {sum(1 for l in self.d['liens'] if l.get('inter_base'))}"
                    f" inter-base · {len(self.d['notes'])} note(s) · "
                    f"{len(self.d['recettes'])} recette(s)")

    def memoire(self, budget: int = 4000, directive: str = "",
                session: str = "", exhaustif: bool = False) -> str:
        """L'extrait de la mémoire donné à Copilot en tête de conversation :
        ce qui est su, ce qui a déjà été fait, et ce qui touche à la
        directive. Le détail se lit ensuite par « consulter »."""
        with self.verrou:
            inst = self.d["instance"]
            lignes = []
            if inst:
                lignes.append(f"Instance : {inst.get('serveur')} — SQL Server "
                              f"{inst.get('version')} ({inst.get('edition')})")
            perim = self.d["perimetre"]
            lignes.append(
                f"Bases que tu peux interroger dans cette session "
                f"({len(perim)}) : " + (", ".join(perim[:20]) or "(aucune)")
                + (f" … (+{len(perim) - 20}, voir catalogue/bases)"
                   if len(perim) > 20 else ""))
            explorees = {b: base for b, base in self.d["bases"].items()
                         if base["releves"]}
            if not explorees and not self.d["notes"] \
                    and not self.d["recettes"]:
                lignes.append("Mémoire : VIDE — rien n'a encore été relevé "
                              "sur cette instance. Tout ce que tu consigneras "
                              "servira aux sessions suivantes.")
                return "\n".join(lignes)
            lignes.append("Mémoire : " + self.ligne_memoire())
            if self.d["synthese"]:
                lignes.append("Vision d'ensemble : " + _bref(
                    self.d["synthese"], max(200, min(700, budget // 5))))
            if exhaustif:
                # EXPLORER, c'est aller vers ce qui manque : on le dit d'emblée,
                # là où la coupe de fin de message ne l'atteint pas.
                vues = [p for p in perim if (
                    self.d["bases"].get(_cle(self.d["bases"], p) or "")
                    or {}).get("releves", {}).get("tables")]
                vierges = [p for p in perim if p not in vues]
                if vierges:
                    if vues and len(vues) <= 10 and len(vierges) > 25:
                        lesquelles = ("toutes celles du périmètre sauf "
                                      + ", ".join(vues))
                    else:
                        lesquelles = (", ".join(vierges[:25])
                                      + (" …" if len(vierges) > 25 else ""))
                    lignes.append(f"Bases jamais relevées ({len(vierges)} "
                                  f"sur {len(perim)}) : {lesquelles}")

            def section(titre: str, contenu: list, part: float,
                        ou: str = "") -> None:
                """Un titre, et autant de lignes que SA part du budget en
                porte : une section bavarde n'évince pas les autres. Le
                plus utile vient d'abord — la fin, elle, peut être coupée."""
                if not contenu:
                    return
                plafond, pris, gardees = int(budget * part), len(titre), []
                for l in contenu:
                    if gardees and pris + len(l) + 3 > plafond:
                        break
                    gardees.append(l)
                    pris += len(l) + 3
                lignes.append(titre)
                lignes.extend("  " + l for l in gardees)
                if len(gardees) < len(contenu):
                    lignes.append(f"  … (+{len(contenu) - len(gardees)}"
                                  f"{', ' + ou if ou else ''})")

            if directive.strip():
                r = self.rappel(directive, 6)
                # Un de chaque genre à tour de rôle : six recettes ne doivent
                # pas cacher LA table dont parle la directive.
                genres = ("recettes", "notes", "tables")
                section("EN RAPPORT AVEC MA DIRECTIVE, la mémoire contient "
                        "déjà :",
                        [f"{genre[:-1]} : {r[genre][rang]}"
                         for rang in range(6) for genre in genres
                         if rang < len(r[genre])], 0.30)
            passees = self.sessions_passees(sauf=session)
            section(f"Sessions précédentes ({len(passees)}) :",
                    [f"• {p}" for p in passees], 0.15, "consulter sessions")
            section(f"Notes de fonctionnement ({len(self.d['notes'])}), les "
                    "plus récentes :", self.notes_de(), 0.20,
                    "consulter notes")
            section(f"Recettes ({len(self.d['recettes'])}) :",
                    self.recettes_de(), 0.15, "consulter recettes")
            bases = []
            for b, base in explorees.items():
                nt = sum(len(s["tables"]) for s in base["schemas"].values())
                nd = sum(1 for s in base["schemas"].values()
                         for t in s["tables"].values() if t.get("description"))
                bases.append(
                    f"• {b}"
                    + (f" — {_bref(base['description'], 110)}"
                       if base.get("description") else "")
                    + f" ; {nd}/{nt} tables décrites ; relevés : "
                    + ", ".join(sorted(base["releves"])))
            section(f"Bases déjà explorées ({len(explorees)}) :", bases, 0.20,
                    "consulter couverture")
            if self.d["domaines"]:
                lignes.append(_bref("Domaines : " + " ; ".join(
                    nom + (f" ({_bref(dom['description'], 70)})"
                           if dom.get("description") else "")
                    for nom, dom in self.d["domaines"].items()),
                    max(200, budget // 8)))
            inter = [l for l in self.d["liens"] if l.get("inter_base")]
            section(f"Liens inter-base connus ({len(inter)}) :",
                    [phrase_lien(l) for l in inter], 0.12, "consulter liens")
            if exhaustif:
                reste = self.tables_non_decrites()
                if reste:
                    lignes.append(f"Tables encore à décrire ({len(reste)}) : "
                                  + ", ".join(reste[:60])
                                  + (" …" if len(reste) > 60 else ""))
            pied = ("Le détail se lit par « consulter » : table, tables, "
                    "chercher, liens, notes, recettes, recette, sessions.")
            texte = "\n".join(lignes)
            reste_budget = budget - len(pied) - 2
            if len(texte) > reste_budget:
                texte = texte[:max(reste_budget, 200)] + "…"
            return texte + "\n" + pied

    # ------------------------------------------------------------------
    # Lire — couverture, recherches, état des lieux
    # ------------------------------------------------------------------
    def couverture(self) -> dict:
        with self.verrou:
            bases, tot = {}, {"tables": 0, "tables_decrites": 0,
                              "colonnes": 0, "colonnes_decrites": 0}
            perim = {p.lower() for p in self.d["perimetre"]}
            for b, base in self.d["bases"].items():
                if perim and b.lower() not in perim:
                    continue
                c = {"decrite": bool(base.get("description")),
                     "releves": sorted(base["releves"]), "tables": 0,
                     "tables_decrites": 0, "colonnes": 0,
                     "colonnes_decrites": 0}
                for schema in base["schemas"].values():
                    for table in schema["tables"].values():
                        c["tables"] += 1
                        c["tables_decrites"] += bool(table.get("description"))
                        for col in table["colonnes"].values():
                            c["colonnes"] += 1
                            c["colonnes_decrites"] += bool(
                                col.get("description"))
                bases[b] = c
                for k in tot:
                    tot[k] += c[k]
            par_type: dict = {}
            for l in self.d["liens"]:
                par_type[l["type"]] = par_type.get(l["type"], 0) + 1
            return {"bases": bases, **tot, "liens": len(self.d["liens"]),
                    "liens_par_type": par_type,
                    "liens_inter_base": sum(1 for l in self.d["liens"]
                                            if l.get("inter_base"))}

    def ligne_avancement(self) -> str:
        c = self.couverture()
        relevees = sum(1 for b in c["bases"].values() if "tables" in b["releves"])
        return (f"{relevees}/{len(c['bases'])} base(s) relevée(s) · "
                f"{c['tables_decrites']}/{c['tables']} table(s) décrite(s) · "
                f"{c['colonnes_decrites']}/{c['colonnes']} colonne(s) "
                f"décrite(s) · {c['liens']} lien(s) dont "
                f"{c['liens_inter_base']} inter-base")

    def tables_non_decrites(self, base: str = "") -> list[str]:
        with self.verrou:
            perim = {p.lower() for p in self.d["perimetre"]}
            return [qualifie(b, s, t) for b, s, t, table in self._tables()
                    if not table.get("description")
                    and (not perim or b.lower() in perim)
                    and (not base or b.lower() == base.lower())]

    def liens_de(self, base: str = "", table: str = "",
                 inter_base: bool = False) -> list[dict]:
        with self.verrou:
            out = []
            cible_t = [x.lower() for x in decouper(table)] if table else None
            for l in self.d["liens"]:
                if inter_base and not l.get("inter_base"):
                    continue
                bouts = (l["source"], l["cible"])
                if base and not any(str(e.get("base") or "").lower()
                                    == base.lower() for e in bouts):
                    continue
                if cible_t and not any(
                        [str(e.get(k) or "").lower()
                         for k in ("base", "schema", "objet")] == cible_t
                        for e in bouts):
                    continue
                out.append(l)
            return out

    def chercher(self, motif: str, limite: int = 400) -> list[str]:
        """Tables et colonnes dont le nom répond au motif, toutes bases."""
        rx = _motif_like(motif)
        out = []
        with self.verrou:
            for b, s, t, table in self._tables():
                if rx.search(t):
                    out.append(f"{qualifie(b, s, t)}  [{table.get('type')}]")
                for c, col in table["colonnes"].items():
                    if rx.search(c):
                        out.append(f"{qualifie(b, s, t, c)}  "
                                   f"{col.get('type', '')}")
                if len(out) >= limite:
                    break
        return out[:limite]

    def homonymes(self, inter_base: bool = True, limite: int = 150) -> list[str]:
        """Noms de colonnes partagés par plusieurs tables — les candidats
        naturels aux liens implicites, surtout ENTRE bases."""
        par_nom: dict = {}
        with self.verrou:
            for b, s, t, table in self._tables():
                for c in table["colonnes"]:
                    par_nom.setdefault(c.lower(), []).append((b, s, t, c))
        out = []
        for _nom, lieux in sorted(par_nom.items(),
                                  key=lambda kv: -len(kv[1])):
            bases = {l[0].lower() for l in lieux}
            if len(lieux) < 2 or (inter_base and len(bases) < 2):
                continue
            montre = ", ".join(qualifie(*l[:3]) for l in lieux[:8])
            plus = f" … (+{len(lieux) - 8})" if len(lieux) > 8 else ""
            out.append(f"{lieux[0][3]} ({len(lieux)} tables, "
                       f"{len(bases)} base(s)) : {montre}{plus}")
            if len(out) >= limite:
                break
        return out

    def fiche_table(self, nom: str) -> str:
        with self.verrou:
            b, s, t, _ = self.resoudre(nom)
            table = self.d["bases"][b]["schemas"][s]["tables"][t]
            lignes = [f"{qualifie(b, s, t)} [{table.get('type')}] · "
                      f"{table.get('lignes')} ligne(s)"]
            for k in ("description", "description_catalogue", "role",
                      "domaine"):
                if table.get(k):
                    lignes.append(f"  {k} : {table[k]}")
            if table.get("cle_primaire"):
                lignes.append("  PK : " + ", ".join(table["cle_primaire"]))
            for i in table.get("index") or ():
                if i["nature"] != "PK":
                    lignes.append(f"  {i['nature']} {i['nom']} "
                                  f"({', '.join(i['colonnes'])})")
            for c, col in sorted(table["colonnes"].items(),
                                 key=lambda kv: kv[1].get("position") or 0):
                d = col.get("description") or col.get("description_catalogue") \
                    or ""
                lignes.append(f"  - {c} {col.get('type', '')}"
                              f"{'' if col.get('nullable') else ' NOT NULL'}"
                              f"{' identité' if col.get('identite') else ''}"
                              f"{' — ' + d if d else ''}")
            for l in self.liens_de(table=qualifie(b, s, t)):
                lignes.append("  lien " + phrase_lien(l))
            ici = qualifie(b, s, t).lower()
            for n in self.d["notes"]:
                if any(o.lower() == ici or o.lower().startswith(ici + ".")
                       for o in n["objets"]):
                    lignes.append("  note " + phrase_note(n))
            return "\n".join(lignes)

    def etat_des_lieux(self, budget: int = 2500) -> str:
        """Ce que le descripteur sait déjà — de quoi REPRENDRE une analyse
        dans une conversation neuve sans rien redemander."""
        with self.verrou:
            c = self.couverture()
            inst = self.d["instance"]
            lignes = []
            if inst:
                lignes.append(f"Instance : {inst.get('serveur')} — SQL Server "
                              f"{inst.get('version')} ({inst.get('edition')})")
            lignes.append("Périmètre : " + (", ".join(self.d["perimetre"])
                                            or "(non défini)"))
            if not c["bases"] or not any(b["releves"]
                                         for b in c["bases"].values()):
                lignes.append("Descripteur : VIDE — rien n'a encore été relevé.")
                return "\n".join(lignes)
            lignes.append("Avancement : " + self.ligne_avancement())
            for b, cb in c["bases"].items():
                lignes.append(
                    f"  • {b} — relevés faits : "
                    f"{', '.join(cb['releves']) or 'aucun'} ; "
                    f"{cb['tables_decrites']}/{cb['tables']} tables décrites, "
                    f"{cb['colonnes_decrites']}/{cb['colonnes']} colonnes"
                    f"{'' if cb['decrite'] else ' ; base NON décrite'}")
            inter = [l for l in self.d["liens"] if l.get("inter_base")]
            if inter:
                lignes.append(f"Liens inter-base déjà connus ({len(inter)}) :")
                for l in inter[:25]:
                    lignes.append("  " + phrase_lien(l))
                if len(inter) > 25:
                    lignes.append(f"  … (+{len(inter) - 25}, voir "
                                  "consulter/liens)")
            reste = self.tables_non_decrites()
            if reste:
                lignes.append(f"Tables encore à décrire ({len(reste)}) : "
                              + ", ".join(reste[:60])
                              + (" …" if len(reste) > 60 else ""))
            texte = "\n".join(lignes)
            return texte if len(texte) <= budget else texte[:budget - 1] + "…"


# ----------------------------------------------------------------------
def _fq(bout: dict) -> tuple:
    return (bout.get("serveur") or "", bout.get("base") or "",
            bout.get("schema") or "", bout.get("objet") or "")


def phrase_lien(l: dict) -> str:
    """Un lien, en une ligne lisible par un humain comme par le modèle."""
    def bout(e):
        nom = qualifie(*_fq(e))
        cols = e.get("colonnes") or []
        return f"{nom}({', '.join(cols)})" if cols else nom
    extra = [l["type"]]
    if l.get("cardinalite"):
        extra.append(l["cardinalite"])
    if l.get("confiance") and l.get("origine") != "catalogue":
        extra.append(f"confiance {l['confiance']}")
    if l.get("inter_base"):
        extra.append("INTER-BASE")
    return f"{l.get('id', '')} {bout(l['source'])} → {bout(l['cible'])} " \
           f"[{' · '.join(extra)}]"


def _liste(v: Any) -> list[dict]:
    if isinstance(v, dict):
        return [v]
    return [e for e in (v or ()) if isinstance(e, dict)]


def _liste_noms(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [str(e) for e in (v or ()) if str(e).strip()]


def _poser(cible: dict, source: dict, champs: tuple) -> None:
    for k in champs:
        v = source.get(k)
        if v not in (None, ""):
            cible[k] = v.strip() if isinstance(v, str) else v


def _bref(texte: Any, limite: int) -> str:
    t = " ".join(str(texte or "").split())
    return t if len(t) <= limite else t[:limite - 1] + "…"


def norme_sql(sql: str) -> str:
    """Une requête réduite à ce qui la distingue : c'est par là qu'on sait si
    une recette est, à la lettre, une requête qui a déjà tourné."""
    return " ".join(str(sql or "").split()).rstrip(";").strip().lower()


def phrase_note(n: dict) -> str:
    objets = f" (objets : {', '.join(n['objets'][:4])})" if n.get("objets") \
        else ""
    return f"{n['id']} [{n['sujet']}] {_bref(n['texte'], 320)}{objets}"


def phrase_recette(r: dict) -> str:
    return (f"{r['id']} {r['titre']} [{r.get('base') or '?'}]"
            + (f" — {_bref(r['description'], 180)}" if r.get("description")
               else "")
            + ("" if r.get("eprouvee") else " (non exécutée telle quelle)"))


def _sans_accent(texte: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", (texte or "").lower())
                   if not unicodedata.combining(c))


# Les mots d'une directive qui ne désignent rien dans une base.
_VIDES = set("""
pour avec dans sans sous vers chez entre depuis pendant selon comme les des une
aux ces ses mes tes nos vos leur leurs que qui quoi dont cette est sont etre
avoir fait faire peut veux voudrais faut donne donner moi liste lister extraire
extraction extrais export exporter donnee donnees table tables base bases
colonne colonnes schema schemas instance session toutes tous tout toute chaque
quel quelle quels quelles plus moins tres afin ainsi alors aussi mais donc car
puis ensuite avant apres select from where the and par sur pas vous nous ils
elle elles ont ete son mon ton combien comment quand compte compter nombre
besoin cherche chercher trouve trouver savoir voir requete requetes sql
recette recettes note notes memoire""".split())


def _mots(texte: str) -> list[str]:
    """Les mots porteurs d'un texte, sans accent, le pluriel rabattu. Un sigle
    de deux lettres (UF, CR) compte s'il est écrit en capitales."""
    out: list[str] = []
    brut = "".join(c for c in unicodedata.normalize("NFKD", texte or "")
                   if not unicodedata.combining(c))
    for m in re.findall(r"[A-Za-z0-9_]+", brut):
        m = m.strip("_")
        if len(m) < 2 or (len(m) == 2 and not m.isupper()):
            continue
        m = m.lower()
        if m in _VIDES:
            continue
        if len(m) > 4 and m[-1] in "sx" and "_" not in m:
            m = m[:-1]
        if m not in out:
            out.append(m)
    return out[:25]


__all__ = ["Descripteur", "FORMAT", "decouper", "qualifie", "phrase_lien",
           "phrase_note", "phrase_recette", "norme_sql", "maintenant",
           "TYPES_LIEN_COPILOT", "CONFIANCES"]
