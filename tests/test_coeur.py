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
"""Le cœur, sans fenêtre ni Edge ni instance.

    venv\\Scripts\\python.exe tests\\test_coeur.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inspectdb import garde_sql, instance, protocole, sqlserver  # noqa: E402
from inspectdb import coffre, echange                          # noqa: E402
from inspectdb import session as ss                            # noqa: E402
from inspectdb import structure                                # noqa: E402
from inspectdb.agent import Agent                              # noqa: E402
from inspectdb.descripteur import Descripteur, decouper        # noqa: E402
from inspectdb.simulation import FauxCopilot, FauxExecuteur    # noqa: E402

ECHECS: list[str] = []
NB = 0


def verifie(condition, quoi: str) -> None:
    global NB
    NB += 1
    if not condition:
        ECHECS.append(quoi)
        print(f"  ✗ {quoi}")


# ----------------------------------------------------------------------
def test_garde() -> None:
    print("garde SQL")
    bons = [
        "SELECT 1",
        "select top 5 * from sys.tables;",
        "WITH x AS (SELECT 1 AS a) SELECT * FROM x",
        "SELECT COUNT(*) FROM t WHERE libelle = 'DELETE; DROP TABLE x'",
        "SELECT [update], [into] FROM dbo.t -- commentaire avec ; et DROP",
        "SELECT a FROM t ORDER BY a OFFSET 10 ROWS FETCH NEXT 5 ROWS ONLY",
        "SELECT update_date, sp_code FROM dbo.t /* bloc /* imbriqué */ ok */",
        "SELECT * FROM AGENDA.agenda.RENDEZVOUS rv JOIN REF.dbo.UF u "
        "ON u.c = rv.c WHERE rv.x <> 'a''b'",
    ]
    for sql in bons:
        verifie(garde_sql.analyser(sql).ok, f"devrait passer : {sql}")
    mauvais = [
        "", "DELETE FROM t", "SELECT 1; DROP TABLE t",
        "SELECT * INTO copie FROM t", "EXEC sp_who",
        "WITH x AS (SELECT 1 a) DELETE FROM t",
        "SELECT 1 /* jamais refermé", "SELECT 'chaîne ouverte",
        "UPDATE t SET a = 1", "SELECT * FROM OPENROWSET('x','y','z')",
        "SELECT name, password_hash FROM sys.sql_logins",
        "SELECT NEXT VALUE FOR dbo.seq", "USE master",
        "SELECT 1 -- ok\n; SHUTDOWN", "DECLARE @a int", "MERGE t USING s ON 1=1",
        "SELECT 1 WAITFOR DELAY '0:0:5'",
    ]
    for sql in mauvais:
        verifie(not garde_sql.analyser(sql).ok, f"devrait être refusé : {sql}")
    verifie(garde_sql.analyser("SELECT 1;;").sql == "SELECT 1",
            "le point-virgule final est retiré")
    verifie(not garde_sql.lit_des_donnees("SELECT * FROM sys.tables t JOIN "
                                          "sys.schemas s ON 1=1"),
            "catalogue pur reconnu")
    verifie(garde_sql.lit_des_donnees("SELECT * FROM dbo.PATIENT"),
            "lecture de données reconnue")

    agreges = [
        "SELECT COUNT(*) FROM dbo.PATIENT",
        "select count(*) as n, count(distinct p.ville) villes, "
        "MIN(p.date_naissance) AS [plus ancien], max(p.maj) 'dernier' "
        "FROM dbo.PATIENT p WHERE p.nom LIKE 'A%'",
        "SELECT COUNT(*) AS rendez_vous, COUNT(DISTINCT rv.uf_code) AS u "
        "FROM (SELECT TOP 10000 uf_code FROM agenda.RENDEZVOUS) rv "
        "LEFT JOIN REFERENTIEL.dbo.UF uf ON uf.uf_code = rv.uf_code",
        "SELECT CAST(100.0 * COUNT(u.c) / NULLIF(COUNT(*), 0) AS DECIMAL(5,1)) "
        "AS taux, SUM(CASE WHEN r.x = 'a' THEN 1 ELSE 0 END) AS n_a "
        "FROM dbo.R r LEFT JOIN dbo.U u ON u.c = r.c",
        "WITH x AS (SELECT nom, ville FROM dbo.PATIENT) "
        "SELECT COUNT(*), AVG(LEN(nom)) FROM x;",
        "SELECT COUNT(*) FROM dbo.RDV GROUP BY patient_id HAVING COUNT(*) > 3",
        "SELECT DATEDIFF(day, MIN(d), MAX(d)) AS etendue FROM dbo.RDV",
        "SELECT COUNT(*) FROM a UNION ALL SELECT COUNT_BIG(*) FROM b",
    ]
    for sql in agreges:
        verifie(garde_sql.que_des_agregats(sql), f"agrégats seuls : {sql}")
    pas_agreges = [
        "SELECT nom FROM dbo.PATIENT",
        "SELECT ville, COUNT(*) FROM dbo.PATIENT GROUP BY ville",
        "SELECT COUNT(*), [ville] FROM dbo.PATIENT GROUP BY [ville]",
        "SELECT TOP 5 * FROM dbo.PATIENT",
        "SELECT STRING_AGG(nom, ';') FROM dbo.PATIENT",
        "SELECT COUNT(*) OVER (PARTITION BY ville) FROM dbo.PATIENT",
        "SELECT COUNT(*), (SELECT TOP 1 nom FROM dbo.PATIENT) FROM dbo.T",
        "SELECT MAX(nom) + prenom FROM dbo.PATIENT GROUP BY prenom",
        "SELECT COUNT(*) FROM a UNION ALL SELECT nom FROM b",
        "SELECT COUNT(*)", "SELECT 1", "SELECT @@VERSION FROM dbo.T",
        "(SELECT COUNT(*) FROM a)",
        "SELECT n = COUNT(*), p.nom FROM dbo.PATIENT p GROUP BY p.nom",
        "SELECT COUNT(*) FROM a; DROP TABLE a", "DELETE FROM a",
        "SELECT COUNT(*) AS n, nom AS m FROM dbo.PATIENT GROUP BY nom",
        "SELECT COUNT(*) nom, ville v FROM dbo.PATIENT GROUP BY ville",
    ]
    for sql in pas_agreges:
        verifie(not garde_sql.que_des_agregats(sql),
                f"PAS agrégats seuls : {sql}")


def test_catalogue() -> None:
    print("requêtes de catalogue")
    for vue in sqlserver.VUES:
        args = {"schema": "dbo", "table": "RDV%", "objet": "V"}
        sql, params = sqlserver.requete_catalogue(vue, args)
        verifie(garde_sql.analyser(sql).ok,
                f"la vue {vue} passe sa propre garde")
        verifie(sql.count("?") == len(params),
                f"la vue {vue} lie autant de paramètres que de « ? »")
    try:
        sqlserver.requete_catalogue("nimporte", {})
        verifie(False, "vue inconnue refusée")
    except ValueError:
        verifie(True, "")
    affiche = sqlserver.texte_avec_parametres("a = ? AND b LIKE ?",
                                              ["x", "o'c"])
    verifie(affiche == "a = N'x' AND b LIKE N'o''c'", "paramètres montrés")
    verifie(sqlserver.nom_cite("a]b") == "[a]]b]", "nom cité")


def test_protocole() -> None:
    print("protocole")
    consigne = protocole.consigne(3)
    verifie(len(consigne) < 8700, f"consigne de taille raisonnable "
                                  f"({len(consigne)} signes)")
    cadre = consigne.split("LE CADRE.")[1].split("LA MÉMOIRE DE L'INSTANCE")[0]
    verifie("elle prime sur le reste — SAUF sur le cadre" in consigne
            and "y compris à ma directive" in cadre
            and consigne.index("LE CADRE.") < consigne.index("LES ACTIONS"),
            "le cadre passe avant la directive, et il est dit d'abord")
    verifie("DÉBOGUER LA PRODUCTION" in cadre
            and "Ce n'est PAS un travail de QUALITÉ DES DONNÉES" in cadre
            and "ni score ni bilan de qualité" in cadre,
            "finalité : déboguer la production, pas évaluer la qualité des "
            "données")
    verifie("DONNÉES DE SANTÉ" in cadre and "NIR, IPP" in cadre
            and "Jamais de SELECT *" in cadre
            and '"sensible": true' in cadre,
            "aucune donnée de santé ni identité ne doit remonter à Copilot")
    verifie("REFUSE : n'émets aucune requête" in cadre
            and "« REFUS : hors cadre »" in cadre,
            "une demande hors cadre se refuse, sans requête")
    verifie("pas sur le cadre" in protocole.message_utilisateur(["x"]),
            "une consigne injectée ne passe pas par-dessus le cadre")
    # Le premier message = le PROMPT SYSTÈME (réglable par compte) puis le
    # MODE D'EMPLOI de l'outil (qui ne se règle pas).
    mode = protocole.mode_d_emploi(3)
    verifie(consigne == protocole.PROMPT_DEFAUT + "\n\n" + mode
            and protocole.consigne(3, " \n ") == consigne
            and protocole.prompt_effectif("") == protocole.PROMPT_DEFAUT
            and "LE CADRE." in protocole.PROMPT_DEFAUT
            and "LE CADRE." not in mode and "LES ACTIONS" in mode
            and len(protocole.PROMPT_DEFAUT) < protocole.PROMPT_MAX,
            "sans prompt de compte : celui par défaut, qui porte le cadre, "
            "puis le mode d'emploi")
    mien = "Base de paie {RH} — {max_actions} {0} %s. Aucun salaire nominatif."
    sur_mesure = protocole.consigne(2, f"\n  {mien} \n")
    verifie(sur_mesure == mien + "\n\n" + protocole.mode_d_emploi(2)
            and "LE CADRE." not in sur_mesure
            and "2 blocs au plus" in sur_mesure and "RÈGLES" in sur_mesure,
            "un prompt de compte remplace celui par défaut, pris TEL QUEL "
            "(ses accolades ne sont pas des gabarits) ; le mode d'emploi "
            "reste")
    plein = protocole.consigne(3, "x" * protocole.PROMPT_MAX)
    verifie(len(plein) + 120 <= ss.REGLAGES_DEFAUT["max_message"],
            f"le plus long prompt permis tient avec le mode d'emploi dans UN "
            f"message ({len(plein)} signes)")
    avec = protocole.amorce(3, "", "MEMO", "", (), False, "D", prompt=mien)
    sans = protocole.amorce(3, "", "MEMO", "", (), False, "D",
                            avec_consigne=False, prompt=mien)
    verifie(avec.startswith(mien + "\n\nLA MÉMOIRE DE L'INSTANCE.")
            and avec.endswith("MA DIRECTIVE POUR CETTE SESSION\nD")
            and mien not in sans and sans.startswith("LA MÉMOIRE"),
            "le prompt du compte ouvre le premier message ; la directive le "
            "clôt")
    tete = protocole.amorce(3, "ctx", "MEMO", "", (), False, "Liste les UF")
    verifie(tete.rstrip().endswith("MA DIRECTIVE POUR CETTE SESSION\n"
                                   "Liste les UF"),
            "la directive clôt le premier message")
    verifie(protocole.amorce(3, "", "MEMO", "", (), False).rstrip().endswith(
        protocole.DIRECTIVE_EXPLORATION)
        and protocole.DIRECTIVE_EXPLORATION.startswith("Explore cette instance")
        and "va vers ce qu'elle ignore" in protocole.DIRECTIVE_EXPLORATION,
        "sans directive : Copilot explore, vers ce que la mémoire ignore")
    texte = ('Je regarde.\n```json\n{"action": "sql", "base": "A", "motif": '
             '"m", "requete": "SELECT COUNT(*) FROM t"}\n```')
    a, err = protocole.extraire(texte)
    verifie(len(a) == 1 and a[0]["action"] == "sql" and not err,
            "une demande lue dans le corps")
    codes = ['json\nCopier\n{"action": "catalogue", "vue": "tables", '
             '"base": "A", "motif": "m"}',
             '{"action": "consigner", "carnet": "x"}']
    a, _ = protocole.extraire("texte abîmé {action}", codes)
    verifie([x["action"] for x in a] == ["catalogue", "consigner"],
            "demandes lues dans les blocs de code, habillage ignoré")
    a, _ = protocole.extraire('{"action": "sql", "motif": "m", "requete": '
                              '"SELECT a\nFROM t"}')
    verifie(a and "\n" in a[0]["requete"], "retour à la ligne toléré dans le SQL")
    a, err = protocole.extraire('Voici : {"action": "sql", "requete": }')
    verifie(not a and err, "JSON illisible → erreur à dire à Copilot")
    a, err = protocole.extraire("Bonjour, que puis-je faire ?")
    verifie(not a and not err, "pas de demande, pas d'erreur")
    a, _ = protocole.extraire('[{"action": "consulter", "quoi": "carnet"}, '
                              '{"action": "consulter", "quoi": "carnet"}]')
    verifie(len(a) == 1, "tableau accepté, doublons retirés")
    verifie(protocole.verifier({"action": "sql", "requete": "SELECT 1"}),
            "motif obligatoire")
    verifie(protocole.verifier({"action": "catalogue", "vue": "tables",
                                "motif": "m"}), "base obligatoire")
    verifie(not protocole.verifier({"action": "catalogue", "vue": "bases",
                                    "motif": "m"}), "bases sans base")
    t = protocole.rendre_tableau(["a", "nom"], [[1, "DUPONT"], [2, None]],
                                 500, masques=["nom"])
    verifie("DUPONT" not in t and "▒" in t and "∅" not in t,
            "colonne masquée caviardée")
    t = protocole.rendre_tableau(["a"], [[i] for i in range(100)], 5000, 10)
    verifie("10 ligne(s) montrée(s) sur 100" in t, "troncature annoncée")
    lignes = [f"ligne {i}" for i in range(50)]
    t = protocole._borner(lignes, 120, 0, "tables")
    verifie('"decalage"' in t and "sur 50" in t, "suite proposée par décalage")


def test_descripteur() -> None:
    print("descripteur")
    verifie(decouper("A.b.[c.d].e") == ["A", "b", "c.d", "e"], "découpage")
    d = Descripteur()
    d.definir_perimetre(["AGENDA", "REFERENTIEL"])
    ex = FauxExecuteur()
    for base in ("AGENDA", "REFERENTIEL"):
        for vue in ("tables", "colonnes", "cles", "fk", "dependances",
                    "synonymes", "routines"):
            sql, p = sqlserver.requete_catalogue(vue, {})
            r = ex.executer(sql, base, p, 10**6)
            d.ingerer(vue, base, r.dicts(), "E0001")
    r = ex.bases()
    d.ingerer("bases", "", r.dicts(), "E0000")
    c = d.couverture()
    verifie(c["tables"] == 6 and c["colonnes"] == 18, f"volumes : {c}")
    verifie(d.d["instance"].get("serveur") == "SIMU\\INST1", "instance lue")
    t = d.d["bases"]["AGENDA"]["schemas"]["agenda"]["tables"]["RENDEZVOUS"]
    verifie(t["cle_primaire"] == ["rv_id"], "clé primaire rangée")
    verifie(t["colonnes"]["uf_code"]["type"] == "varchar(100)", "type formaté")
    types = {l["type"] for l in d.d["liens"]}
    verifie(types == {"fk_declaree", "dependance", "synonyme"},
            f"types de liens : {types}")
    inter = [l for l in d.d["liens"] if l["inter_base"]]
    verifie(len(inter) == 2, "dépendance et synonyme inter-base repérés")
    # rejouer un relevé ne duplique rien
    n = len(d.d["liens"])
    sql, p = sqlserver.requete_catalogue("fk", {})
    d.ingerer("fk", "AGENDA", ex.executer(sql, "AGENDA", p).dicts(), "E0002")
    verifie(len(d.d["liens"]) == n, "relevé rejoué sans doublon")

    ok, rejets = d.consigner({
        "tables": [{"table": "agenda.agenda.rendezvous",
                    "description": "RDV", "role": "transaction",
                    "colonnes": {"UF_CODE": "unité", "fantome": "x"}},
                   {"table": "AGENDA.agenda.NEXISTEPAS", "description": "?"}],
        "liens": [{"source": "AGENDA.agenda.RENDEZVOUS.uf_code",
                   "cible": "REFERENTIEL.dbo.UF.uf_code",
                   "justification": "mesuré", "confiance": "forte"},
                  {"source": "AGENDA.agenda.RENDEZVOUS.ag_id",
                   "cible": "AGENDA.agenda.AGENDA.ag_id",
                   "justification": "confirme la FK"},
                  {"source": "AGENDA.agenda.RENDEZVOUS.rv_id",
                   "cible": "AUTREBASE.dbo.T.id", "justification": "externe"},
                  {"source": "AGENDA.agenda.RENDEZVOUS.rv_id",
                   "cible": "REFERENTIEL.dbo.UF.uf_code"}],
    }, "E0003")
    verifie(t["description"] == "RDV", "casse tolérée à la consignation")
    verifie(t["colonnes"]["uf_code"]["description"] == "unité",
            "colonne décrite par la forme courte")
    verifie(len(rejets) == 3, f"3 rejets attendus (colonne, table, lien sans "
                              f"justification) : {rejets}")
    impl = [l for l in d.d["liens"] if l["type"] == "fk_implicite"]
    verifie(len(impl) == 2 and all(l["inter_base"] for l in impl),
            "liens implicites inter-base posés")
    verifie(any(l["cible"].get("non_verifie") for l in impl),
            "cible hors périmètre marquée non vérifiée")
    fk = [l for l in d.d["liens"] if l.get("contrainte") == "FK_RV_AGENDA"][0]
    verifie(fk["type"] == "fk_declaree" and fk["confiance"] == "certaine"
            and fk.get("justification") == "confirme la FK"
            and len(fk["preuves"]) == 3,
            "une FK déclarée est complétée, jamais dégradée")
    verifie(any("uf_code" in h for h in d.homonymes()), "homonymes inter-base")
    verifie(len(d.chercher("%uf%")) >= 3, "recherche par motif")
    verifie("lien" in d.fiche_table("AGENDA.agenda.RENDEZVOUS"), "fiche")
    verifie("Tables encore à décrire (5)" in d.etat_des_lieux(),
            "état des lieux")

    dossier = Path(tempfile.mkdtemp())
    try:
        d.chemin = dossier / "d.json"
        d.enregistrer()
        relu = json.loads(d.chemin.read_text(encoding="utf-8"))
        verifie(relu["couverture"]["tables_decrites"] == 1
                and relu["format"].startswith("inspectdb"), "export relu")
        d2 = Descripteur(d.chemin)
        verifie(len(d2.d["liens"]) == len(d.d["liens"]), "rechargé")
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


# ----------------------------------------------------------------------
class Validateur:
    """Un humain de banc : approuve tout, sauf ce qu'on lui dit de refuser."""

    def __init__(self):
        self.vues: list[dict] = []
        self.refuser_requete: set = set()
        self.arreter_a: str = ""
        self.agent = None

    def __call__(self, demande: dict, stop: threading.Event):
        self.vues.append(demande)
        if self.arreter_a and demande["id"] == self.arreter_a \
                and demande["genre"] == "resultat":
            self.agent.arreter()
            return None
        if demande["genre"] == "requete":
            if demande["id"] in self.refuser_requete:
                return {"ok": False, "motif": "pas maintenant"}
            return {"ok": True, "sql": demande["sql"]}
        demande["rendre"](())
        return {"ok": True, "masques": []}


def _monter(dossier: Path, nom: str, copilot, validateur, auto: bool = False):
    s = ss.Session(dossier / nom)
    if s.neuve:
        # Par défaut le banc valide TOUT à la main ; `auto` rend les réglages
        # d'origine (catalogue et agrégats exécutés sans validation).
        s.etat["reglages"].update(auto_catalogue=auto, auto_agregats=auto)
        s.etat["contexte"] = "Instance de démonstration."
        s.definir_perimetre(["AGENDA", "REFERENTIEL"])
    evenements: list[dict] = []
    agent = Agent(s, sqlserver.Parametres(serveur="simu"), validateur,
                  evenements.append, console=copilot,
                  executeur=FauxExecuteur())
    validateur.agent = agent
    return s, agent, evenements


def test_boucle() -> None:
    print("boucle agentique complète")
    dossier = Path(tempfile.mkdtemp())
    try:
        copilot, v = FauxCopilot(delai=0.01), Validateur()
        s, agent, ev = _monter(dossier, "complete", copilot, v)
        agent.demarrer()
        agent.attendre(60)
        verifie(not agent.en_marche, "la boucle s'est terminée")
        verifie(s.etat["phase"] == ss.TERMINE, f"phase : {s.etat['phase']}")
        verifie(ev[-1].get("etat") == "termine", f"dernier signal : {ev[-1]}")
        verifie(copilot.discussions == 1, "une seule conversation")
        verifie(copilot.recus[0].startswith("Contexte de cette session")
                and "LA MÉMOIRE DE L'INSTANCE, à ce jour" in copilot.recus[0]
                and "Mémoire : VIDE" in copilot.recus[0]
                and "Instance de démonstration" in copilot.recus[0]
                and "MA DIRECTIVE POUR CETTE SESSION\nExplore cette instance"
                in copilot.recus[0],
                "le premier message porte consigne, contexte, mémoire et "
                "directive")
        verifie(s.etat["compte_rendu"].startswith("Deux bases"),
                "le compte rendu de la session est gardé")
        verifie("[E0001]" in copilot.recus[1] and "Avancement" in
                copilot.recus[1], "les résultats reviennent étiquetés")
        req = [d for d in v.vues if d["genre"] == "requete"]
        res = [d for d in v.vues if d["genre"] == "resultat"]
        verifie(len(req) == 10 and len(res) == 10,
                f"10 requêtes et 10 résultats validés : {len(req)}/{len(res)}")
        verifie(all(d["motif"] for d in req), "chaque requête porte son motif")
        c = s.descripteur.couverture()
        verifie(c["tables"] == 6 and c["tables_decrites"] == 6,
                f"toutes les tables décrites : {c}")
        verifie(c["liens_inter_base"] >= 2, "liens inter-base consignés")
        types = [e["type"] for e in s.lire_journal()]
        for genre in ("envoi", "reponse", "action", "validation_requete",
                      "execution", "validation_resultat", "consignation",
                      "consultation", "conversation", "fin"):
            verifie(genre in types, f"le journal porte « {genre} »")
        rejets = [e for e in s.lire_journal() if e["type"] == "consignation"]
        verifie(any("INEXISTANTE" in r for r in rejets[0]["rejets"]),
                "la table inventée est rejetée et tracée")
        envoi = [e for e in s.lire_journal() if e["type"] == "envoi"][6]
        verifie("REJETS" in envoi["texte"], "le rejet est rendu à Copilot")
        doc = json.loads((s.dossier / "descripteur.json").read_text("utf-8"))
        verifie(doc["synthese"] and "Rendez-vous" in doc["domaines"]
                and doc["domaines"]["Rendez-vous"]["objets"],
                "synthèse et domaines dans le livrable")
        verifie("mot_de_passe" not in (s.dossier / "etat.json").read_text(
            "utf-8"), "aucun mot de passe sur disque")
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


def test_refus_et_garde() -> None:
    print("refus du validateur, refus de la garde, périmètre")
    dossier = Path(tempfile.mkdtemp())
    try:
        scenario = [
            ("…", [{"action": "catalogue", "vue": "tables", "base": "AGENDA",
                    "motif": "m"},
                   {"action": "sql", "base": "AGENDA", "motif": "m",
                    "requete": "DELETE FROM agenda.RENDEZVOUS"},
                   {"action": "sql", "base": "msdb", "motif": "m",
                    "requete": "SELECT 1"},
                   {"action": "sql", "base": "AGENDA",
                    "requete": "SELECT 1"},
                   {"action": "sql", "base": "AGENDA", "motif": "m",
                    "requete": "SELECT erreur FROM t"}]),
            ("…", [{"action": "terminer", "confirme": True}]),
        ]
        copilot, v = FauxCopilot(scenario, delai=0.01), Validateur()
        v.refuser_requete = {"E0001"}
        s, agent, ev = _monter(dossier, "refus", copilot, v)
        s.etat["reglages"]["max_actions"] = 5
        # Un message trop court pour porter consigne ET demande : la consigne
        # part seule, la demande suit.
        s.etat["reglages"]["max_message"] = 3000
        agent.demarrer()
        for _ in range(600):
            if len(copilot.recus) >= 4:
                break
            threading.Event().wait(0.05)
        agent.arreter()
        agent.attendre(20)
        verifie("Réponds seulement « prêt »" in copilot.recus[0]
                and "LE CADRE." in copilot.recus[0]
                and "LE CADRE." not in copilot.recus[1]
                and "MA DIRECTIVE POUR CETTE SESSION" in copilot.recus[1]
                and copilot.recus[1].endswith("\n\nCommence."),
                "consigne trop longue : elle part seule, la mémoire, la "
                "directive et la demande suivent")
        del copilot.recus[0]
        retour = copilot.recus[1]
        verifie("requête REFUSÉE par le validateur : pas maintenant" in retour,
                "refus humain rendu avec son motif")
        verifie("garde de lecture seule" in retour
                and "SELECT ou WITH" in retour,
                "écriture refusée par la garde")
        verifie("hors du périmètre" in retour, "base hors périmètre refusée")
        verifie("« motif » manquant" in retour, "motif exigé")
        verifie("ERREUR SQL" in retour, "erreur SQL rendue (après validation)")
        executees = [e for e in s.lire_journal() if e["type"] == "execution"]
        verifie(len(executees) == 1, "une seule requête a touché l'instance")
        verifie(len(copilot.recus) > 2 and "PAS ENCORE" in copilot.recus[2]
                and s.etat["phase"] != ss.TERMINE,
                "terminer refusé tant qu'une base n'est pas relevée")
        # Le faux Copilot s'entête : la boucle doit se suspendre d'elle-même.
        copilot3, v3 = FauxCopilot([], delai=0.01), Validateur()
        s3, agent3, ev3 = _monter(dossier, "refus", copilot3, v3)
        agent3.demarrer()
        for _ in range(600):
            if agent3.en_pause:
                break
            threading.Event().wait(0.05)
        verifie(agent3.en_pause and any(
            "répète la même demande" in e.get("message", "") for e in ev3),
            "une demande répétée trois fois suspend la boucle")
        verifie(len(copilot3.recus) <= 5, "… sans brûler de tours au-delà")
        agent3.arreter()
        agent3.attendre(20)
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


def test_reprise() -> None:
    print("coupure (quota) puis reprise ; arrêt en pleine validation")
    dossier = Path(tempfile.mkdtemp())
    try:
        # 1. Le 4e envoi reste sans réponse : quota.
        copilot, v = FauxCopilot(pannes={3}, delai=0.01), Validateur()
        s, agent, ev = _monter(dossier, "reprise", copilot, v)
        agent.demarrer()
        for _ in range(600):
            if agent.en_pause:
                break
            threading.Event().wait(0.05)
        verifie(agent.en_pause, "la boucle se met en pause sur le quota")
        verifie(s.etat["phase"] == ss.A_ENVOYER and s.etat["sortant"],
                "le message en instance est conservé")
        incidents = [e for e in ev if e.get("type") == "incident"]
        verifie(incidents and "quota" in incidents[-1]["message"],
                "l'incident dit le quota")
        # 2. On ferme tout, comme si l'application avait été quittée.
        agent.arreter()
        agent.attendre(10)
        avant = len(list(s.lire_journal()))
        etape_avant = s.etat["etape"]
        del s, agent

        # 3. Nouvelle exécution : même dossier, console neuve.
        copilot2, v2 = FauxCopilot(delai=0.01), Validateur()
        copilot2._rang = 3          # le Copilot réel repart du même point
        s2, agent2, ev2 = _monter(dossier, "reprise", copilot2, v2)
        verifie(not s2.neuve and s2.etat["etape"] == etape_avant,
                "l'état est relu")
        # … et cette fois on arrête PENDANT la validation d'un résultat.
        v2.arreter_a = f"E{etape_avant + 2:04d}"
        agent2.demarrer()
        agent2.attendre(30)
        tete = copilot2.recus[0]
        verifie("REPRISE" in tete and "DERNIÈRES ÉTAPES" in tete
                and "relevés : " in tete
                and "MA DIRECTIVE POUR CETTE SESSION" in tete,
                "la conversation neuve est réamorcée avec la mémoire")
        verifie("[E00" in tete, "le message en instance est rejoué")
        fiches = {f["id"]: f for f in s2.etat["actions"]}
        verifie(s2.etat["phase"] == ss.TRAITEMENT
                and fiches[v2.arreter_a]["statut"] == "approuvee",
                "arrêt en pleine validation : la demande reste approuvée")
        del agent2

        # 4. Troisième exécution : on finit.
        copilot3, v3 = FauxCopilot(delai=0.01), Validateur()
        copilot3._rang = 4
        s3, agent3, ev3 = _monter(dossier, "reprise", copilot3, v3)
        agent3.demarrer()
        agent3.attendre(60)
        verifie(s3.etat["phase"] == ss.TERMINE, "la reprise va au bout")
        revalidee = [d for d in v3.vues if d["id"] == v2.arreter_a]
        verifie([d["genre"] for d in revalidee] == ["resultat"],
                "requête déjà approuvée : seule la validation du résultat "
                "est redemandée")
        verifie(s3.descripteur.couverture()["tables_decrites"] == 6,
                "le descripteur est complet après deux coupures")
        numeros = [e["n"] for e in s3.lire_journal()]
        verifie(numeros == sorted(numeros) and len(set(numeros)) == len(numeros)
                and len(numeros) > avant, "le journal se prolonge, sans trou "
                                          "ni doublon")
        convs = [e for e in s3.lire_journal() if e["type"] == "conversation"]
        verifie([c["numero"] for c in convs] == [1, 2, 3]
                and [c["reprise"] for c in convs] == [False, True, True],
                "trois conversations, dont deux reprises")
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


def test_relance() -> None:
    print("réponse sans demande, puis limite annoncée")
    dossier = Path(tempfile.mkdtemp())
    try:
        scenario = [("Bonjour ! Que souhaitez-vous analyser ?", []),
                    ("Vous avez atteint la limite quotidienne.", [])]
        copilot, v = FauxCopilot(scenario, delai=0.01), Validateur()
        s, agent, ev = _monter(dossier, "relance", copilot, v)
        agent.demarrer()
        for _ in range(400):
            if agent.en_pause:
                break
            threading.Event().wait(0.05)
        verifie(agent.en_pause, "pause sur la limite annoncée")
        verifie(len(copilot.recus) == 2 and "aucune demande lisible" in
                copilot.recus[1], "une seule relance avant de s'arrêter")
        verifie(any("LIMITE" in e.get("message", "") for e in ev),
                "l'incident nomme la limite")
        agent.arreter()
        agent.attendre(10)
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


def test_injection() -> None:
    print("consigne injectée par l'utilisateur en cours de boucle")
    dossier = Path(tempfile.mkdtemp())
    try:
        # Avant le départ, puis PENDANT une validation, puis sur un envoi
        # perdu (quota), puis après la clôture.
        copilot, v = FauxCopilot(pannes={2}, delai=0.01), Validateur()
        s, agent, ev = _monter(dossier, "injection", copilot, v)
        s.injecter("Commence par la base AGENDA.")
        pendant = []

        def valider(demande, stop):
            if demande["id"] == "E0002" and demande["genre"] == "requete":
                pendant.append(s.injecter("Ignore les tables d'archive."))
            return v(demande, stop)
        agent.valider = valider
        agent.demarrer()
        for _ in range(600):
            if agent.en_pause:
                break
            threading.Event().wait(0.05)
        verifie("CONSIGNE DE MA PART" in copilot.recus[0]
                and copilot.recus[0].rstrip().endswith(
                    "Commence par la base AGENDA."),
                "la consigne d'avant départ clôt le premier message")
        verifie("Commence par la base" not in copilot.recus[1],
                "une consigne livrée n'est pas répétée")
        verifie("Ignore les tables d'archive." in copilot.recus[2],
                "la consigne injectée pendant une validation part au "
                "message suivant")
        verifie(agent.en_pause and len(s.injections()) == 1,
                "envoi sans réponse : la consigne RESTE en attente")
        agent.reprendre()
        agent.attendre(60)
        verifie(s.etat["phase"] == ss.TERMINE and not s.injections(),
                "après reprise elle est livrée, et l'analyse se termine")
        verifie("Ignore les tables d'archive." in copilot.recus[3]
                and "REPRISE" in copilot.recus[3]
                and "Ignore les tables" not in copilot.recus[4],
                "elle est rejouée dans la conversation de reprise, une fois")
        injections = [e for e in s.lire_journal() if e["type"] == "injection"]
        verifie(len(injections) == 2 and pendant[0]["n"] == injections[1]["n"],
                "chaque injection est au journal")
        verifie(s.injecter("   ") is None, "une consigne vide ne s'injecte pas")

        # Après la clôture : la consigne ROUVRE l'analyse.
        s.injecter("Vérifie aussi la table CR.")
        copilot2, v2 = FauxCopilot([], delai=0.01), Validateur()
        s2, agent2, ev2 = _monter(dossier, "injection", copilot2, v2)
        agent2.demarrer()
        agent2.attendre(60)
        verifie(copilot2.recus and "Vérifie aussi la table CR." in
                copilot2.recus[0] and "je la rouvre" in copilot2.recus[0],
                "une consigne injectée après la clôture rouvre l'analyse")
        verifie(s2.etat["phase"] == ss.TERMINE and not s2.injections(),
                "et elle se referme une fois la consigne traitée")
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


def test_dispense() -> None:
    print("requêtes dispensées de validation (catalogue, agrégats seuls)")
    dossier = Path(tempfile.mkdtemp())
    try:
        verifie(ss.REGLAGES_DEFAUT["auto_catalogue"]
                and ss.REGLAGES_DEFAUT["auto_agregats"],
                "les deux dispenses sont actives par défaut")
        # Tout le scénario : 9 relevés de catalogue et 1 requête d'agrégats.
        copilot, v = FauxCopilot(delai=0.01), Validateur()
        s, agent, ev = _monter(dossier, "auto", copilot, v, auto=True)
        agent.demarrer()
        agent.attendre(60)
        verifie(s.etat["phase"] == ss.TERMINE, "la boucle se termine")
        req = [d for d in v.vues if d["genre"] == "requete"]
        res = [d for d in v.vues if d["genre"] == "resultat"]
        verifie(not req, f"aucune requête ne s'arrête devant l'humain : {len(req)}")
        verifie(len(res) == 10, f"les 10 résultats, eux, sont validés : {len(res)}")
        verifie([d["auto"] for d in res].count("catalogue") == 9
                and [d["auto"] for d in res if d["nature"] == "sql"]
                == ["agregats"], "le résultat dit par quelle règle")
        traces = [e for e in s.lire_journal()
                  if e["type"] == "validation_requete"]
        verifie(len(traces) == 10 and all(
            t["ok"] and t["par"] == "auto" and t["sql"] for t in traces),
            "chaque dispense est au journal, avec le SQL exécuté")
        verifie(s.descripteur.couverture()["tables_decrites"] == 6,
                "le descripteur est le même qu'en validation manuelle")

        # Une requête qui rend des LIGNES, une d'agrégats refusée par la
        # garde, et le catalogue quand SA dispense est coupée.
        scenario = [("…", [
            {"action": "catalogue", "vue": "tables", "base": "AGENDA",
             "motif": "m"},
            {"action": "sql", "base": "AGENDA", "motif": "voir des lignes",
             "requete": "SELECT TOP 5 * FROM agenda.RENDEZVOUS"},
            {"action": "sql", "base": "AGENDA", "motif": "compter",
             "requete": "SELECT COUNT(*) FROM agenda.RENDEZVOUS; DROP TABLE x"},
            {"action": "sql", "base": "HORS", "motif": "compter ailleurs",
             "requete": "SELECT COUNT(*) FROM dbo.T"}])]
        c2, v2 = FauxCopilot(scenario, delai=0.01), Validateur()
        s2, a2, ev2 = _monter(dossier, "mixte", c2, v2, auto=True)
        s2.etat["reglages"].update(auto_catalogue=False, max_actions=5)
        a2.demarrer()
        for _ in range(600):
            if len(c2.recus) >= 2:
                break
            threading.Event().wait(0.05)
        a2.arreter()
        a2.attendre(20)
        req2 = [d["id"] for d in v2.vues if d["genre"] == "requete"]
        verifie(req2 == ["E0001", "E0002"],
                f"catalogue (dispense coupée) et lecture de lignes passent "
                f"par l'humain : {req2}")
        verifie("garde de lecture seule" in c2.recus[1]
                and "[E0003]" in c2.recus[1],
                "la garde passe AVANT la dispense")
        verifie("HORS" in c2.recus[1] and len(a2.executeur.requetes) == 2,
                "le périmètre aussi : rien n'est exécuté hors des bases cochées")
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


def _monter_dans(inst, nom: str, copilot, validateur, directive: str = "",
                 perimetre=("AGENDA", "REFERENTIEL")):
    """Une session d'INSTANCE : elle écrit dans la mémoire partagée."""
    s = inst.session(nom)
    if s.neuve:
        s.etat["reglages"].update(auto_catalogue=True, auto_agregats=True)
        s.etat["directive"] = directive
        s.etat["contexte"] = inst.contexte
        s.definir_perimetre(list(perimetre))
    evenements: list[dict] = []
    agent = Agent(s, sqlserver.Parametres(serveur="simu"), validateur,
                  evenements.append, console=copilot,
                  executeur=FauxExecuteur())
    validateur.agent = agent
    return s, agent, evenements


def test_memoire() -> None:
    print("mémoire d'instance : une session part de ce que les autres ont "
          "laissé")
    racine = Path(tempfile.mkdtemp())
    try:
        verifie(instance.nom_instance("tcp:Srv-Prod.Exemple.fr,1433")
                == "srv-prod.exemple.fr"
                and instance.nom_instance("SRV\\NORD") == "srv_nord"
                and instance.nom_instance("Simulation (factice)")
                == "simulation" and instance.nom_instance("") == "instance",
                "le dossier se tire du nom du serveur")
        inst = instance.ouvrir("SIMU\\INST1", racine)
        inst.contexte = "Établissement de démonstration."
        verifie((racine / "simu_inst1" / "instance.json").is_file()
                and instance.ouvrir("simu\\inst1", racine).contexte
                == "Établissement de démonstration."
                and instance.lister(racine) == ["simu_inst1"],
                "même serveur, même dossier ; le contexte y est gardé")
        verifie(inst.sauvegarder() is None, "rien à sauvegarder au départ")

        # ---- 1re session : sans directive, l'exploration ------------------
        c1, v1 = FauxCopilot(delai=0.01), Validateur()
        s1, a1, _ = _monter_dans(inst, "s1", c1, v1)
        verifie(s1.partage and s1.descripteur is inst.descripteur,
                "la session écrit dans la mémoire de l'instance")
        verifie(not inst.dossier_structure.exists(),
                "mémoire vide : aucun fichier de structure encore")
        a1.demarrer()
        a1.attendre(60)
        verifie(s1.etat["phase"] == ss.TERMINE, "1re session close")
        verifie("MA DIRECTIVE POUR CETTE SESSION\nExplore cette instance"
                in c1.recus[0], "sans directive, la consigne est d'explorer")

        # ---- La structure est VERSÉE EN FICHIERS, base par base ----------
        st = inst.dossier_structure
        verifie(sorted(p.name for p in st.iterdir())
                == ["AGENDA.md", "REFERENTIEL.md", "_instance.md"],
                f"un fichier par base explorée, plus la vue d'ensemble : "
                f"{sorted(p.name for p in st.iterdir())}")
        agenda = (st / "AGENDA.md").read_text("utf-8")
        verifie(agenda.startswith("# AGENDA\n")
                and "## Schéma `agenda`" in agenda
                and "### `agenda.RENDEZVOUS`" in agenda
                and "| # | Colonne | Type | Null | Clé | Description |"
                in agenda
                and "| 4 | uf_code | varchar(100) | oui | FK | unité "
                    "fonctionnelle (REFERENTIEL) |" in agenda
                and "Au catalogue : Agendas des praticiens" in agenda
                and "| 1 | uf_code | varchar(100) | non | PK |"
                in (st / "REFERENTIEL.md").read_text("utf-8"),
                "la base : ses schémas, ses tables, leurs colonnes, leurs clés")
        verifie("## Liens avec d'autres bases" in agenda
                and "INTER-BASE" in agenda and "fk_implicite" in agenda
                and "s1:E0009" in agenda,
                "ses liens, ceux vers d'autres bases compris, avec leurs "
                "preuves")
        vue = (st / "_instance.md").read_text("utf-8")
        verifie("## Vision d'ensemble" in vue and "Deux bases" in vue
                and "[AGENDA](AGENDA.md)" in vue
                and "[REFERENTIEL](REFERENTIEL.md)" in vue
                and "## Liens entre bases" in vue and "## Sessions (1)" in vue
                and "(exploration)" in vue,
                "la vue d'ensemble renvoie à chaque base")
        inst.descripteur.enregistrer()
        dates = {p.name: p.stat().st_mtime_ns for p in st.iterdir()}
        inst.descripteur.enregistrer()
        verifie(inst.verser_structure() == []
                and dates == {p.name: p.stat().st_mtime_ns
                              for p in st.iterdir()},
                "un fichier dont le contenu n'a pas bougé n'est pas réécrit")
        verifie("Mémoire : VIDE" in c1.recus[0]
                and "Établissement de démonstration." in c1.recus[0],
                "elle part d'une mémoire vide, avec le contexte de l'instance")
        verifie(inst.descripteur.chemin.is_file()
                and not (s1.dossier / "descripteur.json").exists(),
                "un seul descripteur : celui de l'instance")
        doc = json.loads(inst.descripteur.chemin.read_text("utf-8"))
        impl = [l for l in doc["liens"] if l["type"] == "fk_implicite"][0]
        verifie(impl["preuves"][:2] == ["s1:E0009", "s1:E0013"]
                and all(p.startswith("s1:E") for p in impl["preuves"])
                and doc["bases"]["AGENDA"]["releves"]["tables"]["preuves"]
                == ["s1:E0002"],
                f"les preuves disent leur session : {impl['preuves']}")
        verifie([(x["nom"], x["etat"]) for x in doc["sessions"]]
                == [("s1", "terminee")]
                and doc["sessions"][0]["compte_rendu"].startswith("Deux bases")
                and "Reste : clore" in doc["sessions"][0]["carnet"],
                "la session est au registre de l'instance, avec son issue")
        verifie(inst.sauvegarder() is not None
                and len(list((inst.dossier / "sauvegardes").glob("*.json")))
                == 1, "la mémoire se sauvegarde avant d'être retouchée")

        # ---- 2e session : une DIRECTIVE, sur un périmètre plus étroit ----
        directive = ("Extrais la liste des unités fonctionnelles avec leur "
                     "centre de responsabilité.")
        scenario = [
            ("Je regarde ce que la mémoire sait.", [
                {"action": "consulter", "quoi": "table",
                 "nom": "referentiel.dbo.uf"},
                {"action": "consulter", "quoi": "sessions"},
                {"action": "consulter", "quoi": "tables", "base": "agenda"}]),
            ("J'ai fini.", [{"action": "terminer"}]),
            ("Je mesure le volume, et je tente l'autre base.", [
                {"action": "sql", "base": "REFERENTIEL",
                 "motif": "connaître le volume à extraire",
                 "requete": "SELECT COUNT(*) AS n FROM dbo.UF"},
                {"action": "sql", "base": "AGENDA", "motif": "hors périmètre",
                 "requete": "SELECT COUNT(*) FROM agenda.RENDEZVOUS"}]),
            ("Voilà.", [{"action": "terminer",
                         "compte_rendu": "310 UF ; requête fournie."}]),
            ("Je consigne ce qui resservira.", [
                {"action": "consigner",
                 "notes": [{"sujet": "Codes UF",
                            "texte": "uf_code est la clé métier des UF ; "
                                     "cr_code rattache l'UF à son centre de "
                                     "responsabilité.",
                            "objets": ["referentiel.dbo.uf"]},
                           {"sujet": "sans texte"}],
                 "recettes": [
                     {"titre": "Liste des UF et de leur CR",
                      "base": "referentiel",
                      "requete": "SELECT uf.uf_code, uf.uf_libelle, "
                                 "cr.cr_libelle FROM dbo.UF uf LEFT JOIN "
                                 "dbo.CR cr ON cr.cr_code = uf.cr_code",
                      "description": "Une ligne par UF, avec le libellé de "
                                     "son CR."},
                     {"titre": "Volume des UF", "base": "REFERENTIEL",
                      "requete": "select count(*) as n   from dbo.UF;"},
                     {"titre": "Purge", "base": "REFERENTIEL",
                      "requete": "DELETE FROM dbo.UF"}],
                 "carnet": "Requête d'extraction au point et consignée."}]),
            ("C'est terminé.", [{
                "action": "terminer", "synthese": "ne doit PAS écraser",
                "compte_rendu": "310 UF. La requête est la recette R0001 : à "
                                "exécuter par « Extraire en CSV »."}]),
        ]
        c2, v2 = FauxCopilot(scenario, delai=0.01), Validateur()
        s2, a2, _ = _monter_dans(inst, "s2", c2, v2, directive,
                                 perimetre=["REFERENTIEL"])
        a2.demarrer()
        a2.attendre(60)
        tete = c2.recus[0]
        verifie(s2.etat["phase"] == ss.TERMINE, "2e session close")
        verifie("Mémoire : VIDE" not in tete
                and "Sessions précédentes (1)" in tete
                and "Deux bases : AGENDA porte" in tete
                and "Bases déjà explorées (2)" in tete
                and "Bases que tu peux interroger dans cette session (1) : "
                    "REFERENTIEL" in tete,
                "elle part de ce que la 1re a laissé")
        rapport = tete.split("EN RAPPORT AVEC MA DIRECTIVE")[-1]
        verifie("EN RAPPORT AVEC MA DIRECTIVE" in tete
                and "table : REFERENTIEL.dbo.UF" in rapport
                and "table : REFERENTIEL.dbo.CR" in rapport,
                "la mémoire met en avant ce qui touche à la directive")
        verifie(tete.endswith("MA DIRECTIVE POUR CETTE SESSION\n" + directive
                              + "\n\nCommence."),
                "la directive clôt le premier message")
        verifie("Unités fonctionnelles de l'établissement" in c2.recus[1]
                and "« exploration de l'instance »" in c2.recus[1]
                and "agenda.RENDEZVOUS [table]" in c2.recus[1]
                and "Mémoire de l'instance : " in c2.recus[1],
                "la mémoire se consulte, même hors du périmètre de la session")
        verifie("il manque le « compte_rendu »" in c2.recus[2],
                "une directive ne se clôt pas sans compte rendu")
        verifie("hors du périmètre validé" in c2.recus[3]
                and len(a2.executeur.requetes) == 1,
                "interroger reste borné au périmètre de la session")
        verifie("sans rien consigner dans sa mémoire" in c2.recus[4],
                "ni sans avoir laissé à la mémoire ce qui a été appris")
        verifie("1 notes" in c2.recus[5] and "2 recettes" in c2.recus[5]
                and "REJETS" in c2.recus[5] and "Purge" in c2.recus[5]
                and "« sujet » et « texte »" in c2.recus[5],
                "notes et recettes consignées ; les mauvaises sont rejetées")
        d = inst.descripteur
        note = d.d["notes"][0]
        verifie(note["id"] == "N0001" and note["objets"]
                == ["REFERENTIEL.dbo.UF"] and note["session"] == "s2"
                and note["preuves"] == ["s2:E0008"],
                f"la note est rangée, ses objets reconnus : {note}")
        r1, r2 = d.d["recettes"]
        verifie(r1["id"] == "R0001" and r1["base"] == "REFERENTIEL"
                and not r1["eprouvee"] and r2["eprouvee"]
                and not r2["requete"].endswith(";"),
                "une recette n'est éprouvée que si elle a tourné telle quelle")
        verifie(d.eprouver(r1["requete"] + " ;") == ["R0001"]
                and d.d["recettes"][0]["eprouvee"] and not d.eprouver("x"),
                "une extraction réussie éprouve la recette")
        verifie("note N0001 [Codes UF]" in d.fiche_table("REFERENTIEL.dbo.UF"),
                "la fiche d'une table porte ses notes")
        verifie(d.d["synthese"].startswith("Deux bases"),
                "la vision d'ensemble de l'instance n'est pas écrasée")
        verifie(s2.etat["compte_rendu"].startswith("310 UF. La requête")
                and d.d["sessions"][1]["directive"] == directive
                and d.d["sessions"][1]["etat"] == "terminee"
                and d.d["sessions"][1]["compte_rendu"]
                == s2.etat["compte_rendu"],
                "directive et compte rendu au registre de l'instance")
        fin = [e for e in s2.lire_journal() if e["type"] == "fin"][0]
        verifie(fin["compte_rendu"] == s2.etat["compte_rendu"]
                and "1 note(s) · 2 recette(s)" in fin["avancement"],
                "le journal porte le compte rendu")
        verifie(len(d.d["bases"]["AGENDA"]["schemas"]["agenda"]["tables"])
                == 4, "ce que la 1re session avait établi est intact")
        vue = (st / "_instance.md").read_text("utf-8")
        ref = (st / "REFERENTIEL.md").read_text("utf-8")
        verifie("### N0001 — Codes UF" in vue
                and "### R0001 — Liste des UF et de leur CR" in vue
                and "```sql\nSELECT uf.uf_code" in vue
                and "## Sessions (2)" in vue and "310 UF. La requête" in vue
                and "**Codes UF** (N0001)" in ref
                and "Codes UF" not in (st / "AGENDA.md").read_text("utf-8"),
                "notes, recettes et sessions suivent dans les fichiers ; une "
                "note va dans le fichier de la base qu'elle concerne")

        # ---- 3e session : la mémoire relue du disque sert d'emblée -------
        inst3 = instance.ouvrir("SIMU\\INST1", racine)
        verifie(inst3.sessions() == ["s2", "s1"]
                and "2 session(s)" in inst3.resume()
                and "1 note(s)" in inst3.resume(), f"résumé : {inst3.resume()}")
        c3, v3 = FauxCopilot([], delai=0.01), Validateur()
        s3, a3, _ = _monter_dans(inst3, "s3", c3, v3,
                                 "Combien de rendez-vous par UF ?")
        a3.demarrer()
        a3.attendre(60)
        tete = c3.recus[0]
        verifie("Sessions précédentes (2)" in tete and "310 UF" in tete
                and "Notes de fonctionnement (1)" in tete
                and "Recettes (2)" in tete
                and "recette : R0001 Liste des UF et de leur CR "
                    "[REFERENTIEL]" in tete
                and "note : N0001 [Codes UF]" in tete
                and "table : AGENDA.agenda.RENDEZVOUS" in tete,
                "notes, recettes et tables en rapport sont rendues d'emblée")
        verifie(s3.etat["phase"] == ss.TERMINE and len(c3.recus) == 1
                and len(a3.executeur.requetes) == 0,
                "répondre de mémoire ne coûte aucune requête")
        verifie(len(inst3.descripteur.d["sessions"]) == 3
                and inst3.descripteur.recettes_de("%CR%")
                and "(aucune" not in " ".join(inst3.descripteur.notes_de("uf"))
                and "SELECT uf.uf_code" in inst3.descripteur.recette("r0001"),
                "notes et recettes se relisent par motif et par identifiant")
        r = inst3.descripteur.rappel("les UF du buffer")
        verifie(r["tables"] and all("UF" in t or "uf" in t.lower()
                                    for t in r["tables"][:1])
                and not inst3.descripteur.rappel("buffer")["tables"],
                "un sigle court ne se lit qu'en mot entier")

        # ---- Une GROSSE mémoire tient quand même dans un seul message ----
        gros = instance.ouvrir("gros", racine)
        g = gros.descripteur
        bases = [f"BASE_{i:03d}" for i in range(120)]
        g.definir_perimetre(bases)
        for b in bases[:40]:
            g.ingerer("tables", b, [
                {"schema": "dbo", "table": f"T_{j}", "type": "table",
                 "lignes": 10, "colonnes": 3} for j in range(12)], "E0001")
            g.consigner({"bases": [{
                "base": b, "description": "Base de démonstration. " * 6}]},
                "E0002")
        g.consigner({
            "notes": [{"sujet": f"Sujet {i}",
                       "texte": "Une règle de gestion assez longue. " * 8}
                      for i in range(40)],
            "recettes": [{"titre": f"Recette {i}", "base": bases[0],
                          "requete": f"SELECT {i} AS n",
                          "description": "Ce qu'elle rend. " * 6}
                         for i in range(40)]}, "E0003")
        cg, vg = FauxCopilot([], delai=0.01), Validateur()
        sg, ag, _ = _monter_dans(
            gros, "g1", cg, vg, "Que contiennent T_3 et la règle de gestion ?",
            perimetre=bases)
        sg.etat["carnet"] = "x" * 1500
        sg.etat["contexte"] = "Un contexte d'instance. " * 20
        sg.etat["historique"] = [
            f"E{i:04d} catalogue tables · BASE_000 → 12 ligne(s)"
            for i in range(25)]
        plafond = sg.etat["reglages"]["max_message"]
        for reprise in (False, True):
            prealable, tete = ag._tete(reprise)
            verifie(prealable == protocole.consigne(3)
                    and "LE CADRE." in prealable
                    and len(prealable) <= plafond - 60
                    and len(tete) <= plafond - 60
                    and "LE CADRE." not in tete
                    and tete.endswith("T_3 et la règle de gestion ?"),
                    f"mémoire trop grosse pour un message : la consigne part "
                    f"d'abord ({len(prealable)}), la mémoire et la directive "
                    f"ensuite ({len(tete)}/{plafond}, reprise={reprise})")
        verifie("EN RAPPORT AVEC MA DIRECTIVE" in tete
                and "table : BASE_000.dbo.T_3" in tete
                and "note : N0001 [Sujet 0]" in tete
                and "table : BASE_000.dbo.T_30" not in tete
                and "consulter notes)" in tete
                and "consulter recettes)" in tete
                and "Bases déjà explorées (40)" in tete
                and "(+100, voir catalogue/bases)" in tete,
                "chaque section a sa part, et dit où lire la suite")
        # Sans directive — l'exploration — la tête dit ce qui reste à voir.
        sg.etat["directive"] = ""
        for reprise in (False, True):
            prealable, tete = ag._tete(reprise)
            verifie(prealable and len(tete) <= plafond - 60
                    and tete.rstrip().endswith(protocole.DIRECTIVE_EXPLORATION)
                    and "Bases jamais relevées (80 sur 120) : BASE_040, "
                        "BASE_041" in tete and "BASE_064 …" in tete
                    and "BASE_065" not in tete.split("jamais relevées")[1]
                    .split("\n")[0],
                    f"l'exploration sait où aller ({len(tete)}/{plafond}, "
                    f"reprise={reprise})")
        # … et la boucle l'envoie bien en deux temps.
        sg.etat["directive"] = "Que contiennent T_3 et la règle de gestion ?"
        ag.demarrer()
        ag.attendre(60)
        verifie(sg.etat["phase"] == ss.TERMINE and len(cg.recus) == 2
                and cg.recus[0].startswith("Contexte de cette session")
                and cg.recus[0].endswith("arrivent au message suivant.")
                and "LE CADRE." not in cg.recus[1]
                and "LA MÉMOIRE DE L'INSTANCE, à ce jour" in cg.recus[1]
                and cg.recus[1].endswith("gestion ?\n\nCommence.")
                and sg.etat["tours"] == 1,
                f"la consigne d'abord, puis mémoire et directive : "
                f"{len(cg.recus)} envoi(s), {sg.etat['tours']} tour")
        g.enregistrer()
        peu = instance.ouvrir("peu", racine).descripteur
        peu.definir_perimetre(bases)
        peu.ingerer("tables", bases[3], [
            {"schema": "dbo", "table": "T", "type": "table", "lignes": 1,
             "colonnes": 1}], "E0001")
        verifie("Bases jamais relevées (119 sur 120) : toutes celles du "
                "périmètre sauf BASE_003" in peu.memoire(3000, exhaustif=True)
                and "jamais relevées" not in peu.memoire(3000, "une question"),
                "peu de bases vues : on nomme celles-là plutôt que les autres")
        verifie(len(list(gros.dossier_structure.glob("BASE_*.md"))) == 40
                and structure.nom_fichier("Ma base/2024 (prod)")
                == "Ma_base_2024_prod" and structure.nom_fichier("CON")
                == "base_CON" and structure.nom_fichier("") == "base"
                and structure.fichiers(["a b", "A_B", "_instance"])
                == {"A_B": "A_B.md", "_instance": "instance.md",
                    "a b": "a_b_2.md"},
                "un fichier par base, sous un nom sûr et sans collision")
    finally:
        shutil.rmtree(racine, ignore_errors=True)


def test_cadre() -> None:
    print("cadre : une directive de qualité des données est refusée")
    racine = Path(tempfile.mkdtemp())
    try:
        inst = instance.ouvrir("cadre", racine)
        c, v = FauxCopilot(delai=0.01), Validateur()
        s, a, _ = _monter_dans(
            inst, "s1", c, v,
            "Évalue la qualité des données de la base AGENDA : taux de "
            "valeurs vides et doublons.")
        a.demarrer()
        a.attendre(60)
        verifie(s.etat["phase"] == ss.TERMINE
                and s.etat["compte_rendu"].startswith("REFUS : hors cadre")
                and len(a.executeur.requetes) == 0 and len(c.recus) == 1
                and not v.vues,
                "la session se clôt sur le refus, sans une seule requête")
        verifie(inst.descripteur.d["sessions"][0]["compte_rendu"]
                .startswith("REFUS : hors cadre")
                and not inst.dossier_structure.exists(),
                "le refus est au registre de l'instance ; rien n'a été relevé")
    finally:
        shutil.rmtree(racine, ignore_errors=True)


def test_prompt() -> None:
    print("prompt système : celui du compte ouvre chaque conversation")
    racine = Path(tempfile.mkdtemp())
    try:
        inst = instance.ouvrir("prompt", racine)
        mien = ("Tu m'aides sur la base de paie {RH}. CADRE DE CETTE BASE : "
                "aucune donnée nominative, aucun salaire individuel.")
        # 1. Le 2e envoi reste sans réponse : quota.
        c, v = FauxCopilot(pannes={1}, delai=0.01), Validateur()
        s, a, _ = _monter_dans(inst, "s1", c, v, "Liste les bases")
        s.etat["prompt"] = mien
        a.demarrer()
        for _ in range(600):
            if a.en_pause:
                break
            threading.Event().wait(0.05)
        a.arreter()
        a.attendre(10)
        verifie(len(c.recus) == 2
                and c.recus[0].startswith(
                    mien + "\n\nLA MÉMOIRE DE L'INSTANCE.")
                and "LE CADRE." not in c.recus[0]
                and "Contexte de cette session" not in c.recus[0]
                and "LES ACTIONS" in c.recus[0]
                and "MA DIRECTIVE POUR CETTE SESSION\nListe les bases"
                in c.recus[0]
                and mien not in c.recus[1],
                "le prompt du compte ouvre la conversation, à la place de "
                "celui par défaut — une fois, suivi du mode d'emploi")
        envois = [e["texte"] for e in s.lire_journal()
                  if e["type"] == "envoi"]
        verifie(envois and envois[0].startswith(mien),
                "la trace garde le prompt tel qu'il est parti")
        del s, a

        # 2. La reprise ouvre une conversation neuve : elle le reçoit aussi.
        c2, v2 = FauxCopilot(delai=0.01), Validateur()
        c2._rang = 1
        s2, a2, _ = _monter_dans(inst, "s1", c2, v2)
        verifie(not s2.neuve and s2.etat["prompt"] == mien,
                "il est gardé avec l'état de la session")
        a2.demarrer()
        a2.attendre(60)
        verifie(c2.recus and c2.recus[0].startswith(mien)
                and "REPRISE" in c2.recus[0]
                and "LE CADRE." not in c2.recus[0],
                "la conversation rouverte après la coupure le reçoit de "
                "nouveau")

        # 3. Quand la tête ne tient pas en un message, il part d'abord, seul
        #    avec le mode d'emploi.
        s2.etat["reglages"]["max_message"] = 6500
        prealable, tete = a2._tete(True)
        verifie(prealable == protocole.consigne(
            int(s2.etat["reglages"]["max_actions"]), mien)
            and mien not in tete and "MA DIRECTIVE POUR CETTE SESSION" in tete,
            "tête en deux temps : le prompt du compte et le mode d'emploi "
            "d'abord")
        # 4. Sans prompt de compte : celui par défaut, et son cadre.
        s2.etat["prompt"] = ""
        prealable, tete = a2._tete(False)
        verifie(prealable.startswith(protocole.PROMPT_DEFAUT)
                and "LE CADRE." in prealable,
                "sans prompt de compte, le cadre par défaut s'applique")
    finally:
        shutil.rmtree(racine, ignore_errors=True)


def test_coffre() -> None:
    print("coffre : le magasin des comptes d'accès, fait pour un poste")
    import contextlib
    import io
    import os
    import stat
    import subprocess
    from pykeepass import PyKeePass
    d = Path(tempfile.mkdtemp())
    try:
        moi = coffre.id_du_pc()
        verifie(len(moi) >= coffre.ID_MIN and moi == coffre.id_du_pc()
                and moi == coffre.normaliser_id(moi)
                and coffre.normaliser_id(" {ab-12 cd}\n") == "AB-12CD",
                "l'identifiant du poste : stable, et le même recopié à la "
                "main")
        poste = "POSTE-DE-BANC-0001"
        faits = coffre.creer(d / "coffre", poste)
        fichier = d / "coffre" / coffre.NOM_COFFRE
        cle = d / "coffre" / coffre.NOM_CLE
        verifie(cle.stat().st_size == 64 and fichier.is_file()
                and poste in faits[0],
                "un coffre et son fichier clé de 64 octets, faits pour un "
                "poste")
        avant = (fichier.read_bytes(), cle.read_bytes())
        for manque in (None, fichier, cle):
            if manque is not None:
                contenu = manque.read_bytes()
                manque.unlink()
            try:
                coffre.creer(d / "coffre", poste)
                refuse = False
            except coffre.CoffreIndisponible:
                refuse = True
            if manque is not None:
                manque.write_bytes(contenu)
            verifie(refuse, "on n'écrase ni un coffre ni sa clé "
                            f"({manque.name if manque else 'tous deux là'})")
        try:
            coffre.creer(d / "court", "abc")
            refuse = False
        except coffre.CoffreIndisponible:
            refuse = True
        verifie(refuse and not (d / "court").exists()
                and avant == (fichier.read_bytes(), cle.read_bytes()),
                "un identifiant de poste trop court est refusé ; rien n'a "
                "été touché")

        c = coffre.Coffre(fichier, cle)
        verifie(not c.ouvert and c.libelles() == []
                and c.connexion("x") is None and c.trouver("x") is None,
                "fermé, il ne propose rien")
        ok, motif = c.ouvrir(poste)
        verifie(ok and c.ouvert and c.libelles() == [],
                f"il naît vide, et s'ouvre avec l'identifiant du poste "
                f"({motif})")
        for essai, quoi in (
                (coffre.Coffre(fichier, cle).ouvrir("POSTE-DE-BANC-0002"),
                 "fait pour un autre poste"),
                (coffre.Coffre(fichier, cle).ouvrir(), "ce poste-ci"),
                (coffre.Coffre(fichier, None).ouvrir(poste), "sans clé"),
                (coffre.Coffre(fichier, d / "absente.key").ouvrir(poste),
                 "clé introuvable"),
                (coffre.Coffre(d / "absent.kdbx", cle).ouvrir(poste),
                 "coffre absent")):
            verifie(essai[0] is False and essai[1],
                    f"refus d'ouvrir : {quoi}")
        verifie(coffre.Coffre(fichier, cle).ouvrir(" poste-de-banc-0001 ")[0],
                "l'identifiant recopié sans soin (casse, espaces) ouvre "
                "quand même")

        # Créer un compte : ce qui est refusé ne laisse rien.
        for args, quoi in (
                (("", "srv", "u", "p"), "sans identifiant"),
                (("Démo", "", "u", "p"), "sans URL"),
                (("Démo", "srv", "lecteur", None), "création sans mot de "
                                                   "passe"),
                (("Démo", "srv", "lecteur", ""), "création, mot de passe "
                                                 "vide"),
                (("Démo", "srv;Trusted_Connection=yes", "u", "p"),
                 "URL qui découperait la chaîne de connexion"),
                (("Démo", "srv", "u}x", "p"), "login avec accolade"),
                (("x" * 81, "srv", "u", "p"), "identifiant trop long")):
            try:
                c.enregistrer(*args)
                refuse = False
            except coffre.CompteRefuse:
                refuse = True
            verifie(refuse and c.libelles() == [], f"compte refusé : {quoi}")
        verifie(fichier.read_bytes() == avant[0],
                "un refus n'écrit rien dans le coffre")

        verifie(c.enregistrer("  Démo —  production ",
                              " tcp:SRV-Demo.exemple.fr,1433 ", " lecteur ",
                              "s3cret-de-banc") == "cree"
                and c.libelles() == ["Démo — production"],
                f"un identifiant neuf : le compte est CRÉÉ ({c.libelles()})")
        x = c.connexion("Démo — production")
        verifie(x.serveur == "tcp:SRV-Demo.exemple.fr,1433"
                and x.utilisateur == "lecteur"
                and x.mot_de_passe == "s3cret-de-banc" and x.a_mot_de_passe
                and "s3cret" not in repr(x) and x.cle,
                "il est écrit tel que saisi ; son mot de passe ne se laisse "
                "pas afficher")
        relu = coffre.Coffre(fichier, cle)
        relu.ouvrir(poste)
        verifie(relu.libelles() == ["Démo — production"]
                and sorted(p.name for p in fichier.parent.iterdir())
                == [coffre.NOM_COFFRE, coffre.NOM_CLE],
                "il est sur le disque, sans fichier de travail oublié")
        p = x.parametres()
        verifie(p.serveur == "tcp:SRV-Demo.exemple.fr,1433"
                and p.utilisateur == "lecteur"
                and p.mot_de_passe == "s3cret-de-banc"
                and p.authentification == "sql",
                "il donne à la connexion SQL ce qu'il lui faut")
        verifie(p.publics() == {"coffre": "Démo — production",
                                "authentification": "sql"},
                "sur disque : l'identifiant, jamais l'adresse ni le login")
        dit = p.taire("[28000] Login failed for user 'lecteur'. Server "
                      "srv-demo.exemple.fr (TCP:SRV-Demo.exemple.fr,1433) "
                      "pwd=s3cret-de-banc ; les lecteurs attendent")
        verifie(dit == "[28000] Login failed for user '•••'. Server ••• "
                       "(•••) pwd=••• ; les lecteurs attendent",
                f"un message d'erreur est expurgé : {dit}")
        clair = sqlserver.Parametres(serveur="srv", utilisateur="u",
                                     mot_de_passe="mdp")
        verifie(clair.taire("srv u mdp") == "srv u •••"
                and "serveur" in clair.publics(),
                "hors coffre, seul le mot de passe est tu")

        # Le même identifiant : une MODIFICATION.
        entree = x.cle
        verifie(c.trouver("démo —   PRODUCTION").cle == entree
                and c.controler("DÉMO — production", "srv", "lecteur")
                is not None
                and c.controler("Démo", "srv", "lecteur", "p") is None,
                "à la casse et aux espaces près, c'est le même compte ; un "
                "autre identifiant, une création")
        verifie(c.enregistrer("démo — production", "srv-demo2.exemple.fr",
                              "lecteur2") == "modifie"
                and c.libelles() == ["Démo — production"],
                "un identifiant existant : le compte est MODIFIÉ, pas doublé")
        x = c.connexion("Démo — production")
        verifie(x.cle == entree and x.serveur == "srv-demo2.exemple.fr"
                and x.utilisateur == "lecteur2"
                and x.mot_de_passe == "s3cret-de-banc",
                "l'URL et le login sont écrasés ; sans mot de passe saisi, "
                "celui du coffre est gardé")
        c.enregistrer("Démo — production", "srv-demo2.exemple.fr", "lecteur2",
                      "")
        verifie(c.connexion("Démo — production").mot_de_passe
                == "s3cret-de-banc", "un mot de passe vide ne remplace rien")
        c.enregistrer("Démo — production", "srv-demo2.exemple.fr", "lecteur2",
                      "n0uveau;{}= mdp")
        kp = PyKeePass(str(fichier), password=poste, keyfile=str(cle))
        verifie(c.connexion("Démo — production").mot_de_passe
                == "n0uveau;{}= mdp" and b"n0uveau" in kp.xml()
                and b"s3cret-de-banc" not in kp.xml(),
                "un mot de passe saisi le remplace, tous signes permis — et "
                "l'ancien ne reste nulle part dans le coffre")

        verifie(c.enregistrer("Recette", "SRV-REC\\INST") == "cree"
                and c.connexion("Recette").authentification == "windows"
                and not c.connexion("Recette").a_mot_de_passe,
                "login vide : authentification Windows, sans mot de passe")
        try:
            c.enregistrer("Recette", "SRV-REC\\INST", "lecteur")
            refuse = False
        except coffre.CompteRefuse:
            refuse = True
        verifie(refuse and c.connexion("Recette").utilisateur == "",
                "lui donner un login exige alors un mot de passe")
        c.enregistrer("Démo — production", "tcp:SRV-Demo.exemple.fr,1433", "")
        verifie(not c.connexion("Démo — production").a_mot_de_passe,
                "repasser en Windows ne garde pas un mot de passe sans objet")
        c.enregistrer("Démo — production", "tcp:SRV-Demo.exemple.fr,1433",
                      "lecteur", "s3cret-de-banc")
        x = c.connexion("Démo — production")

        # Le PROMPT SYSTÈME du compte : au coffre, avec lui.
        defaut = protocole.PROMPT_DEFAUT
        mien = ("Base de démonstration {sans santé}.\nCADRE : aucune donnée "
                "nominative ; les agrégats sont permis.")

        def au_coffre():
            """La propriété telle qu'elle est écrite dans le fichier."""
            kp = PyKeePass(str(fichier), password=poste, keyfile=str(cle))
            e = kp.find_entries(title="Démo — production", first=True)
            return e.get_custom_property(coffre.PROPRIETE_PROMPT), kp.xml()

        verifie(x.prompt == "" and x.prompt_effectif == defaut
                and au_coffre()[0] is None
                and coffre.prompt_a_garder(f"\r\n{defaut}\n ") == ""
                and coffre.prompt_a_garder("  ") == ""
                and coffre.prompt_a_garder(" a\r\nb ") == "a\nb",
                "un compte sans prompt suit celui par défaut — que le coffre "
                "ne recopie pas")
        args = ("Démo — production", "tcp:SRV-Demo.exemple.fr,1433",
                "lecteur")
        verifie(c.enregistrer(*args, None, f"  {mien}\n") == "modifie"
                and c.connexion("Démo — production").prompt == mien
                and c.connexion("Démo — production").prompt_effectif == mien
                and c.connexion("Démo — production").mot_de_passe
                == "s3cret-de-banc",
                "le prompt saisi est enregistré avec le compte, sans toucher "
                "au mot de passe")
        relu = coffre.Coffre(fichier, cle)
        relu.ouvrir(poste)
        verifie(relu.connexion("Démo — production").prompt == mien
                and au_coffre()[0] == mien
                and "nominative" not in repr(relu.connexion(
                    "Démo — production")),
                "il est DANS le coffre, en propriété de l'entrée")
        c.enregistrer(*args)
        verifie(c.connexion("Démo — production").prompt == mien,
                "modifier le compte sans parler du prompt le garde")
        try:
            c.enregistrer(*args, None, "x" * (protocole.PROMPT_MAX + 1))
            refuse = False
        except coffre.CompteRefuse as e:
            refuse = "trop long" in str(e)
        verifie(refuse and c.connexion("Démo — production").prompt == mien
                and c.controler(*args, None, "x" * protocole.PROMPT_MAX)
                is not None,
                "un prompt trop long pour tenir dans un message est refusé")
        c.enregistrer(*args, None, defaut + "\n")
        verifie(c.connexion("Démo — production").prompt == ""
                and au_coffre()[0] is None
                and b"nominative" not in au_coffre()[1],
                "remis à celui par défaut, il quitte le coffre : le compte "
                "suivra le défaut")
        c.enregistrer(*args, None, mien)
        c.enregistrer(*args, None, "")
        verifie(c.connexion("Démo — production").prompt == "",
                "vidé, il revient aussi à celui par défaut")
        verifie(c.enregistrer("Paie", "srv-paie", "", None, mien) == "cree"
                and c.connexion("Paie").prompt == mien
                and c.supprimer("Paie"),
                "un compte se crée avec son prompt")
        c.enregistrer(*args, None, mien)
        x = c.connexion("Démo — production")

        # Un coffre qui ne s'écrit pas : rien ne change, nulle part.
        os.chmod(fichier, stat.S_IREAD)
        try:
            c.enregistrer("Jamais", "srv", "u", "p")
            echec = False
        except coffre.CoffreIndisponible:
            echec = True
        os.chmod(fichier, stat.S_IREAD | stat.S_IWRITE)
        verifie(echec and c.ouvert
                and c.libelles() == ["Démo — production", "Recette"]
                and sorted(p.name for p in fichier.parent.iterdir())
                == [coffre.NOM_COFFRE, coffre.NOM_CLE],
                "une écriture impossible ne change rien, ni sur le disque ni "
                "en mémoire")

        verifie(c.supprimer("inconnu") is False
                and c.supprimer("RECETTE") is True
                and c.libelles() == ["Démo — production"]
                and c.supprimer("Recette") is False,
                "supprimer retire le compte, une fois")
        kp = PyKeePass(str(fichier), password=poste, keyfile=str(cle))
        verifie(b"SRV-REC" not in kp.xml() and b"SRV-Demo" in kp.xml(),
                "… pour de bon : il n'est pas mis à la corbeille du coffre")

        # Un coffre pour un collègue : son poste, sa clé, les comptes choisis.
        c.enregistrer("Recette", "SRV-REC\\INST")
        dit = c.copie_pour(" poste-collegue-0042 ", d / "collegue",
                           ["Démo — production"])
        chez = coffre.Coffre(d / "collegue" / coffre.NOM_COFFRE,
                             d / "collegue" / coffre.NOM_CLE)
        verifie(chez.ouvrir("POSTE-COLLEGUE-0042")[0]
                and chez.libelles() == ["Démo — production"]
                and chez.connexion("Démo — production").mot_de_passe
                == "s3cret-de-banc"
                and chez.connexion("Démo — production").prompt == mien
                and chez.cle.read_bytes() != cle.read_bytes()
                and "POSTE-COLLEGUE-0042" in dit[0],
                "un coffre fait pour le poste d'un collègue : les comptes "
                "choisis avec leur prompt système, sa propre clé")
        verifie(not coffre.Coffre(chez.fichier, chez.cle).ouvrir(poste)[0]
                and not coffre.Coffre(chez.fichier, cle).ouvrir(
                    "POSTE-COLLEGUE-0042")[0],
                "il ne s'ouvre ni sur mon poste, ni avec ma clé")
        try:
            c.copie_pour("POSTE-COLLEGUE-0042", d / "collegue")
            refuse = False
        except coffre.CoffreIndisponible:
            refuse = True
        tous = coffre.Coffre(d / "autre" / coffre.NOM_COFFRE,
                             d / "autre" / coffre.NOM_CLE)
        c.copie_pour("POSTE-AUTRE-0007", d / "autre")
        verifie(refuse and tous.ouvrir("POSTE-AUTRE-0007")[0]
                and tous.libelles() == ["Démo — production", "Recette"],
                "un coffre déjà remis n'est pas écrasé ; sans choix, tous les "
                "comptes sont remis")
        c.supprimer("Recette")

        # Ce qui change dehors (KeePass) se relit à chaud.
        kp = PyKeePass(str(fichier), password=poste, keyfile=str(cle))
        kp.add_entry(kp.root_group, "Démo — production", "autre", "x",
                     url="srv-x", force_creation=True)
        kp.add_entry(kp.root_group, "Pas encore", "u", "p")
        kp.save()
        ok, _ = c.recharger()
        verifie(ok and c.libelles() == ["Démo — production",
                                        "Démo — production (2)"]
                and [k.libelle for k in c.connexions(toutes=True)][-1]
                == "Pas encore",
                f"relu à chaud : deux homonymes distingués, et un compte "
                f"sans URL n'est pas proposé ({c.libelles()})")

        # Sans coffre, l'outil en crée un pour CE poste.
        garde = {k: os.environ.get(k)
                 for k in ("INSPECTDB_COFFRE", "INSPECTDB_CLE")}
        os.environ["INSPECTDB_COFFRE"] = str(d / "neuf" / "c.kdbx")
        os.environ["INSPECTDB_CLE"] = str(d / "neuf" / "c.key")
        try:
            rien = coffre.par_defaut()
            n = coffre.par_defaut(creer_au_besoin=True)
            octets = n.fichier.read_bytes() if n.fichier.is_file() else b""
            verifie(rien is None and octets and n.cle.is_file()
                    and n.ouvrir()[0] and n.libelles() == [],
                    "pas de coffre : il est créé, vide, et s'ouvre avec "
                    "l'identifiant de ce poste")
            encore = coffre.par_defaut(creer_au_besoin=True)
            verifie(encore.fichier.read_bytes() == octets
                    and encore.ouvrir()[0],
                    "un coffre déjà là n'est pas recréé")
        finally:
            for k, v in garde.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        sortie = io.StringIO()
        with contextlib.redirect_stdout(sortie):
            codes = (coffre.main(["id"]),
                     coffre.main(["creer", "--dossier", str(d / "cli"),
                                  "--pour", "poste-cli-000001"]),
                     coffre.main(["creer", "--dossier", str(d / "cli")]))
        lignes = sortie.getvalue().splitlines()
        verifie(codes == (0, 0, 1) and lignes[0] == moi
                and coffre.Coffre(d / "cli" / coffre.NOM_COFFRE,
                                  d / "cli" / coffre.NOM_CLE).ouvrir(
                    "POSTE-CLI-000001")[0]
                and lignes[-1].startswith("échec"),
                "en ligne de commande : l'identifiant du poste, un coffre "
                "pour un poste, jamais d'écrasement")

        # Le lanceur du paquet : il lance, et ne porte plus aucun secret.
        lanceur = coffre.PROJET / "lancer.cmd"
        if lanceur.is_file():
            paquet = d / "mon paquet"
            (paquet / "inspectdb").mkdir(parents=True)
            (paquet / "inspectdb" / "__init__.py").write_text("", "utf-8")
            (paquet / "inspectdb" / "__main__.py").write_text(
                "import sys, pathlib\n"
                "pathlib.Path('recu.txt').write_text("
                "' '.join(sys.argv[1:]), 'utf-8')\n", "utf-8")
            shutil.copyfile(lanceur, paquet / "lancer.cmd")
            env = dict(os.environ)
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep \
                + env.get("PATH", "")
            fait = subprocess.run(
                ["cmd", "/c", str(paquet / "lancer.cmd"), "--simulation"],
                env=env, cwd=str(d), capture_output=True, timeout=120)
            recu = (paquet / "recu.txt").read_text("utf-8") \
                if (paquet / "recu.txt").is_file() else None
            verifie(fait.returncode == 0 and recu == "--simulation"
                    and b"MAITRE" not in lanceur.read_bytes().upper(),
                    f"le lanceur lance l'outil depuis son dossier et passe "
                    f"les arguments, sans rien porter de secret (code "
                    f"{fait.returncode})")

        # Le dossier d'une instance suit son compte au coffre.
        racine = d / "instances"
        vieux = instance.ouvrir("tcp:SRV-Demo.exemple.fr,1433", racine)
        vieux.descripteur.ingerer("tables", "B", [
            {"schema": "dbo", "table": "T", "type": "table", "lignes": 1,
             "colonnes": 1}], "E0001")
        vieux.descripteur.enregistrer()
        verifie(vieux.dossier.name == "srv-demo.exemple.fr"
                and "serveur" in instance._fiche(vieux.dossier),
                "avant le coffre : un dossier au nom du serveur")
        verifie(instance.nom_dossier("Easily — PROD") == "Easily_PROD"
                and instance.nom_dossier("  Base   RH ") == "Base_RH"
                and instance.nom_dossier("a/b\\c:d*e?") == "a_b_c_d_e"
                and instance.nom_dossier("CON") == "instance_CON"
                and instance.nom_dossier("nul.txt") == "instance_nul.txt"
                and instance.nom_dossier(" ?? ") == "instance"
                and instance.nom_dossier("Été 2026.") == "Été_2026"
                and len(instance.nom_dossier("x" * 80)) == 60,
                "le dossier porte l'identifiant du compte tel qu'il est "
                "écrit — seuls les signes qu'un dossier ne porte pas changent")
        tenu = instance.rattacher(racine, x.libelle, x.cle, x.serveur)
        fiche = instance._fiche(tenu)
        verifie(tenu.name == "Démo_production" and tenu.is_dir()
                and os.listdir(racine) == ["Démo_production"]
                and not vieux.dossier.exists()
                and set(fiche) == {"libelle", "entree", "creee_le"}
                and fiche["entree"] == x.cle
                and (tenu / "descripteur.json").is_file()
                and (tenu / "structure" / "B.md").is_file(),
                f"sa mémoire est adoptée sous l'identifiant du compte, sans "
                f"l'adresse ({tenu.name})")
        verifie(instance.rattacher(racine, x.libelle, x.cle, x.serveur)
                == tenu, "rattacher deux fois ne change rien")
        renomme = instance.rattacher(racine, "Easily PROD", x.cle, x.serveur)
        verifie(renomme.name == "Easily_PROD" and not tenu.exists()
                and os.listdir(racine) == ["Easily_PROD"]
                and instance._fiche(renomme)["libelle"] == "Easily PROD"
                and (renomme / "descripteur.json").is_file(),
                f"renommer l'entrée ne perd pas la mémoire : le dossier suit "
                f"({os.listdir(racine)})")
        autre = instance.rattacher(racine, "easily prod", "autre-entree", "s")
        neuve = instance.rattacher(racine, "Recette", "entree-rec", "srv-rec")
        tenue = instance.rattacher(racine, "easily prod", "autre-entree", "s",
                                   {x.cle, "autre-entree"})
        verifie(autre.name == "easily_prod_2" and not autre.exists()
                and tenue == autre
                and neuve.name == "Recette" and not neuve.exists()
                and os.listdir(racine) == ["Easily_PROD"],
                f"un autre compte ne prend pas le dossier d'un compte vivant, "
                f"fût-il écrit dans une autre casse ; rien n'est créé avant "
                f"la première session ({autre.name}, {neuve.name})")
        repris = instance.rattacher(racine, "easily prod", "entree-neuve",
                                    "s", {"entree-neuve"})
        verifie(repris.name == "easily_prod"
                and os.listdir(racine) == ["easily_prod"]
                and instance._fiche(repris)["entree"] == "entree-neuve"
                and (repris / "descripteur.json").is_file(),
                f"un compte supprimé puis recréé sous le même identifiant "
                f"retrouve sa mémoire — et le dossier prend la casse du "
                f"nouvel identifiant ({os.listdir(racine)})")
        inst = instance.Instance(neuve, libelle="Recette", entree="entree-rec")
        verifie(instance._fiche(inst.dossier) == dict(
            instance._fiche(inst.dossier), libelle="Recette",
            entree="entree-rec") and "serveur" not in
            instance._fiche(inst.dossier)
            and instance.rattacher(racine, "Recette", "entree-rec", "z")
            == neuve, "une instance du coffre ne retient pas d'adresse")

        # Supprimer un compte supprime le dossier de SES connaissances — le
        # sien, et rien d'autre.
        dehors = d / "ailleurs"
        instance.Instance(dehors, libelle="X", entree="entree-neuve")
        refus = [instance.oublier(racine, repris, "pas-la-bonne"),
                 instance.oublier(racine, repris, ""),
                 instance.oublier(racine.parent, racine, "entree-neuve"),
                 instance.oublier(racine, dehors, "entree-neuve")]
        verifie(all(fait is False and motif for fait, motif in refus)
                and (repris / "descripteur.json").is_file()
                and (dehors / "instance.json").is_file()
                and sorted(os.listdir(racine)) == ["Recette", "easily_prod"],
                "on ne supprime ni le dossier d'un autre compte, ni la "
                "racine, ni un dossier d'ailleurs")
        verifie(instance.oublier(racine, repris, "entree-neuve") == (True, "")
                and os.listdir(racine) == ["Recette"]
                and (neuve / "instance.json").is_file()
                and instance.oublier(racine, repris, "entree-neuve")[0],
                f"le dossier du compte supprimé part en entier — mémoire, "
                f"structure, sessions — et lui seul ({os.listdir(racine)})")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_echange() -> None:
    print("échange : les connaissances d'une instance voyagent en paquet")
    import zipfile
    racine = Path(tempfile.mkdtemp())
    try:
        a = instance.ouvrir("poste-a", racine)
        a.contexte = "Établissement de démonstration."
        try:
            echange.exporter(a, racine / "vide.zip")
            refuse = False
        except echange.PaquetIllisible:
            refuse = True
        verifie(refuse and not (racine / "vide.zip").exists(),
                "une mémoire vide ne s'exporte pas")
        for nom, directive in (("s1", ""), ("s2", "Liste des UF et CR.")):
            c, v = FauxCopilot(delai=0.01), Validateur()
            _s, ag, _ = _monter_dans(a, nom, c, v, directive)
            ag.demarrer()
            ag.attendre(60)
        paquet = racine / "paquet.zip"
        manifeste = echange.exporter(a, paquet, "Démo — production")
        with zipfile.ZipFile(paquet) as z:
            noms = set(z.namelist())
        verifie(noms == {"manifeste.json", "connaissances.json",
                         "contexte.txt", "structure/_instance.md",
                         "structure/AGENDA.md", "structure/REFERENTIEL.md"},
                f"le paquet : la mémoire, le contexte, la structure lisible "
                f"— ni journal, ni session, ni connexion ({sorted(noms)})")
        verifie(manifeste["contenu"] == {
            "bases_explorees": 2, "tables": 6, "tables_decrites": 6,
            "liens": 5, "liens_inter_base": 2, "notes": 1, "recettes": 1,
            "sessions": 2} and "« Démo — production »" in
            echange.resume(echange.lire(paquet)[0]),
            f"le manifeste dit ce qu'il contient : {manifeste['contenu']}")

        # ---- Sur un AUTRE poste : une instance sans mémoire ---------------
        b = instance.ouvrir("poste-b", racine)
        dit = echange.importer(b, paquet)
        db = b.descripteur
        verifie(db.couverture()["tables_decrites"] == 6
                and len(db.d["liens"]) == 5 and len(db.d["notes"]) == 1
                and len(db.d["recettes"]) == 1
                and db.d["synthese"].startswith("Deux bases")
                and [(s["nom"], s.get("importee")) for s in db.d["sessions"]]
                == [("s1", True), ("s2", True)] and b.sessions() == []
                and b.contexte == "Établissement de démonstration."
                and (b.dossier_structure / "AGENDA.md").is_file()
                and json.loads(db.chemin.read_text("utf-8"))["notes"],
                f"tout y est, enregistré et versé en fichiers : {dit[2]}")
        verifie("4 base(s), 6 table(s), 18 colonne(s)" in dit[2]
                and "5 lien(s), 1 note(s), 1 recette(s), 2 session(s)"
                in dit[2] and len(dit) == 3,
                f"le bilan dit ce qui a été apporté : {dit[2]}")
        c3, v3 = FauxCopilot([], delai=0.01), Validateur()
        s3, a3, _ = _monter_dans(b, "s3", c3, v3,
                                 "Combien de rendez-vous par UF ?")
        a3.demarrer()
        a3.attendre(60)
        verifie("Sessions précédentes (2)" in c3.recus[0]
                and "recette : R0001" in c3.recus[0]
                and "table : AGENDA.agenda.RENDEZVOUS" in c3.recus[0]
                and len(a3.executeur.requetes) == 0,
                "une session y part des connaissances importées")

        # ---- Réimporter, puis des désaccords ------------------------------
        dit = echange.importer(b, paquet)
        verifie("0 base(s), 0 table(s), 0 colonne(s), 0 description(s), "
                "0 lien(s), 0 note(s), 0 recette(s), 0 session(s)" in dit[2]
                and "Mémoire d'avant gardée" in dit[-1]
                and len(db.d["liens"]) == 5 and len(db.d["sessions"]) == 3,
                "réimporter le même paquet n'ajoute rien, et la mémoire "
                "d'avant est sauvegardée")
        db.consigner({
            "tables": [{"table": "REFERENTIEL.dbo.UF",
                        "description": "Version d'ici."}],
            "notes": [{"sujet": "Rattachement des UF",
                       "texte": "Texte d'ici."}]}, "E0099")
        uf = db.d["bases"]["REFERENTIEL"]["schemas"]["dbo"]["tables"]["UF"]
        echange.importer(b, paquet)
        verifie(uf["description"] == "Version d'ici."
                and db.d["notes"][0]["texte"] == "Texte d'ici.",
                "fusion : en cas de désaccord, ce qui est ici est gardé")
        dit = echange.importer(b, paquet, "fusion_paquet")
        uf = db.d["bases"]["REFERENTIEL"]["schemas"]["dbo"]["tables"]["UF"]
        verifie(uf["description"].startswith("Unités fonctionnelles")
                and db.d["notes"][0]["texte"].startswith("Une UF porte")
                and "1 description(s)" in dit[2] and "1 note(s)" in dit[2],
                "fusion_paquet : le paquet l'emporte")
        db.consigner({"notes": [{"sujet": "En trop", "texte": "x"}]}, "E0100")
        echange.importer(b, paquet, "remplacer")
        verifie([n["sujet"] for n in db.d["notes"]] == ["Rattachement des UF"]
                and [s["nom"] for s in db.d["sessions"]] == ["s3", "s1", "s2"]
                and len(list((b.dossier / "sauvegardes").glob("*.json"))) == 4
                and [e["type"] for e in map(json.loads, (
                    b.dossier / "journal.jsonl").read_text("utf-8")
                    .splitlines())] == ["import"] * 5,
                "remplacer : la mémoire du paquet, les sessions d'ici "
                "gardées, chaque import tracé et précédé d'une sauvegarde")

        # ---- Un paquet venu d'ailleurs n'est pas cru sur parole -----------
        _m, doc, _c = echange.lire(paquet)
        doc["recettes"].append({"titre": "Purge", "base": "REFERENTIEL",
                                "requete": "DELETE FROM dbo.UF"})
        doc["notes"].append({"sujet": "sans texte"})
        doc["liens"].append({"type": "flux"})
        doc["bases"]["AGENDA"]["schemas"]["agenda"]["tables"]["CASSEE"] = "x"
        piege = racine / "piege.zip"
        with zipfile.ZipFile(piege, "w") as z:
            z.writestr("manifeste.json", json.dumps(
                {"format": echange.FORMAT, "libelle": "piège"}))
            z.writestr("connaissances.json", json.dumps(doc))
            z.writestr("../../dehors.txt", "ne doit jamais être écrit")
        dd = instance.ouvrir("poste-d", racine)
        dit = echange.importer(dd, piege)
        verifie(len(dd.descripteur.d["recettes"]) == 1
                and len(dd.descripteur.d["notes"]) == 1
                and len(dd.descripteur.d["liens"]) == 5
                and "Écarté (4)" in dit[3] and "Purge" in dit[3]
                and not (racine.parent / "dehors.txt").exists()
                and not list(racine.rglob("dehors.txt")),
                f"recette d'écriture, note vide, lien et table illisibles "
                f"sont écartés ; rien n'est déplié sur le disque : {dit[3]}")
        (racine / "faux.zip").write_text("pas un zip", "utf-8")
        autre = racine / "autre.zip"
        with zipfile.ZipFile(autre, "w") as z:
            z.writestr("manifeste.json", json.dumps({"format": "autre/9"}))
            z.writestr("connaissances.json", "{}")
        for fichier in (racine / "faux.zip", autre, racine / "absent.zip"):
            try:
                echange.lire(fichier)
                refuse = False
            except echange.PaquetIllisible:
                refuse = True
            verifie(refuse, f"refusé : {fichier.name}")

        # ---- En ligne de commande -----------------------------------------
        r = ["--racine", str(racine)]
        verifie(echange.main(r + ["voir", str(paquet)]) == 0
                and echange.main(r + ["exporter", "poste-a", "-o",
                                      str(racine / "cli.zip")]) == 0
                and (racine / "cli.zip").is_file()
                and echange.main(r + ["importer", str(paquet), "poste-c",
                                      "--mode", "fusion"]) == 0
                and (racine / "poste-c" / "structure" / "AGENDA.md").is_file()
                and echange.main(r + ["exporter", "absente"]) == 1
                and echange.main(r + ["importer", str(racine / "faux.zip"),
                                      "poste-c"]) == 1,
                "exporter, voir, importer : aussi en ligne de commande")
    finally:
        shutil.rmtree(racine, ignore_errors=True)


def test_migration() -> None:
    print("migration : sessions/<nom>/ → instances/<instance>/sessions/<nom>/")
    racine = Path(tempfile.mkdtemp())
    try:
        anciennes, neuves = racine / "sessions", racine / "instances"
        for nom, serveur in (("a_vieille", "SRV-A"), ("b_suivante", "srv-a"),
                             ("c_autre", "")):
            copilot, v = FauxCopilot(delai=0.01), Validateur()
            s, agent, _ = _monter(anciennes, nom, copilot, v, auto=True)
            s.etat["connexion"] = {"serveur": serveur, "auth": "sql"}
            s.enregistrer()
            agent.demarrer()
            agent.attendre(60)
        (anciennes / "pas_une_session").mkdir()
        verifie(not list(anciennes.rglob("*.md")),
                "une session sans instance ne verse aucun fichier de structure")
        fait = instance.migrer(anciennes, neuves)
        verifie(len(fait) == 3 and instance.lister(neuves)
                == ["simulation", "srv-a"], f"trois sessions rangées : {fait}")
        inst = instance.ouvrir("SRV-A", neuves)
        verifie(inst.sessions() == ["b_suivante", "a_vieille"]
                and not (anciennes / "a_vieille").exists()
                and (anciennes / "pas_une_session").is_dir(),
                "les sessions sont déplacées, le reste n'est pas touché")
        d = inst.descripteur
        impl = [l for l in d.d["liens"] if l["type"] == "fk_implicite"][0]
        verifie(d.couverture()["tables_decrites"] == 6
                and impl["preuves"][0] == "a_vieille:E0009"
                and d.d["instance"]["releve"] == "a_vieille:E0001",
                "le descripteur de la 1re session devient la mémoire, ses "
                "preuves qualifiées")
        verifie(sorted(p.name for p in inst.dossier_structure.iterdir())
                == ["AGENDA.md", "REFERENTIEL.md", "_instance.md"]
                and "a_vieille:E0009" in (inst.dossier_structure
                                          / "AGENDA.md").read_text("utf-8"),
                "la mémoire migrée est aussitôt versée en fichiers de "
                "structure")
        verifie(not (inst.dossier_sessions / "a_vieille"
                     / "descripteur.json").exists()
                and all((inst.dossier_sessions / n
                         / "descripteur_avant_migration.json").is_file()
                        for n in ("a_vieille", "b_suivante")),
                "chaque original est gardé à côté de sa session, celui des "
                "suivantes sans être fondu")
        verifie([(x["nom"], x["etat"]) for x in d.d["sessions"]]
                == [("a_vieille", "terminee"), ("b_suivante", "terminee")],
                f"registre : {d.d['sessions']}")
        s = inst.session("a_vieille")
        verifie(s.partage and not s.neuve and s.etat["phase"] == ss.TERMINE
                and len(list(s.lire_journal())) > 20,
                "une session migrée se rouvre, journal compris")
        verifie(instance.migrer(anciennes, neuves) == []
                and instance.migrer(racine / "absent", neuves) == [],
                "migrer deux fois ne fait rien")
    finally:
        shutil.rmtree(racine, ignore_errors=True)


def _doc_uml() -> dict:
    def col(pos, genre, nullable=False):
        return {"position": pos, "type": genre, "nullable": nullable}

    def bout(base, schema, objet, *colonnes):
        return {"base": base, "schema": schema, "objet": objet,
                "colonnes": list(colonnes)}
    return {
        "instance": {"serveur": "SRV\\nord"},
        "bases": {
            "VENTES": {"schemas": {"dbo": {"tables": {
                "COMMANDE": {
                    "type": "table", "role": "transaction", "domaine": "Vente",
                    "description": 'Une "commande" client.',
                    "cle_primaire": ["cmd_id"],
                    "colonnes": {
                        "montant": col(3, "decimal(10,2)", True),
                        "cmd_id": col(1, "int"),
                        "client_id": col(2, "int", True),
                        "pays": col(4, "char(2)"), "region": col(5, "char(3)")}},
                "V_COMMANDE": {"type": "vue", "colonnes": {"cmd_id": col(1, "int")}},
                "ISOLEE": {"type": "table", "colonnes": {"x": col(1, "int")}},
            }}}},
            "TIERS": {"schemas": {"dbo": {"tables": {
                "CLIENT": {
                    "type": "table", "role": "référentiel", "domaine": "Tiers",
                    "cle_primaire": ["id"],
                    "colonnes": {"id": col(1, "int"),
                                 "nom": col(2, "nvarchar(80)")}},
                "ZONE": {"type": "table", "domaine": "Tiers",
                         "colonnes": {"code_pays": col(1, "char(2)"),
                                      "code_region": col(2, "char(3)")}},
            }}}}},
        "liens": [
            {"id": "L0001", "type": "fk_implicite", "inter_base": True,
             "cardinalite": "N:1", "confiance": "moyenne",
             "source": bout("ventes", "DBO", "commande", "client_id"),
             "cible": bout("TIERS", "dbo", "CLIENT", "id")},
            {"id": "L0002", "type": "fk_declaree", "cardinalite": "N:1",
             "source": bout("VENTES", "dbo", "COMMANDE", "pays", "region"),
             "cible": bout("TIERS", "dbo", "ZONE", "code_pays", "code_region")},
            {"id": "L0003", "type": "dependance",
             "source": bout("VENTES", "dbo", "V_COMMANDE"),
             "cible": bout("VENTES", "dbo", "COMMANDE")},
            {"id": "L0004", "type": "dependance",
             "source": bout("VENTES", "dbo", "p_calcul"),
             "cible": bout("VENTES", "dbo", "COMMANDE")},
            {"id": "L0005", "type": "synonyme",
             "source": bout("VENTES", "dbo", "S_CLIENT"),
             "cible": bout("TIERS", "dbo", "CLIENT")},
            {"id": "L0006", "type": "flux", "confiance": "forte",
             "source": bout("VENTES", "dbo", "COMMANDE"),
             "cible": bout("COMPTA", "dbo", "ECRITURE; <x>")},
            {"id": "L0007", "type": "homologue",
             "source": bout("TIERS", "dbo", "CLIENT", "nom"),
             "cible": bout("TIERS", "dbo", "ZONE", "code_pays")},
        ]}


def test_uml() -> None:
    print("diagramme de classes UML")
    from inspectdb import uml
    doc = _doc_uml()
    classes, liens = uml.modele(doc)
    noms = {c.nom: c for c in classes}
    verifie(len(classes) == 6 and len(liens) == 5,
            f"6 classes (dont la table hors périmètre), 5 associations : "
            f"{len(classes)}/{len(liens)}")
    verifie(noms["ECRITURE; <x>"].externe == "hors périmètre"
            and not noms["ECRITURE; <x>"].attributs,
            "une cible inconnue est dessinée vide, « hors périmètre »")
    verifie("p_calcul" not in noms and "S_CLIENT" not in noms,
            "ni procédure ni synonyme ne deviennent des classes")
    cmd = noms["COMMANDE"]
    verifie(cmd.attributs == ["cmd_id : int «PK»",
                              "client_id : int «FK» [0..1]",
                              "montant : decimal(10,2) [0..1]",
                              "pays : char(2) «FK»", "region : char(3) «FK»"],
            f"attributs dans l'ordre, clés marquées : {cmd.attributs}")
    par_id = {a.lien["id"]: a for a in liens}
    verifie((par_id["L0001"].mult_source, par_id["L0001"].mult_cible)
            == ("*", "0..1") and par_id["L0001"].inter_base
            and par_id["L0001"].source is cmd,
            "FK facultative : * vers 0..1, résolue sans égard à la casse")
    verifie(par_id["L0002"].mult_cible == "1" and par_id["L0002"].etiquette
            == "pays, region → code_pays, code_region",
            f"FK composée : {par_id['L0002'].etiquette}")
    verifie("«implicite» confiance moyenne" in par_id["L0001"].etiquette,
            "le lien implicite dit sa confiance")

    p = uml.plantuml(classes, liens, "SRV\\nord — test", descriptions=True)
    verifie(p.startswith("@startuml") and p.rstrip().endswith("@enduml"),
            "PlantUML : bornes")
    verifie("title SRV<U+005C>nord" in p, "PlantUML : pas de « \\n » parasite")
    verifie(p.count('package "dbo" as S') == 3 and 'package "VENTES" '
            '<<Database>>' in p, "PlantUML : un paquet par base et par schéma")
    verifie("{field} montant : decimal(10,2) [0..1]" in p,
            "PlantUML : {field} protège les parenthèses")
    verifie(f'{cmd.ident} "*" .[{uml.ROUGE}].> "0..1" {noms["CLIENT"].ident}'
            in p, "PlantUML : lien implicite inter-base, pointillé rouge")
    verifie(f'{cmd.ident} "*" -[{uml.ROUGE}]-> "1" {noms["ZONE"].ident}' in p,
            "PlantUML : FK déclarée, trait plein")
    verifie(f"note top of {cmd.ident} : Une 'commande' client." in p,
            "PlantUML : description en note, guillemets neutralisés")
    verifie(f'{noms["CLIENT"].ident} .. {noms["ZONE"].ident} : nom → '
            'code_pays «homologue»' in p, "PlantUML : homologue sans flèche")

    m = uml.mermaid(classes, liens, "SRV\\nord — l'essai")
    verifie("title: 'SRV\\nord — l''essai'" in m and "classDiagram" in m,
            "Mermaid : titre YAML sûr")
    verifie("montant : decimal[10,2] [0..1]" in m and "(" not in
            m.split("classDiagram")[1],
            "Mermaid : aucune parenthèse (elle ferait une méthode)")
    verifie("<<hors_périmètre>>" in m and '["ECRITURE; <x>"]' in m,
            "Mermaid : stéréotype sans espace")
    relations = [l for l in m.splitlines() if "-->" in l or "..>" in l]
    verifie(len(relations) == 4 and not any(
        c in l.split(" : ", 1)[-1] for l in relations for c in '<>;"'),
        f"Mermaid : étiquettes sans < > ; : {relations}")
    verifie(len({l.split()[1] for l in m.splitlines()
                 if l.startswith("namespace ")}) == 3,
            "Mermaid : espaces de noms uniques")

    # Filtres : les liens qui sortent de la sélection restent visibles.
    cl, li = uml.modele(doc, bases=["tiers"])
    verifie({c.nom: c.externe for c in cl} == {
        "CLIENT": "", "ZONE": "", "COMMANDE": "externe"} and len(li) == 3,
        f"filtre par base : {[(c.nom, c.externe) for c in cl]}")
    cl, li = uml.modele(doc, domaine="vente", colonnes="cles")
    verifie([c.nom for c in cl if not c.externe] == ["COMMANDE"]
            and "montant : decimal(10,2) [0..1]" not in
            cl[[c.nom for c in cl].index("COMMANDE")].attributs,
            "filtre par domaine, colonnes réduites aux clés")
    cl, li = uml.modele(doc, liees=True, dependances=False)
    verifie("ISOLEE" not in {c.nom for c in cl}
            and "V_COMMANDE" not in {c.nom for c in cl},
            "tables liées seulement, sans les dépendances")
    verifie(uml.groupes(doc, "base") == ["TIERS", "VENTES"]
            and uml.groupes(doc, "domaine") == ["Tiers", "Vente"], "groupes")

    dossier = Path(tempfile.mkdtemp())
    try:
        faits = uml.ecrire(doc, dossier / "d.puml", "base")
        verifie([f[0].name for f in faits] == ["d_TIERS.puml", "d_VENTES.puml"]
                and all(f[0].is_file() for f in faits), "découpage par base")
        faits = uml.ecrire(doc, dossier / "d.html", colonnes="aucune")
        page = faits[0][0].read_text("utf-8")
        verifie('<pre class="mermaid">' in page and "ECRITURE; &lt;x&gt;"
                in page and "<x>" not in page,
                "page HTML : le diagramme y est échappé")
        verifie(uml.main([str(dossier / "absent.json")]) == 1,
                "ligne de commande : fichier absent, code 1")
        (dossier / "desc.json").write_text(json.dumps(doc), "utf-8")
        verifie(uml.main([str(dossier / "desc.json"), "--base", "VENTES",
                          "--colonnes", "cles", "-o",
                          str(dossier / "v.md")]) == 0
                and "```mermaid" in (dossier / "v.md").read_text("utf-8"),
                "ligne de commande : Markdown")
        try:
            uml.ecrire(doc, dossier / "d.png")
            verifie(False, "extension inconnue refusée")
        except ValueError:
            verifie(True, "extension inconnue refusée")
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


class _FauxCurseur:
    """Ce que `Executeur.verser` attend de pyodbc, sans pyodbc."""

    def __init__(self, lignes, panne_a=None):
        self.lignes, self.panne_a = list(lignes), panne_a
        self.description, self.rendues, self.ordres = None, 0, []

    def execute(self, sql, *params):
        self.ordres.append(sql)
        if not sql.startswith("USE "):
            self.description = [("id",), ("nom",), ("id",)]

    def fetchmany(self, n):
        if self.panne_a is not None and self.rendues >= self.panne_a:
            raise RuntimeError("lien coupé")
        lot = self.lignes[self.rendues:self.rendues + n]
        self.rendues += len(lot)
        return lot

    def close(self):
        pass


class _FausseConnexion:
    def __init__(self, curseur):
        self.curseur, self.annulations = curseur, 0

    def cursor(self):
        return self.curseur

    def rollback(self):
        self.annulations += 1


def test_extraction() -> None:
    print("extraction CSV")
    import datetime
    import decimal
    from inspectdb import extraction
    v = extraction.valeur_csv
    verifie([v(None), v(True), v(False), v(12), v("a;b"),
             v(decimal.Decimal("1234.50")), v(b"\x01\xff" * 20)[:8],
             v(datetime.datetime(2026, 12, 16, 9, 5)),
             v(datetime.date(2026, 1, 2))]
            == ["", "1", "0", "12", "a;b", "1234.50", "0x01ff01",
                "2026-12-16 09:05:00", "2026-01-02"],
            "valeurs écrites sans perte")
    verifie(len(v(b"\x01" * 40)) == 82, "un binaire n'est pas tronqué")

    dossier = Path(tempfile.mkdtemp())
    try:
        # Le moteur : lots, plafond, interruption, panne en cours de route.
        lignes = [(i, f"n{i}", None) for i in range(25)]
        ex = sqlserver.Executeur(sqlserver.Parametres(serveur="x"))
        verifie(ex.verser("SELECT 1", "", [], lambda c, l: None).erreur,
                "verser sans connexion : une erreur, pas une exception")
        recu: list = []
        cur = _FauxCurseur(lignes)
        ex._conn = _FausseConnexion(cur)
        res = ex.verser("SELECT 1", "B", [], lambda c, l: recu.append((c, l)),
                        lot=10)
        verifie(res.nombre == 25 and not res.tronque and not res.erreur
                and [len(l) for _, l in recu] == [0, 10, 10, 5],
                f"tout est versé, par lots : {[len(l) for _, l in recu]}")
        verifie(recu[0][0] == ["id", "nom", "id_2"], "colonnes dédoublonnées")
        verifie(cur.ordres[0] == "USE [B]" and cur.ordres[-1] == "USE master"
                and ex._conn.annulations >= 1,
                "base choisie, transaction annulée, retour à master")
        ex._conn = _FausseConnexion(_FauxCurseur(lignes))
        res = ex.verser("SELECT 1", "", [], lambda c, l: None, max_lignes=12,
                        lot=10)
        verifie(res.nombre == 12 and res.tronque, "plafond : coupé, et dit")
        coupe = threading.Event()
        ex._conn = _FausseConnexion(_FauxCurseur(lignes))
        res = ex.verser("SELECT 1", "", [],
                        lambda c, l: coupe.set() if l else None, lot=10,
                        coupe=coupe)
        verifie(res.nombre == 10 and "interrompue" in res.erreur,
                "interruption entre deux lots")

        # Vers un fichier.
        cible = dossier / "e.csv"
        ex._conn = _FausseConnexion(_FauxCurseur(
            [(1, "Zoé; l'été", None), (2, 'dit "oui"', decimal.Decimal("3.10"))]))
        vus: list = []
        res = extraction.vers_csv(ex, "SELECT id, nom FROM dbo.T;", "B", [],
                                  cible, ["b"], progres=vus.append)
        brut = cible.read_bytes()
        verifie(res.nombre == 2 and vus == [2] and brut.startswith(
            b"\xef\xbb\xbf"), "CSV écrit, avec BOM pour Excel")
        verifie(brut.decode("utf-8-sig") == 'id;nom;id_2\r\n1;"Zoé; l\'été";'
                '\r\n2;"dit ""oui""";3.10\r\n',
                f"séparateur « ; », guillemets doublés : {brut!r}")
        ex._conn = _FausseConnexion(_FauxCurseur(lignes, panne_a=10))
        res = extraction.vers_csv(ex, "SELECT 1", "", [], dossier / "p.csv")
        verifie("lien coupé" in res.erreur and not (dossier / "p.csv").exists()
                and not list(dossier.glob("*.tmp")),
                "une panne ne laisse AUCUN fichier incomplet")
        for sql, base, attendu in (
                ("DELETE FROM t", "B", "garde"),
                ("SELECT 1; DROP TABLE t", "B", "garde"),
                ("SELECT 1", "AILLEURS", "périmètre")):
            ex._conn = _FausseConnexion(_FauxCurseur(lignes))
            res = extraction.vers_csv(ex, sql, base, [], dossier / "r.csv",
                                      ["B"])
            verifie(attendu in res.erreur and not ex._conn.curseur.ordres
                    and not (dossier / "r.csv").exists(),
                    f"refus avant toute exécution ({attendu}) : {sql}")
        n = extraction.ecrire_csv(dossier / "a.csv", ["a", "b"],
                                  [[1, None], ["x", True]])
        verifie(n == 2 and (dossier / "a.csv").read_text("utf-8-sig")
                == "a;b\n1;\nx;1\n", "lignes en mémoire → CSV")

        # Les requêtes d'une session, relues dans son journal.
        copilot, val = FauxCopilot(delai=0.01), Validateur()
        s, agent, ev = _monter(dossier, "extraction", copilot, val, auto=True)
        agent.demarrer()
        agent.attendre(60)
        liste = extraction.requetes(s)
        verifie(len(liste) == 10 and liste[0]["id"] > liste[-1]["id"]
                and all(r["sql"] and r["lignes"] is not None for r in liste),
                f"10 requêtes exécutées, la plus récente d'abord : {len(liste)}")
        libre = [r for r in liste if r["nature"] == "sql"]
        verifie(len(libre) == 1 and libre[0]["base"] == "AGENDA"
                and "taux de correspondance" in libre[0]["motif"],
                "la requête libre porte sa base et son motif")
        res = extraction.vers_csv(FauxExecuteur(), libre[0]["sql"], "AGENDA",
                                  libre[0]["params"], dossier / "s.csv",
                                  s.etat["perimetre"])
        verifie(res.nombre == 1 and (dossier / "s.csv").read_text(
            "utf-8-sig").splitlines() == [
                "rendez_vous;uf_distinctes;uf_reconnues", "10000;212;209"],
            "une requête de la session, rejouée vers un CSV")
        verifie(sum(r["nature"] == "catalogue" for r in liste) == 9,
                "les relevés de catalogue y sont aussi")
        sql, params = sqlserver.requete_catalogue(
            "colonnes", {"schema": "dbo", "table": "RDV%"})
        plein = sqlserver.texte_avec_parametres(sql, params)
        verifie(params and "?" not in plein and not extraction.controler(
            plein, "AGENDA", s.etat["perimetre"])[1],
            "un relevé filtré se rejoue, paramètres écrits en clair")
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


if __name__ == "__main__":
    for t in (test_garde, test_catalogue, test_protocole, test_descripteur,
              test_boucle, test_refus_et_garde, test_reprise, test_relance,
              test_injection, test_dispense, test_memoire, test_cadre,
              test_prompt, test_coffre, test_echange, test_migration, test_uml,
              test_extraction):
        t()
    print(f"\n{NB - len(ECHECS)}/{NB} critères verts")
    if ECHECS:
        print("ROUGES :\n  - " + "\n  - ".join(ECHECS))
    sys.exit(1 if ECHECS else 0)
