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
"""La fenêtre, éprouvée de bout en bout en simulation (fenêtre masquée).

    venv\\Scripts\\python.exe tests\\test_ui.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
import zipfile
from pathlib import Path
from tkinter import ttk

from pykeepass import PyKeePass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inspectdb import coffre as coffres                        # noqa: E402
from inspectdb import instance as instances                    # noqa: E402
from inspectdb import protocole                                # noqa: E402
from inspectdb import session as ss                            # noqa: E402
from inspectdb import sqlserver                                # noqa: E402
from inspectdb import ui as fenetre                            # noqa: E402
from inspectdb.simulation import FauxExecuteur                 # noqa: E402
from inspectdb.ui import App                                   # noqa: E402
from inspectdb.ui_comptes import LEURRE                        # noqa: E402

ECHECS: list[str] = []
NB = 0


def verifie(condition, quoi: str) -> None:
    global NB
    NB += 1
    if not condition:
        ECHECS.append(quoi)
        print(f"  ✗ {quoi}")


def tourner(app: App, jusqua, delai: float = 90.0, a_chaque=lambda: None):
    fin = time.monotonic() + delai
    while time.monotonic() < fin:
        app.update()
        a_chaque()
        if jusqua():
            return True
        time.sleep(0.02)
    return False


def a_l_ecran(w) -> str:
    """Tout ce qu'un widget et ses descendants donnent à lire."""
    morceaux = []
    for option in ("text", "values"):
        try:
            morceaux.append(str(w.cget(option)))
        except tk.TclError:
            pass
    if isinstance(w, tk.Text):
        morceaux.append(w.get("1.0", "end"))
    elif isinstance(w, (tk.Entry, ttk.Entry)):       # … dont les listes
        morceaux.append(w.get())
    elif isinstance(w, ttk.Treeview):
        def lignes(parent=""):
            for i in w.get_children(parent):
                morceaux.append(f"{w.item(i, 'text')} {w.item(i, 'values')}")
                lignes(i)
        lignes()
    return "\n".join(morceaux + [a_l_ecran(x) for x in w.winfo_children()])


def sur_le_disque(dossier: Path) -> str:
    """Tout ce qu'un dossier contient, noms et contenus, d'un seul tenant."""
    return "\n".join(
        str(p.relative_to(dossier)) + "\n"
        + p.read_bytes().decode("utf-8", "replace")
        for p in sorted(dossier.rglob("*")) if p.is_file())


def main() -> None:
    dossier = Path(tempfile.mkdtemp())
    annexe = Path(tempfile.mkdtemp())       # paquets et coffre du banc
    retablir = []
    app = App(simulation=True, racine=dossier, silencieux=True)
    app.withdraw()
    try:
        print("démarrage et validations")
        app.v_session.set("essai ui")
        verifie(app._perimetre() == ["AGENDA", "REFERENTIEL"],
                "périmètre de simulation coché")
        app.t_contexte.insert("1.0", "Contexte de banc.")
        # Le banc exerce le panneau de validation des REQUÊTES : il coupe les
        # dispenses (catalogue, agrégats), actives par défaut.
        verifie(app.v_reglages["auto_catalogue"].get()
                and app.v_reglages["auto_agregats"].get(),
                "les dispenses sont cochées par défaut")
        app.v_reglages["auto_catalogue"].set(False)
        app.v_reglages["auto_agregats"].set(False)
        app._demarrer()
        verifie(app.agent is not None and app.agent.en_marche,
                "l'agent tourne")

        vues: list[dict] = []
        etat = {"refuse": False, "masque": False, "injecte": False,
                "corrige": False}

        def humain():
            if not app._validation:
                return
            demande = app._validation[0]
            if not vues or vues[-1] is not demande:
                vues.append(demande)
            if demande["genre"] == "requete":
                if demande["id"] == "E0008" and not etat["refuse"]:
                    etat["refuse"] = True
                    app.v_refus.set("pas tout de suite")
                    app._refuser()
                    return
                if demande["modifiable"] and not etat["corrige"]:
                    # Une correction fautive est arrêtée par la garde…
                    etat["corrige"] = True
                    bon = app.t_sql.get("1.0", "end").strip()
                    app.t_sql.delete("1.0", "end")
                    app.t_sql.insert("1.0", "DROP TABLE x")
                    app._approuver()
                    verifie(app._validation is not None and "garde" in
                            app.l_v_alerte.cget("text"),
                            "une correction dangereuse ne passe pas la garde")
                    # … une correction saine passe.
                    app.t_sql.delete("1.0", "end")
                    app.t_sql.insert("1.0", bon + " -- revue")
                    app._approuver()
                    return
                if not etat["injecte"] and demande["id"] == "E0004":
                    etat["injecte"] = True
                    app.t_injection.insert("1.0", "Sois bref.")
                    app._injecter()
            else:
                if demande["id"] == "E0002" and not etat["masque"]:
                    etat["masque"] = True
                    i = list(demande["colonnes"]).index("description")
                    app.l_masques.selection_set(i)
                    app._apercu()
                    apercu = app.t_apercu.get("1.0", "end")
                    verifie("Agendas des praticiens" not in apercu
                            and "AGENDA" in apercu,
                            "l'aperçu reflète le masque avant l'envoi")
                    verifie(len(app.a_grille.get_children()) == 4,
                            "la grille montre les lignes du résultat")
                    app._ecrire_csv_affiche(demande, dossier / "affiche.csv")
                    csv_ = (dossier / "affiche.csv").read_text("utf-8-sig")
                    verifie(len(csv_.splitlines()) == 5
                            and "Agendas des praticiens" in csv_
                            and "4 ligne(s) écrite(s)" in
                            app.l_v_alerte.cget("text"),
                            "les lignes affichées s'enregistrent en CSV, "
                            "sans masque")
            app._approuver()

        fini = tourner(app, lambda: not app.agent.en_marche, 120, humain)
        verifie(fini, "la boucle va au bout")
        tourner(app, lambda: app._etat == "termine", 5)
        verifie(app._etat == "termine", f"état final : {app._etat}")
        s = app.session
        verifie(s.etat["phase"] == ss.TERMINE, "session terminée")
        genres = {(d["genre"]) for d in vues}
        verifie(genres == {"requete", "resultat"},
                "les deux validations sont passées par le panneau")
        fil = app.t_fil.get("1.0", "end")
        for attendu in ("→ Copilot", "Copilot en", "requête approuvée",
                        "refusée par le validateur : pas tout de suite",
                        "résultat transmis — masquées : description",
                        "consigne injectée", "Sois bref.",
                        "(corrigée)", "analyse terminée"):
            verifie(attendu in fil, f"le fil des échanges porte « {attendu} »")
        envois = [e["texte"] for e in s.lire_journal() if e["type"] == "envoi"]
        verifie(any("CONSIGNE DE MA PART" in t and "Sois bref." in t
                    for t in envois), "la consigne injectée est partie")
        verifie(any("requête CORRIGÉE par le validateur" in t for t in envois),
                "Copilot est prévenu de la correction")
        verifie("Contexte de banc." in envois[0], "le contexte métier part")
        verifie(not s.injections(), "plus rien en attente")

        print("descripteur et relance")
        app.onglets.select(app.o_descripteur)
        app._rafraichir_descripteur(True)
        arbre = list(app._tous(app.a_desc))
        verifie("t|AGENDA|agenda|RENDEZVOUS" in arbre and "inter" in arbre,
                "l'arbre du descripteur est peuplé")
        app.a_desc.selection_set("t|AGENDA|agenda|RENDEZVOUS")
        app._detail()
        detail = app.t_detail.get("1.0", "end")
        verifie("uf_code" in detail and "INTER-BASE" in detail,
                "la fiche d'une table montre colonnes et lien inter-base")
        for iid in ("b|AGENDA", "s|AGENDA|agenda", "liens", "inter",
                    "synthese"):
            app.a_desc.selection_set(iid)
            app._detail()
            verifie("indisponible" not in app.t_detail.get("1.0", "end"),
                    f"détail de « {iid} »")
        faits = app._ecrire_uml(dossier / "essai.html", {"colonnes": "cles"})
        verifie(faits and faits[0][1] == 6 and faits[0][2] == 5
                and "classDiagram" in (dossier / "essai.html").read_text(
                    "utf-8"), f"export UML depuis l'interface : {faits}")
        app._dialogue_uml()
        fenetres = [w for w in app.winfo_children()
                    if isinstance(w, tk.Toplevel)]
        verifie(len(fenetres) == 1, "le dialogue UML s'ouvre")
        for w in fenetres:
            w.destroy()

        print("extraction CSV")
        app._dialogue_extraction("E0011")
        f = app._f_extraction
        from tkinter import ttk

        def dedans(w):
            for enfant in w.winfo_children():
                yield enfant
                yield from dedans(enfant)
        arbre = next(w for w in dedans(f) if isinstance(w, ttk.Treeview))
        texte = next(w for w in dedans(f) if isinstance(w, tk.Text))
        verifie(len(arbre.get_children()) == 9
                and arbre.selection() == ("E0011",)
                and "COUNT(DISTINCT rv.uf_code)" in texte.get("1.0", "end"),
                f"le dialogue liste les requêtes exécutées et montre la "
                f"présélection : {len(arbre.get_children())}")
        app._dialogue_extraction()
        verifie(len([w for w in app.winfo_children()
                     if isinstance(w, tk.Toplevel)]) == 1,
                "un seul dialogue d'extraction à la fois")
        f.destroy()
        import threading
        from inspectdb import extraction
        r = next(x for x in extraction.requetes(s) if x["id"] == "E0011")
        boite = app._extraire(r["sql"], r["base"], dossier / "tout.csv", 0, 30,
                              app._parametres(), threading.Event())
        fin = []

        def lire():
            while not boite.empty():
                quoi, valeur = boite.get()
                if quoi == "fin":
                    fin.append(valeur)
        tourner(app, lambda: bool(fin), 20, lire)
        verifie(fin and fin[0].nombre == 1 and not fin[0].erreur
                and (dossier / "tout.csv").read_text("utf-8-sig").splitlines()
                [1] == "10000;212;209", f"extraction vers un CSV : {fin}")
        app._extraction_finie(fin[0], r["sql"], r["base"],
                              dossier / "tout.csv", "E0011")
        fil = app.t_fil.get("1.0", "end")
        verifie("extraction de E0011 : 1 ligne(s)" in fil
                and "extraction de E0002 : 4 ligne(s)" in fil,
                "les extractions sont tracées dans le fil")
        traces = [e for e in s.lire_journal() if e["type"] == "extraction"]
        admis = {"n", "t", "type", "etape", "source", "base", "sql", "fichier",
                 "lignes", "tronque", "duree_s", "erreur"}
        verifie(len(traces) == 2 and traces[1]["sql"] and "tout.csv" in
                traces[1]["fichier"] and all(
                    set(e) <= admis and isinstance(e["lignes"], int)
                    for e in traces)
                and "Agendas des praticiens" not in str(traces),
                f"le journal garde la requête et le fichier, pas les lignes : "
                f"{[sorted(e) for e in traces]}")
        app._demarrer()
        verifie(not app.agent.en_marche and "terminée" in
                app.l_etat.cget("text"),
                "une analyse terminée ne redémarre pas sans consigne")

        print("mémoire d'instance : une 2e session, avec une directive")
        inst = app.instance
        racine_inst = dossier / "simulation"
        verifie(inst is not None and inst.nom == "simulation"
                and (racine_inst / "descripteur.json").is_file()
                and (racine_inst / "sessions" / "essai_ui"
                     / "etat.json").is_file()
                and not (racine_inst / "sessions" / "essai_ui"
                         / "descripteur.json").exists(),
                "la session vit sous son instance, qui porte la mémoire")
        verifie(inst.contexte == "Contexte de banc.",
                "le contexte est gardé avec l'instance")
        memo = app.l_memoire.cget("text")
        verifie("« simulation »" in memo and "1 session(s)" in memo
                and "6/6 table(s) décrite(s)" in memo, f"mémoire : {memo}")
        app._nouvelle_session()
        nom2 = app.v_session.get()
        verifie(nom2 and nom2 != "essai ui" and app.session is None
                and not app.t_fil.get("1.0", "end").strip()
                and not app.t_directive.get("1.0", "end").strip(),
                "✚ prépare une session neuve")
        directive = ("Extrais la liste des UF avec leur centre de "
                     "responsabilité.")
        app.t_directive.insert("1.0", directive)
        app.v_reglages["auto_catalogue"].set(True)
        app.v_reglages["auto_agregats"].set(True)
        app._demarrer()
        verifie(app.agent.en_marche and app.session.nom == nom2,
                "la 2e session démarre")

        def approuver():
            if app._validation:
                app._approuver()
        tourner(app, lambda: not app.agent.en_marche, 60, approuver)
        tourner(app, lambda: app._etat == "termine", 5)
        s2 = app.session
        verifie(s2.etat["phase"] == ss.TERMINE
                and s2.etat["directive"] == directive
                and s2.etat["compte_rendu"].startswith("La liste se tire"),
                f"elle va au bout de sa directive : {s2.etat['phase']}")
        tete = [e["texte"] for e in s2.lire_journal()
                if e["type"] == "envoi"][0]
        verifie("Sessions précédentes (1)" in tete
                and "Mémoire : VIDE" not in tete
                and "Contexte de banc." in tete
                and tete.endswith(directive + "\n\nCommence."),
                "elle part de la mémoire laissée par la 1re, directive en "
                "clôture")
        fil = app.t_fil.get("1.0", "end")
        verifie("COMPTE RENDU DE COPILOT" in fil and "recette R0001" in fil
                and "lecture de la mémoire (table)" in fil,
                "le compte rendu clôt le fil des échanges")
        verifie(len(list((racine_inst / "sauvegardes").glob("*.json"))) == 1,
                "la mémoire a été sauvegardée avant d'être retouchée")
        d = inst.descripteur
        verifie(len(d.d["notes"]) == 1 and len(d.d["recettes"]) == 1
                and [x["nom"] for x in d.d["sessions"]] == ["essai_ui", nom2]
                and "1 note(s) · 1 recette(s)" in app.l_memoire.cget("text")
                and "2 session(s)" in app.l_memoire.cget("text"),
                "note, recette et session sont dans la mémoire de l'instance")
        app.onglets.select(app.o_descripteur)
        app._rafraichir_descripteur(True)
        arbre = set(app._tous(app.a_desc))
        verifie({"n|N0001", "r|R0001", "x|essai_ui", f"x|{nom2}",
                 "t|AGENDA|agenda|RENDEZVOUS"} <= arbre,
                "l'arbre montre notes, recettes et sessions")
        for iid, attendu in (("notes", "Rattachement des UF"),
                             ("recettes", "R0001"), ("sessions", "« Extrais"),
                             ("n|N0001", "REFERENTIEL.dbo.CR"),
                             ("r|R0001", "LEFT JOIN dbo.CR"),
                             (f"x|{nom2}", "COMPTE RENDU")):
            app.a_desc.selection_set(iid)
            app._detail()
            verifie(attendu in app.t_detail.get("1.0", "end"),
                    f"détail de « {iid} »")
        app._dialogue_extraction()
        f = app._f_extraction
        arbre = next(w for w in dedans(f) if isinstance(w, ttk.Treeview))
        texte = next(w for w in dedans(f) if isinstance(w, tk.Text))
        verifie(arbre.get_children()[0] == "R0001"
                and arbre.selection() == ("R0001",)
                and "à éprouver" in arbre.item("R0001", "values")
                and "LEFT JOIN dbo.CR" in texte.get("1.0", "end"),
                "la recette vient en tête du dialogue d'extraction")
        f.destroy()
        r = d.d["recettes"][0]
        boite = app._extraire(r["requete"], r["base"], dossier / "uf.csv", 0,
                              30, app._parametres(), threading.Event())
        fin.clear()
        tourner(app, lambda: bool(fin), 20, lire)
        app._extraction_finie(fin[0], r["requete"], r["base"],
                              dossier / "uf.csv", "R0001")
        verifie(fin and not fin[0].erreur and r["eprouvee"]
                and "extraction de R0001" in app.t_fil.get("1.0", "end"),
                "extraire une recette l'éprouve")

        # Changer la directive d'une session close la rouvre : la nouvelle
        # part comme une consigne, qui prime.
        app.t_directive.delete("1.0", "end")
        app.t_directive.insert("1.0", "Même liste, triée par CR.")
        app._demarrer()
        verifie(app.agent.en_marche and any(
            "MA DIRECTIVE CHANGE" in i["texte"]
            and "Même liste, triée par CR." in i["texte"]
            for i in s2.injections()),
            "une directive retouchée rouvre la session")
        tourner(app, lambda: not app.agent.en_marche, 60, approuver)
        verifie(s2.etat["phase"] == ss.TERMINE and not s2.injections()
                and d.d["sessions"][1]["directive"]
                == "Même liste, triée par CR."
                and len(d.d["recettes"]) == 1 and len(d.d["notes"]) == 1
                and d.d["recettes"][0]["eprouvee"],
                "elle se referme ; la mémoire se met à jour sans doublon")

        print("rechargement d'une session existante")
        app.destroy()
        app = App(simulation=True, racine=dossier, silencieux=True)
        app.withdraw()
        verifie("essai_ui" in app.c_session.cget("values")
                and nom2 in app.c_session.cget("values"),
                "les sessions de l'instance sont proposées à la reprise")
        verifie("2 session(s)" in app.l_memoire.cget("text")
                and app.t_contexte.get("1.0", "end").strip()
                == "Contexte de banc.",
                "la mémoire et le contexte de l'instance sont là d'emblée")
        app.onglets.select(app.o_descripteur)
        app._rafraichir_descripteur(True)
        verifie("r|R0001" in set(app._tous(app.a_desc)),
                "la mémoire se consulte sans ouvrir de session")
        st = app.instance.dossier_structure
        verifie(sorted(p.name for p in st.iterdir())
                == ["AGENDA.md", "REFERENTIEL.md", "_instance.md"]
                and "### R0001" in (st / "_instance.md").read_text("utf-8"),
                "la structure a été versée en fichiers, base par base")
        shutil.rmtree(st)
        app._ouvrir_structure()
        verifie((st / "AGENDA.md").is_file()
                and "structure versée dans" in app.l_etat.cget("text"),
                "« Fichiers de structure » les refait s'ils manquent")
        app.v_session.set(nom2)
        app._charger_session()
        verifie(app.t_directive.get("1.0", "end").strip()
                == "Même liste, triée par CR.",
                "la directive d'une session relue est rendue")
        app.v_session.set("essai_ui")
        app._charger_session()
        verifie(not app.t_directive.get("1.0", "end").strip(),
                "une exploration n'a pas de directive")
        verifie("REPRISE" in app.l_session.cget("text")
                and "TERMINÉE" in app.l_session.cget("text"),
                "la session relue dit où elle en est")
        verifie("analyse terminée" in app.t_fil.get("1.0", "end"),
                "le fil des échanges est rejoué depuis le journal")
        verifie(app.t_contexte.get("1.0", "end").strip() ==
                "Contexte de banc.", "le contexte est relu")
        app.t_injection.insert("1.0", "Regarde encore CR.")
        app._injecter()
        verifie(len(app.session.injections()) == 1
                and "à la reprise" in app.l_injection.cget("text"),
                "une consigne s'injecte hors marche, et le dit")
        app._demarrer()
        verifie(app.agent is not None and app.agent.en_marche,
                "la consigne rouvre l'analyse")
        tourner(app, lambda: not app.agent.en_marche, 60,
                lambda: app._validation and app._approuver())
        verifie(app.session.etat["phase"] == ss.TERMINE
                and not app.session.injections(), "et elle se referme")

        print("hors simulation : les bases viennent de la mémoire")
        app.destroy()
        # Rien n'est connecté ici : on ne fait que désigner une instance.
        app = App(simulation=False, racine=dossier, silencieux=True)
        app.withdraw()
        app.v_serveur.set("serveur.inconnu.exemple")
        app._instance_change()
        verifie(app.instance is None and not app._bases
                and "pas encore de mémoire" in app.l_memoire.cget("text")
                and not (dossier / "serveur.inconnu.exemple").exists(),
                "un serveur jamais vu : pas de mémoire, et rien sur le disque")
        app._ouvrir_structure()
        verifie("rien n'a encore été versé" in app.l_etat.cget("text")
                and not (dossier / "serveur.inconnu.exemple").exists(),
                "sans mémoire, pas de fichiers de structure à ouvrir")
        app.v_serveur.set("Simulation")
        app._instance_change()
        verifie(app.instance is not None
                and app._perimetre() == ["AGENDA", "REFERENTIEL"]
                and {"master", "msdb"} <= set(app._bases)
                and "tirée de la mémoire" in app.l_perimetre.cget("text")
                and "essai_ui" in app.c_session.cget("values"),
                f"un serveur connu : ses bases et son dernier périmètre "
                f"reviennent ({app._perimetre()})")

        print("les connaissances en paquet : export, import")
        paquet = annexe / "paquets" / "simulation.zip"
        manifeste = app._ecrire_paquet(paquet)
        verifie(manifeste is not None and paquet.is_file()
                and manifeste["contenu"]["bases_explorees"] == 2
                and manifeste["contenu"]["recettes"] == 1
                and "connaissances exportées" in app.l_etat.cget("text"),
                f"la mémoire de l'instance s'exporte en paquet ({manifeste})")
        adresse = "tcp:SRV-Banc.exemple.fr,1433"
        banc = dossier / instances.nom_instance(adresse)
        app.v_serveur.set(adresse)
        app._instance_change()
        verifie(app.instance is None and not app._bases,
                "une instance jamais vue, pour recevoir le paquet")
        faux = annexe / "paquets" / "pas_un_paquet.zip"
        faux.write_text("rien d'un paquet", encoding="utf-8")
        verifie(app._importer_paquet(faux) is None
                and "Import des connaissances" in app.l_etat.cget("text")
                and not banc.exists(),
                "un fichier qui n'est pas un paquet : refusé, rien de créé")

        class EnMarche:
            en_marche = True
        app.agent = EnMarche()
        verifie(app._importer_paquet(paquet) is None
                and "attend la fin" in app.l_etat.cget("text")
                and not banc.exists(),
                "pas d'import pendant qu'une analyse écrit la mémoire")
        app.agent = None
        dit = app._importer_paquet(paquet)
        verifie(dit is not None and app.instance is not None
                and app.instance.dossier == banc
                and (banc / "descripteur.json").is_file()
                and (banc / "structure" / "AGENDA.md").is_file()
                and app.instance.contexte == "Contexte de banc.",
                "le paquet devient la mémoire de l'instance : structure "
                "versée, contexte repris")
        app.onglets.select(app.o_descripteur)
        verifie(app._perimetre() == ["AGENDA", "REFERENTIEL"]
                and "Mémoire de" in app.l_memoire.cget("text")
                and "r|R0001" in set(app._tous(app.a_desc))
                and "connaissances importées" in app.l_etat.cget("text"),
                "l'écran suit : bases, périmètre, recette, mémoire")
        app._bases["AGENDA"]["coche"] = False
        dit = app._importer_paquet(paquet, "fusion_paquet")
        verifie(dit is not None and app._perimetre() == ["REFERENTIEL"]
                and any((banc / "sauvegardes").iterdir())
                and any("Mémoire d'avant gardée" in ligne for ligne in dit),
                "un second import garde les coches en cours, et sauvegarde "
                "la mémoire d'avant")

        print("au coffre : les comptes d'accès se gèrent dans l'outil")
        app.destroy()
        poste = "POSTE-DE-BANC-0001"
        coffres.creer(annexe / "coffre", poste)
        fichier = annexe / "coffre" / coffres.NOM_COFFRE
        cle = annexe / "coffre" / coffres.NOM_CLE
        # Les garde-fous du banc : ni vraie connexion SQL, ni vrai Copilot.
        connectes: list = []
        lances: list = []

        class Espion(FauxExecuteur):
            def __init__(self, params, *_a, **_k):
                super().__init__()
                connectes.append(params)

        class FauxAgent:
            en_marche = en_pause = False

            def __init__(self, session, params, *_a, **_k):
                lances.append((session, params))

            def demarrer(self) -> None:
                pass

        retablir.append((sqlserver, "Executeur", sqlserver.Executeur))
        retablir.append((fenetre, "Agent", fenetre.Agent))
        sqlserver.Executeur, fenetre.Agent = Espion, FauxAgent
        secrets = ("srv-sim", "srv-banc", "srv-vierge", "lecteur_banc",
                   "s3cret", "n0uveau")

        def fuite(texte: str) -> list:
            return [s for s in secrets if s in texte.lower()]

        ferme = coffres.Coffre(fichier, cle)
        ferme.ouvrir("POSTE-D-UN-AUTRE-0009")
        app = App(simulation=False, racine=dossier, silencieux=True,
                  coffre=ferme)
        app.withdraw()
        verifie("Coffre fermé" in app.l_coffre.cget("text")
                and not app.c_base.cget("values")
                and str(app.b_lister.cget("state")) == "disabled",
                "un coffre fait pour un autre poste reste fermé : la fenêtre "
                "le dit, et ne propose rien")
        dlg = app._dialogue_comptes()
        verifie(dlg is not None and dlg.v_poste.get() == coffres.id_du_pc()
                and "Coffre fermé" in dlg.l_etat.cget("text")
                and dlg.enregistrer() is False and dlg.supprimer() is False,
                "la fenêtre des comptes montre alors l'identifiant du poste "
                "— à donner au collègue —, et n'enregistre rien")
        app.destroy()

        c = coffres.Coffre(fichier, cle)
        ouvert = c.ouvrir(poste)[0]
        app = App(simulation=False, racine=dossier, silencieux=True, coffre=c)
        app.withdraw()
        verifie(ouvert and app.au_coffre and not app.c_base.cget("values")
                and "aucun compte" in app.l_coffre.cget("text")
                and "Comptes…" in app.l_coffre.cget("text")
                and str(app.b_lister.cget("state")) == "disabled",
                "coffre neuf, vide : rien à proposer, et la marche à suivre")
        verifie(app._champs_sql == [] and app.e_util is None
                and app.e_mdp is None
                and str(app.c_base.cget("state")) == "readonly"
                and "Se connecter" in app.b_lister.cget("text"),
                "ni serveur, ni compte, ni mot de passe dans la fenêtre "
                "principale : une liste non modifiable et un bouton")
        app._demarrer()
        verifie(not lances and "Choisis une base" in app.l_etat.cget("text"),
                "sans compte au coffre, rien ne démarre")

        # Les comptes se créent, se modifient et se suppriment dans l'outil.
        dlg = app._dialogue_comptes()
        questions: list = []
        dlg.confirmer = lambda q: (questions.append(q), dlg.reponse)[1]
        verifie(dlg.v_poste.get() == coffres.id_du_pc()
                and not dlg.a_comptes.get_children()
                and "Nouveau compte" in dlg.l_cas.cget("text")
                and str(dlg.e_mdp.cget("show")) == "•",
                "la fenêtre des comptes : l'identifiant du poste, une liste "
                "vide, un mot de passe masqué")
        dlg.v_id.set("Simulation")
        dlg.v_url.set("tcp:SRV-Sim.exemple.fr,1433")
        dlg.v_login.set("lecteur_banc")
        verifie("CRÉATION" in dlg.l_cas.cget("text")
                and "obligatoire" in dlg.l_cas.cget("text")
                and dlg.enregistrer() is False
                and "obligatoire" in dlg.l_etat.cget("text")
                and not c.libelles() and not questions,
                "un identifiant neuf : c'est une création, refusée sans mot "
                "de passe")
        dlg.v_mdp.set("s3cret-de-banc")
        verifie(dlg.enregistrer() is True and c.libelles() == ["Simulation"]
                and "créé" in dlg.l_etat.cget("text") and not questions
                and list(app.c_base.cget("values")) == ["Simulation"]
                and app.v_base.get() == "Simulation",
                "avec son mot de passe, le compte est créé — sans "
                "confirmation — et paraît aussitôt dans la liste des bases")
        verifie(dlg._leurre and dlg.v_mdp.get() == LEURRE
                and dlg.saisie()[3] is None and not fuite(dlg.v_mdp.get())
                and "s3cret" not in a_l_ecran(dlg),
                "le mot de passe tapé a quitté le champ : il n'y reste qu'un "
                "leurre")
        dlg._mdp_entre()
        vide = dlg.v_mdp.get() == "" and not dlg._leurre
        dlg._mdp_sort()
        verifie(vide and dlg._leurre and dlg.v_mdp.get() == LEURRE,
                "entrer dans le champ efface le leurre — rien à y "
                "récupérer ; en sortir sans rien taper le remet")

        dlg.reponse = False
        dlg.v_url.set("srv-sim2.exemple.fr")
        verifie(dlg.enregistrer() is False and len(questions) == 1
                and "existe déjà" in questions[0]
                and "reste celui du coffre" in questions[0]
                and c.connexion("Simulation").serveur
                == "tcp:SRV-Sim.exemple.fr,1433"
                and "abandonnée" in dlg.l_etat.cget("text"),
                "un identifiant existant : c'est une modification, à "
                "confirmer ; refusée, rien ne change")
        dlg.reponse = True
        verifie(dlg.enregistrer() is True and len(questions) == 2
                and c.connexion("Simulation").serveur == "srv-sim2.exemple.fr"
                and c.connexion("Simulation").mot_de_passe == "s3cret-de-banc"
                and "inchangé" in dlg.l_etat.cget("text")
                and c.libelles() == ["Simulation"],
                "confirmée, elle écrase l'URL ; le mot de passe non resaisi "
                "est gardé")
        dlg.nouveau()
        vide = not dlg.v_id.get() and not dlg.v_mdp.get() and not dlg._leurre
        dlg.v_id.set("  simulation ")
        dlg.v_login.set("lecteur_banc")
        verifie(vide and "existe déjà" in dlg.l_cas.cget("text")
                and dlg._leurre,
                "✚ Nouveau vide la fiche ; y retaper l'identifiant d'un "
                "compte existant annonce une modification")
        dlg.v_url.set("tcp:SRV-Sim.exemple.fr,1433")
        dlg._mdp_entre()
        dlg.v_mdp.set("n0uveau-mdp")
        verifie(dlg.enregistrer() is True and "REMPLACÉ" in questions[-1]
                and c.connexion("Simulation").mot_de_passe == "n0uveau-mdp"
                and c.connexion("Simulation").serveur
                == "tcp:SRV-Sim.exemple.fr,1433"
                and c.libelles() == ["Simulation"] and dlg._leurre
                and "n0uveau" not in a_l_ecran(dlg),
                "un mot de passe resaisi remplace l'ancien, et quitte le "
                "champ à son tour")
        dlg._mdp_entre()
        dlg.v_mdp.set("s3cret-de-banc")
        dlg.enregistrer()

        # Le prompt système du compte : lu et réglé dans la même fenêtre.
        defaut = protocole.PROMPT_DEFAUT
        mien = "Base de banc {sans santé}. CADRE : aucun nom, des agrégats."

        def ecrire_prompt(texte: str) -> None:
            dlg.t_prompt.delete("1.0", "end")
            dlg.t_prompt.insert("1.0", texte)
            dlg._etat_prompt()

        verifie(dlg.prompt_saisi() == defaut
                and "par défaut" in dlg.l_prompt.cget("text")
                and dlg.a_comptes.set("Simulation", "prompt") == "par défaut"
                and "par défaut" in app.l_coffre.cget("text")
                and dlg.message_complet() == protocole.consigne(3),
                "un compte sans prompt montre celui par défaut — le texte "
                "même que Copilot recevra")
        ecrire_prompt(mien)
        vu = dlg.voir_message()
        texte_vu = vu.t_message.get("1.0", "end-1c")
        vu.destroy()
        verifie("personnalisé" in dlg.l_prompt.cget("text")
                and texte_vu == protocole.consigne(3, mien)
                and texte_vu.startswith(mien) and "LES ACTIONS" in texte_vu
                and "LE CADRE." not in texte_vu,
                "« Message complet » montre le prompt saisi suivi du mode "
                "d'emploi de l'outil, avant d'enregistrer")
        n = len(questions)
        verifie(dlg.enregistrer() is True and len(questions) == n + 1
                and "prompt système CHANGE" in questions[-1]
                and "reste celui du coffre" in questions[-1]
                and c.connexion("Simulation").prompt == mien
                and c.connexion("Simulation").mot_de_passe == "s3cret-de-banc"
                and dlg.a_comptes.set("Simulation", "prompt") == "personnalisé"
                and "personnalisé" in dlg.l_etat.cget("text")
                and "personnalisé" in app.l_coffre.cget("text")
                and dlg.prompt_saisi() == mien,
                "le prompt saisi est enregistré au coffre avec le compte — "
                "la confirmation le dit —, sans toucher au mot de passe")
        dlg.nouveau()
        vide = dlg.prompt_saisi() == defaut
        dlg.v_id.set("simulation")
        charge = dlg.prompt_saisi() == mien
        dlg.v_id.set("Autre base")
        verifie(vide and charge and dlg.prompt_saisi() == defaut,
                "✚ Nouveau repart du prompt par défaut ; taper l'identifiant "
                "d'un compte existant charge LE SIEN ; un identifiant neuf "
                "revient au défaut")
        dlg.t_prompt.insert("end", "\nRetouche.")
        dlg.v_id.set("Simulation")
        verifie(dlg.prompt_saisi() == defaut + "\nRetouche.",
                "un texte retouché n'est pas remplacé : ce qui est affiché "
                "est ce qui sera enregistré")
        dlg.a_comptes.selection_set("Simulation")
        dlg._choisir()
        recharge = dlg.prompt_saisi() == mien
        ecrire_prompt("x" * (protocole.PROMPT_MAX + 1))
        n = len(questions)
        verifie(recharge and "trop long" in dlg.l_prompt.cget("text")
                and dlg.enregistrer() is False and len(questions) == n
                and "trop long" in dlg.l_etat.cget("text")
                and c.connexion("Simulation").prompt == mien,
                "choisir un compte dans la liste recharge son prompt ; trop "
                "long, il est refusé avant toute confirmation")

        dlg.nouveau()
        dlg.v_id.set("Banc — production")
        dlg.v_url.set(adresse)
        windows = "authentification Windows" in dlg.l_cas.cget("text")
        verifie(windows and dlg.enregistrer() is True
                and c.connexion("Banc — production").authentification
                == "windows",
                "sans login : un compte en authentification Windows, sans "
                "mot de passe")
        dlg.nouveau()
        dlg.v_id.set("Vierge")
        dlg.v_url.set("srv-vierge.exemple.fr")
        ecrire_prompt("Base vierge : rien de sensible.")
        cree = dlg.enregistrer() and c.connexion("Vierge").prompt \
            == "Base vierge : rien de sensible."
        dlg.prompt_par_defaut()
        n = len(questions)
        verifie(cree and dlg.prompt_saisi() == defaut
                and dlg.enregistrer() is True and len(questions) == n + 1
                and "REVIENT à celui par défaut" in questions[-1]
                and c.connexion("Vierge").prompt == ""
                and dlg.a_comptes.set("Vierge", "prompt") == "par défaut",
                "un compte se crée avec son prompt ; « ↺ Prompt par défaut » "
                "puis Enregistrer le ramène au défaut")
        dlg.nouveau()
        dlg.v_id.set("À jeter")
        dlg.v_url.set("srv-jete")
        dlg.v_login.set("u")
        dlg._mdp_entre()
        dlg.v_mdp.set("p")
        dlg.enregistrer()
        n = len(questions)
        dlg.reponse = False
        verifie("À jeter" in app.c_base.cget("values")
                and dlg.supprimer() is False and len(questions) == n + 1
                and "Supprimer" in questions[-1]
                and "pas encore de dossier" in questions[-1]
                and "À jeter" in c.libelles(),
                "supprimer demande confirmation ; refusée, le compte reste")
        dlg.reponse = True
        verifie(dlg.supprimer() is True and len(questions) == n + 2
                and "À jeter" not in c.libelles()
                and "À jeter" not in app.c_base.cget("values")
                and not dlg.v_id.get()
                and "supprimé" in dlg.l_etat.cget("text"),
                "confirmée, le compte disparaît du coffre et de la liste des "
                "bases")
        dlg.v_id.set("Inconnu")
        verifie(dlg.supprimer() is False and len(questions) == n + 2,
                "rien à supprimer sous un identifiant inconnu")

        dit = dlg.creer_pour_collegue("poste-collegue-0042",
                                      annexe / "collegue", ["Simulation"])
        chez = coffres.Coffre(annexe / "collegue" / coffres.NOM_COFFRE,
                              annexe / "collegue" / coffres.NOM_CLE)
        verifie(dit is not None and chez.ouvrir("POSTE-COLLEGUE-0042")[0]
                and chez.libelles() == ["Simulation"]
                and chez.connexion("Simulation").prompt == mien
                and not coffres.Coffre(chez.fichier, chez.cle).ouvrir(poste)[0]
                and "DEUX fichiers" in dlg.l_etat.cget("text"),
                "un coffre pour un collègue : fait pour SON poste, avec les "
                "comptes choisis")
        verifie(dlg.creer_pour_collegue("abc", annexe / "trop_court") is None
                and not (annexe / "trop_court").exists(),
                "sans un vrai identifiant de poste, pas de coffre")
        dlg.destroy()
        app.agent = EnMarche()
        verifie(app._dialogue_comptes() is None
                and "pendant une analyse" in app.l_etat.cget("text"),
                "les comptes ne se touchent pas pendant une analyse")
        app.agent = None

        verifie(list(app.c_base.cget("values"))
                == ["Banc — production", "Simulation", "Vierge"]
                and "3 compte(s)" in app.l_coffre.cget("text")
                and str(app.b_lister.cget("state")) == "normal",
                f"les comptes du coffre font la liste des bases "
                f"({app.c_base.cget('values')})")
        adopte = app._dossiers["Banc — production"]
        fiches = [(app._dossiers[n] / "instance.json").read_text("utf-8")
                  for n in ("Banc — production", "Simulation")]
        verifie(adopte.is_dir() and not banc.exists() and adopte != banc
                and (adopte / "descripteur.json").is_file()
                and app._dossiers["Simulation"] == dossier / "simulation"
                and all('"entree"' in f and '"serveur"' not in f
                        and not fuite(f) for f in fiches)
                and not app._dossiers["Vierge"].exists(),
                "les mémoires d'avant le coffre sont adoptées sous leur "
                "libellé, leur fiche réécrite sans l'adresse")

        app.v_base.set("Simulation")
        app._instance_change()
        verifie(app.instance is not None
                and "Mémoire de « Simulation »" in app.l_memoire.cget("text")
                and app._perimetre() == ["AGENDA", "REFERENTIEL"]
                and "essai_ui" in app.c_session.cget("values")
                and app.t_contexte.get("1.0", "end").strip()
                == "Contexte de banc.",
                "choisir une base ramène sa mémoire, ses sessions, son "
                "contexte")
        p = app._parametres()
        verifie(p.serveur == "tcp:SRV-Sim.exemple.fr,1433"
                and p.utilisateur == "lecteur_banc"
                and p.mot_de_passe == "s3cret-de-banc"
                and p.authentification == "sql" and p.libelle == "Simulation"
                and not fuite(str(p.publics())),
                "la connexion se lit au coffre à l'instant de servir")
        app._lister_bases()
        tourner(app, lambda: bool(connectes)
                and "base(s)" in app.l_connexion.cget("text"), 10)
        verifie(len(connectes) == 1 and connectes[0].serveur == p.serveur
                and connectes[0].mot_de_passe == p.mot_de_passe
                and {"master", "AGENDA"} <= set(app._bases)
                and app._perimetre() == ["AGENDA", "REFERENTIEL"],
                "« Se connecter » ouvre l'instance choisie avec le compte du "
                "coffre, et liste ses bases")
        app.v_session.set("au coffre")
        app._demarrer()
        tourner(app, lambda: False, 0.3)
        nouvelle = app.instance.dossier_sessions / "au_coffre"
        verifie(len(lances) == 1 and lances[0][0].etat["prompt"] == mien
                and json.loads((nouvelle / "etat.json").read_text("utf-8"))
                ["prompt"] == mien,
                "la session part avec le prompt système de SON compte, lu au "
                "coffre à l'instant du départ")
        verifie(len(lances) == 1 and lances[0][1].serveur == p.serveur
                and nouvelle.is_dir()
                and lances[0][0].etat["connexion"]
                == {"coffre": "Simulation", "authentification": "sql"},
                "la session part avec la connexion du coffre, et n'en "
                f"retient que le libellé ({lances and lances[0][0].etat['connexion']})")
        for onglet in (app.o_connexion, app.o_descripteur, app.o_echanges):
            app.onglets.select(onglet)
            app.update()
        app._rafraichir_descripteur(True)
        verifie(not fuite(a_l_ecran(app)) and not fuite(app.title()),
                "rien à l'écran ne montre le serveur, le compte ou le mot de "
                f"passe ({fuite(a_l_ecran(app))})")
        verifie(not fuite(sur_le_disque(nouvelle))
                and not fuite(sur_le_disque(adopte)),
                "rien sur le disque non plus, dans la session neuve et "
                "l'instance adoptée")
        app.v_session.set("essai_ui")
        app._charger_session()
        verifie(app.session is not None and app.session.nom == "essai_ui"
                and "REPRISE" in app.l_session.cget("text"),
                "une session d'avant le coffre se relit")
        manifeste = app._ecrire_paquet(annexe / "paquets" / "coffre.zip")
        with zipfile.ZipFile(annexe / "paquets" / "coffre.zip") as z:
            contenu = "\n".join(z.read(n).decode("utf-8")
                                for n in z.namelist())
        verifie(manifeste is not None and manifeste["libelle"] == "Simulation"
                and not fuite(contenu),
                "le paquet exporté porte le libellé, rien de la connexion")

        app.v_base.set("Vierge")
        app._instance_change()
        verifie(app.instance is None and app.session is None
                and not app._bases
                and "« Vierge » : pas encore de mémoire"
                in app.l_memoire.cget("text")
                and not app.t_contexte.get("1.0", "end").strip()
                and not app.l_connexion.cget("text")
                and not app.c_session.cget("values")
                and not app._dossiers["Vierge"].exists(),
                "changer de base : rien de la précédente ne reste, et rien "
                "n'est créé")
        app._demarrer()
        verifie(len(lances) == 1
                and "Se connecter" in app.l_etat.cget("text"),
                "sans périmètre, rien ne démarre : il faut d'abord « Se "
                "connecter »")

        # Ce qui change dehors (KeePass) : ↻. Renommer une entrée ne perd pas
        # sa mémoire ; en ajouter une suffit.
        kp = PyKeePass(str(fichier), password=poste, keyfile=str(cle))
        next(e for e in kp.entries
             if e.title == "Simulation").title = "Agenda — prod"
        kp.add_entry(kp.root_group, "Nouvelle", "u", "p", url="srv-neuf")
        kp.save()
        app._relire_coffre()
        suivi = app._dossiers.get("Agenda — prod")
        verifie(list(app.c_base.cget("values"))
                == ["Agenda — prod", "Banc — production", "Nouvelle",
                    "Vierge"]
                and app.v_base.get() == "Vierge"
                and suivi is not None and suivi != dossier / "simulation"
                and (suivi / "descripteur.json").is_file()
                and not (dossier / "simulation").exists(),
                "une entrée renommée garde sa mémoire — son dossier suit ; "
                f"une entrée ajoutée apparaît ({suivi})")
        app.v_base.set("Agenda — prod")
        app._instance_change()
        verifie("Mémoire de « Agenda — prod »" in app.l_memoire.cget("text")
                and {"essai_ui", "au_coffre"}
                <= set(app.c_session.cget("values")),
                "et ses sessions sont toujours là")
        verifie(suivi.name == "Agenda_prod"
                and "Agenda_prod" in os.listdir(dossier)
                and app._dossiers["Banc — production"].name
                == "Banc_production",
                f"le dossier des connaissances porte l'identifiant du compte, "
                f"tel qu'il est écrit ({sorted(os.listdir(dossier))})")

        # Supprimer un compte supprime AUSSI le dossier de ses connaissances.
        dlg = app._dialogue_comptes()
        questions.clear()
        dlg.confirmer = lambda q: (questions.append(q), dlg.reponse)[1]
        dlg.reponse = False
        verifie(dlg.v_id.get() == "Agenda — prod"
                and dlg.supprimer() is False and len(questions) == 1
                and "« Agenda_prod »" in questions[0]
                and "SUPPRIMÉ" in questions[0]
                and "Exporter un paquet" in questions[0]
                and (suivi / "descripteur.json").is_file()
                and "Agenda — prod" in c.libelles(),
                "supprimer un compte qui a des connaissances : la "
                "confirmation dit que leur dossier partira, et qu'on peut "
                "les exporter d'abord ; refusée, rien ne bouge")
        dlg.reponse = True
        voisin = app._dossiers["Banc — production"]
        verifie(dlg.supprimer() is True and not suivi.exists()
                and "Agenda — prod" not in c.libelles()
                and "dossier de connaissances aussi" in dlg.l_etat.cget("text")
                and (voisin / "descripteur.json").is_file()
                and not [x for x in os.listdir(dossier)
                         if x.startswith(".supprime")]
                and app.v_base.get() == "Banc — production"
                and app.session is None
                and "Agenda" not in app.l_memoire.cget("text")
                and "essai_ui" not in app.c_session.cget("values"),
                f"confirmée : le compte ET le dossier de ses connaissances "
                f"sont supprimés, ceux des autres comptes restent "
                f"({sorted(os.listdir(dossier))})")
        dlg.destroy()
    finally:
        for module, nom, valeur in retablir:
            setattr(module, nom, valeur)
        try:
            if app.agent and app.agent.en_marche:
                app.agent.arreter()
                app.agent.attendre(10)
            app.destroy()
        except Exception:                                     # noqa: BLE001
            pass
        shutil.rmtree(dossier, ignore_errors=True)
        shutil.rmtree(annexe, ignore_errors=True)

    print(f"\n{NB - len(ECHECS)}/{NB} critères verts")
    if ECHECS:
        print("ROUGES :\n  - " + "\n  - ".join(ECHECS))
    sys.exit(1 if ECHECS else 0)


if __name__ == "__main__":
    main()
