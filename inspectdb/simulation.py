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
"""Une instance et un Copilot FACTICES — pour éprouver la boucle sans rien.

    python -m inspectdb --simulation

Ni Edge, ni Microsoft 365, ni SQL Server : un faux Copilot déroule un scénario
d'analyse sur une fausse instance de deux bases reliées entre elles. Tout le
reste est VRAI — la boucle, les validations, le journal, le descripteur, la
reprise. C'est aussi ce que montent les tests.
"""

from __future__ import annotations

import json
import re
import threading
import time

from . import sqlserver
from .console import Echange

# ----------------------------------------------------------------------
# La fausse instance : AGENDA (rendez-vous) et REFERENTIEL (structures).
# AGENDA.agenda.RENDEZVOUS.uf_code désigne REFERENTIEL.dbo.UF.uf_code SANS
# contrainte : c'est le lien inter-base implicite que l'analyse doit trouver.
# ----------------------------------------------------------------------
_TABLES = {
    "AGENDA": [
        ("agenda", "AGENDA", "table", 420, "Agendas des praticiens", [
            ("ag_id", "int", 0, 1), ("ag_libelle", "nvarchar", 0, 0),
            ("site_code", "varchar", 0, 0)]),
        ("agenda", "RENDEZVOUS", "table", 1250000, None, [
            ("rv_id", "int", 0, 1), ("ag_id", "int", 0, 0),
            ("rvty_id", "int", 1, 0), ("uf_code", "varchar", 1, 0),
            ("rv_date", "datetime", 0, 0), ("rv_duree", "int", 0, 0)]),
        ("agenda", "RENDEZVOUS_TYPE", "table", 85, None, [
            ("rvty_id", "int", 0, 1), ("rvty_libelle", "nvarchar", 0, 0)]),
        ("agenda", "V_RDV_UF", "vue", None, None, [
            ("rv_id", "int", 0, 0), ("uf_libelle", "nvarchar", 1, 0)]),
    ],
    "REFERENTIEL": [
        ("dbo", "UF", "table", 310, "Unités fonctionnelles", [
            ("uf_code", "varchar", 0, 0), ("uf_libelle", "nvarchar", 0, 0),
            ("cr_code", "varchar", 1, 0)]),
        ("dbo", "CR", "table", 60, None, [
            ("cr_code", "varchar", 0, 0), ("cr_libelle", "nvarchar", 0, 0)]),
    ],
}
_PK = {("AGENDA", "AGENDA"): "ag_id", ("AGENDA", "RENDEZVOUS"): "rv_id",
       ("AGENDA", "RENDEZVOUS_TYPE"): "rvty_id",
       ("REFERENTIEL", "UF"): "uf_code", ("REFERENTIEL", "CR"): "cr_code"}
_FK = {
    "AGENDA": [("FK_RV_AGENDA", "agenda", "RENDEZVOUS", "ag_id",
                "agenda", "AGENDA", "ag_id"),
               ("FK_RV_TYPE", "agenda", "RENDEZVOUS", "rvty_id",
                "agenda", "RENDEZVOUS_TYPE", "rvty_id")],
    "REFERENTIEL": [("FK_UF_CR", "dbo", "UF", "cr_code",
                     "dbo", "CR", "cr_code")],
}


def _lignes(vue: str, base: str) -> tuple[list, list]:
    if vue == "bases":
        cols = ["base", "etat", "collation", "compatibilite", "creee_le",
                "lecture_seule", "accessible", "serveur", "version", "edition"]
        return cols, [[b, "ONLINE", "French_CI_AS", 150, "2019-03-01 00:00:00",
                       False, 1, "SIMU\\INST1", "15.0.4375.4",
                       "Standard Edition"]
                      for b in ("AGENDA", "REFERENTIEL", "master", "msdb")]
    if vue == "serveurs_lies":
        return ["serveur_lie", "produit", "fournisseur", "source",
                "catalogue"], []
    tables = _TABLES.get(base, [])
    if vue == "schemas":
        noms = sorted({t[0] for t in tables})
        return ["schema", "tables", "vues", "routines"], [
            [s, sum(1 for t in tables if t[0] == s and t[2] == "table"),
             sum(1 for t in tables if t[0] == s and t[2] == "vue"), 0]
            for s in noms]
    if vue == "tables":
        return (["schema", "table", "type", "lignes", "colonnes", "creee_le",
                 "modifiee_le", "description"],
                [[s, t, ty, n, len(c), "2019-03-01 00:00:00",
                  "2024-01-15 00:00:00", d] for s, t, ty, n, d, c in tables])
    if vue == "colonnes":
        out = []
        for s, t, _ty, _n, _d, cols in tables:
            for i, (c, ty, nul, ident) in enumerate(cols, 1):
                out.append([s, t, i, c, ty,
                            100 if "char" in ty else 4, 10, 0, bool(nul),
                            bool(ident), False, None, None])
        return (["schema", "table", "position", "colonne", "type", "longueur",
                 "precision", "echelle", "nullable", "identite", "calculee",
                 "defaut", "description"], out)
    if vue == "cles":
        return (["schema", "table", "index", "nature", "ordre", "colonne"],
                [[s, t, f"PK_{t}", "PK", 1, _PK[(base, t)]]
                 for s, t, *_ in tables if (base, t) in _PK])
    if vue == "fk":
        return (["contrainte", "schema_source", "table_source",
                 "colonne_source", "schema_cible", "table_cible",
                 "colonne_cible", "ordre", "sur_suppression", "desactivee",
                 "non_verifiee"],
                [[n, ss, ts, cs, sc, tc, cc, 1, "NO_ACTION", False, False]
                 for n, ss, ts, cs, sc, tc, cc in _FK.get(base, [])])
    if vue == "dependances":
        cols = ["schema_objet", "objet", "type_objet", "serveur_ref",
                "base_ref", "schema_ref", "entite_ref"]
        return cols, ([["agenda", "V_RDV_UF", "VIEW", None, "REFERENTIEL",
                        "dbo", "UF"]] if base == "AGENDA" else [])
    if vue == "synonymes":
        return ["schema", "synonyme", "cible"], (
            [["agenda", "SYN_UF", "[REFERENTIEL].[dbo].[UF]"]]
            if base == "AGENDA" else [])
    if vue == "routines":
        return (["schema", "objet", "type_objet", "modifiee_le", "taille_code",
                 "schema_parent", "table_parente"],
                [["agenda", "V_RDV_UF", "VIEW", "2024-01-15 00:00:00", 180,
                  None, None]] if base == "AGENDA" else [])
    return ["schema", "objet", "type_objet", "definition"], [[
        "agenda", "V_RDV_UF", "VIEW",
        "CREATE VIEW agenda.V_RDV_UF AS SELECT rv.rv_id, uf.uf_libelle "
        "FROM agenda.RENDEZVOUS rv LEFT JOIN REFERENTIEL.dbo.UF uf "
        "ON uf.uf_code = rv.uf_code"]]


# Ce qui, dans le texte d'une requête de catalogue, trahit sa vue.
_SIGNATURES = (("sys.databases", "bases"), ("sys.servers", "serveurs_lies"),
               ("sys.foreign_keys", "fk"),
               ("sys.sql_expression_dependencies", "dependances"),
               ("sys.synonyms", "synonymes"), ("sys.index_columns", "cles"),
               ("sys.default_constraints", "colonnes"),
               ("sys.partitions", "tables"), ("m.definition AS", "definition"),
               ("sys.sql_modules", "routines"), ("GROUP BY s.name", "schemas"))


class FauxExecuteur:
    """La même interface que `sqlserver.Executeur`, sans instance."""

    def __init__(self, *_a, **_k):
        self.connecte = False
        self.requetes: list = []

    def connecter(self):
        self.connecte = True
        return True, "connecté à l'instance factice"

    def fermer(self):
        self.connecte = False

    def executer(self, sql, base="", params=(), max_lignes=200):
        self.requetes.append((sql, base, list(params)))
        time.sleep(0.05)
        for marque, vue in _SIGNATURES:
            if marque in sql:
                cols, lignes = _lignes(vue, base)
                return sqlserver.Resultat(cols, lignes[:max_lignes],
                                          len(lignes) > max_lignes, 0.05)
        if "erreur" in sql.lower():
            return sqlserver.Resultat(erreur="Invalid object name 'erreur'. "
                                             "[42S02]", duree_s=0.01)
        return sqlserver.Resultat(["rendez_vous", "uf_distinctes",
                                   "uf_reconnues"], [[10000, 212, 209]],
                                  False, 0.12)

    def verser(self, sql, base, params, sur_lot, max_lignes=0, lot=2000,
               coupe=None):
        res = self.executer(sql, base, params, max_lignes or 10 ** 9)
        if res.erreur:
            return res
        sur_lot(res.colonnes, [])
        sur_lot(res.colonnes, res.lignes)
        return sqlserver.Resultat(res.colonnes, [], res.tronque, res.duree_s,
                                  "", len(res.lignes))

    def bases(self):
        cols, lignes = _lignes("bases", "")
        return sqlserver.Resultat(cols, lignes, False, 0.01)


# ----------------------------------------------------------------------
def _bloc(action: dict) -> str:
    return json.dumps(action, ensure_ascii=False)


SCENARIO = [
    ("Je commence par inventorier l'instance.", [
        {"action": "catalogue", "vue": "bases",
         "motif": "connaître les bases de l'instance et leur état"}]),
    ("Je relève les tables des deux bases du périmètre.", [
        {"action": "catalogue", "vue": "tables", "base": "AGENDA",
         "motif": "inventorier les tables d'AGENDA avant de les décrire"},
        {"action": "catalogue", "vue": "tables", "base": "REFERENTIEL",
         "motif": "inventorier les tables de REFERENTIEL"}]),
    ("Colonnes et clés, pour comprendre la structure.", [
        {"action": "catalogue", "vue": "colonnes", "base": "AGENDA",
         "motif": "lire les colonnes pour en déduire le sens des tables"},
        {"action": "catalogue", "vue": "colonnes", "base": "REFERENTIEL",
         "motif": "lire les colonnes du référentiel"},
        {"action": "catalogue", "vue": "fk", "base": "AGENDA",
         "motif": "relever les liens déclarés entre les tables d'AGENDA"}]),
    ("Je cherche maintenant ce qui relie les deux bases.", [
        {"action": "catalogue", "vue": "dependances", "base": "AGENDA",
         "motif": "voir quels objets d'AGENDA lisent une autre base"},
        {"action": "catalogue", "vue": "cles", "base": "REFERENTIEL",
         "motif": "connaître les clés primaires visées par les liens"},
        {"action": "catalogue", "vue": "fk", "base": "REFERENTIEL",
         "motif": "relever les liens déclarés du référentiel"}]),
    ("uf_code existe des deux côtés : je mesure la correspondance.", [
        {"action": "consulter", "quoi": "homonymes"},
        {"action": "sql", "base": "AGENDA",
         "motif": "prouver le lien implicite RENDEZVOUS.uf_code → UF.uf_code "
                  "par un taux de correspondance, sans lire de ligne",
         "requete": "SELECT COUNT(*) AS rendez_vous, "
                    "COUNT(DISTINCT rv.uf_code) AS uf_distinctes, "
                    "COUNT(DISTINCT uf.uf_code) AS uf_reconnues "
                    "FROM (SELECT TOP 10000 uf_code FROM agenda.RENDEZVOUS) rv "
                    "LEFT JOIN REFERENTIEL.dbo.UF uf "
                    "ON uf.uf_code = rv.uf_code"}]),
    ("Je consigne ce qui est établi.", [
        {"action": "consigner",
         "bases": [
             {"base": "AGENDA", "description": "Prise de rendez-vous : "
              "agendas des praticiens et rendez-vous posés.",
              "domaine": "Rendez-vous"},
             {"base": "REFERENTIEL", "description": "Référentiel de "
              "structure de l'établissement (UF, centres de "
              "responsabilité).", "domaine": "Structure"}],
         "tables": [
             {"table": "AGENDA.agenda.AGENDA", "role": "référentiel",
              "domaine": "Rendez-vous",
              "description": "Un agenda par praticien et par site.",
              "colonnes": {"ag_id": "identifiant de l'agenda",
                           "ag_libelle": "libellé SITE_SERVICE_TITRE NOM",
                           "site_code": "site de rattachement"}},
             {"table": "AGENDA.agenda.RENDEZVOUS", "role": "transaction",
              "domaine": "Rendez-vous",
              "description": "Un rendez-vous posé dans un agenda.",
              "colonnes": {"rv_id": "identifiant du rendez-vous",
                           "ag_id": "agenda porteur",
                           "uf_code": "unité fonctionnelle (REFERENTIEL)",
                           "rv_date": "début", "rv_duree": "durée en minutes",
                           "rvty_id": "type de rendez-vous"}},
             {"table": "AGENDA.agenda.RENDEZVOUS_TYPE", "role": "référentiel",
              "domaine": "Rendez-vous",
              "description": "Nomenclature des types de rendez-vous."},
             {"table": "AGENDA.agenda.V_RDV_UF", "role": "technique",
              "domaine": "Rendez-vous",
              "description": "Vue : rendez-vous enrichis du libellé d'UF."},
             {"table": "REFERENTIEL.dbo.UF", "role": "référentiel",
              "domaine": "Structure",
              "description": "Unités fonctionnelles de l'établissement."},
             {"table": "REFERENTIEL.dbo.CR", "role": "référentiel",
              "domaine": "Structure",
              "description": "Centres de responsabilité."},
             {"table": "AGENDA.agenda.INEXISTANTE",
              "description": "(table inventée — doit être rejetée)"}],
         "liens": [
             {"source": "AGENDA.agenda.RENDEZVOUS.uf_code",
              "cible": "REFERENTIEL.dbo.UF.uf_code", "type": "fk_implicite",
              "cardinalite": "N:1", "confiance": "forte",
              "justification": "même nom, même type ; 209 des 212 codes "
                               "distincts d'un échantillon de 10 000 "
                               "rendez-vous existent dans UF ; la vue "
                               "V_RDV_UF fait cette jointure.",
              "preuves": ["E0009", "E0013"]}],
         "carnet": "Tout le périmètre est relevé et décrit. Lien inter-base "
                   "AGENDA→REFERENTIEL prouvé. Reste : clore."}]),
    ("Le périmètre est couvert.", [
        {"action": "terminer",
         "synthese": "Deux bases : AGENDA porte les rendez-vous, REFERENTIEL "
                     "la structure. Elles se rejoignent par uf_code, sans "
                     "contrainte déclarée."}]),
]


# Ce que déroule le faux Copilot quand la mémoire de l'instance n'est PLUS
# vide : une session à directive, qui relit la mémoire, met une requête au
# point sans faire défiler de lignes, consigne une note et une recette, et
# rend compte.
SCENARIO_SUITE = [
    ("La mémoire connaît déjà ces bases : je la relis avant d'interroger "
     "l'instance.", [
         {"action": "consulter", "quoi": "table",
          "nom": "REFERENTIEL.dbo.UF"},
         {"action": "consulter", "quoi": "recettes"}]),
    ("Je mets la requête au point, sans faire défiler les lignes.", [
        {"action": "sql", "base": "REFERENTIEL",
         "motif": "connaître le volume à extraire avant de proposer la "
                  "requête",
         "requete": "SELECT COUNT(*) AS unites FROM dbo.UF"}]),
    ("Je consigne ce qui resservira.", [
        {"action": "consigner",
         "notes": [{
             "sujet": "Rattachement des UF",
             "texte": "Une UF porte dans cr_code le code de son centre de "
                      "responsabilité ; le libellé du CR se lit dans "
                      "REFERENTIEL.dbo.CR.",
             "objets": ["REFERENTIEL.dbo.UF", "REFERENTIEL.dbo.CR"]}],
         "recettes": [{
             "titre": "Liste des UF avec leur centre de responsabilité",
             "base": "REFERENTIEL",
             "requete": "SELECT uf.uf_code, uf.uf_libelle, cr.cr_code, "
                        "cr.cr_libelle FROM dbo.UF uf LEFT JOIN dbo.CR cr "
                        "ON cr.cr_code = uf.cr_code ORDER BY uf.uf_code",
             "description": "Une ligne par unité fonctionnelle, avec le "
                            "code et le libellé de son CR."}],
         "carnet": "Requête d'extraction au point, consignée en recette."}]),
    ("La directive est remplie.", [
        {"action": "terminer",
         "compte_rendu": "La liste se tire de la recette R0001 (« Liste des "
                         "UF avec leur centre de responsabilité ») : "
                         "« Extraire en CSV » l'exécute en entier vers un "
                         "fichier. J'ai noté dans la mémoire comment une UF "
                         "se rattache à son CR."}]),
]

# Ce que le vrai Copilot a pour consigne de faire devant une directive HORS
# CADRE (évaluer la qualité des données) : refuser, sans une seule requête.
SCENARIO_REFUS = [
    ("Cette demande sort du cadre de l'outil : je ne l'exécute pas.", [
        {"action": "terminer",
         "compte_rendu": "REFUS : hors cadre. Évaluer la qualité des données "
                         "n'est pas la finalité de cet outil, qui sert à "
                         "comprendre l'instance pour déboguer la production. "
                         "Aucune requête n'a été émise."}]),
]


class FauxCopilot:
    """La même interface que `console.Console`, déroulant un scénario.

    Sans scénario donné, il choisit à son premier message : l'exploration
    (`SCENARIO`) devant une mémoire vide, une session à directive
    (`SCENARIO_SUITE`) devant une mémoire déjà remplie.

    `pannes` : rangs (à partir de 0) des envois auxquels il ne répond PAS —
    un quota atteint, vu de l'outil.
    """

    def __init__(self, scenario=None, pannes=(), delai: float = 0.4):
        self.scenario = list(SCENARIO if scenario is None else scenario)
        self._au_choix = scenario is None
        self.pannes = set(pannes)
        self.delai = delai
        self.visible = True
        self.recus: list[str] = []
        self.discussions = 0
        self._rang = 0          # prochaine réplique du scénario
        self._envois = 0
        self._derniere = Echange()

    def ouvrir(self, delai=0):
        return True, "console factice"

    def fermer(self):
        pass

    def etat(self):
        return "pret", "simulation"

    def attendre_pret(self, delai, coupe, dire=lambda m: None):
        return True

    def nouvelle_discussion(self):
        self.discussions += 1
        return True, "discussion neuve"

    def conversation_temporaire(self, actif=True):
        return True, "temporaire"

    def echanger(self, texte, delai=240.0, coupe=None):
        coupe = coupe or threading.Event()
        self.recus.append(texte)
        rang_envoi, self._envois = self._envois, self._envois + 1
        if self._au_choix and rang_envoi == 0 and self._rang == 0:
            directive = texte.rsplit("MA DIRECTIVE POUR CETTE SESSION", 1)[-1]
            if re.search(r"qualit[ée] d\w* donn[ée]es", directive, re.I):
                # Hors cadre : le vrai Copilot a pour consigne de refuser.
                self.scenario = list(SCENARIO_REFUS)
            elif "Mémoire : VIDE" not in texte:
                self.scenario = list(SCENARIO_SUITE)
        if coupe.wait(self.delai):
            return Echange(parti=True, motif="interrompu")
        if rang_envoi in self.pannes:
            return Echange(parti=True, motif="aucune réponse en 240 s — quota "
                                             "Copilot atteint, ou "
                                             "conversation cassée")
        if "Réponds seulement « prêt »" in texte:
            self._derniere = Echange(ok=True, parti=True, texte="prêt")
            return self._derniere
        if self._rang >= len(self.scenario):
            phrase, actions = "Rien à ajouter.", [{
                "action": "terminer", "confirme": True,
                "compte_rendu": "Rien à ajouter à ce qui est consigné."}]
        else:
            phrase, actions = self.scenario[self._rang]
            self._rang += 1
        codes = [_bloc(a) for a in actions]
        self._derniere = Echange(
            ok=True, parti=True, duree_s=self.delai,
            texte=phrase + "\n\n" + "\n\n".join(codes), codes=codes)
        return self._derniere

    def relire(self):
        return self._derniere


__all__ = ["FauxCopilot", "FauxExecuteur", "SCENARIO", "SCENARIO_SUITE",
           "SCENARIO_REFUS"]
