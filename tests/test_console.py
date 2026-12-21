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
"""`console.py` dans un VRAI Edge, contre la fausse console locale.

    venv\\Scripts\\python.exe tests\\test_console.py [--visible]

Prouve la mécanique Playwright (fil unique, envoi vérifié, attente de la
réponse neuve, lecture des blocs de code, silence = quota) et la boucle
agentique entière à travers un navigateur. Ne prouve PAS que les sélecteurs
sont encore ceux de la vraie page Microsoft 365.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fausse_console import FausseConsole                       # noqa: E402
from inspectdb import console as cs                            # noqa: E402
from inspectdb import session as ss                            # noqa: E402
from inspectdb import sqlserver                                # noqa: E402
from inspectdb.agent import Agent                              # noqa: E402
from inspectdb.simulation import FauxCopilot, FauxExecuteur    # noqa: E402

VISIBLE = "--visible" in sys.argv
ECHECS: list[str] = []
NB = 0


def verifie(condition, quoi: str) -> None:
    global NB
    NB += 1
    if not condition:
        ECHECS.append(quoi)
        print(f"  ✗ {quoi}")


def norme(texte: str) -> str:
    return " ".join(texte.split())


REQUETE = ("SELECT COUNT(*) AS n, MAX(a) AS m FROM [dbo].[T] t "
           "WHERE t.x < 3 AND t.y <> '&é' -- fin")
ACTION = {"action": "sql", "base": "AGENDA", "motif": "compter <sans> lire",
          "requete": REQUETE}


def test_gestes(dossier: Path) -> None:
    print("gestes : ouverture, envoi vérifié, réponse neuve, silence")

    def repondre(texte: str):
        if "SILENCE" in texte:
            return None
        return (f"Bien reçu, {len(norme(texte))} signes utiles.",
                [json.dumps(ACTION, ensure_ascii=False),
                 '{"action": "consulter", "quoi": "homonymes"}'])

    fausse = FausseConsole(repondre, latence_ms=700)
    c = cs.Console(dossier / "profil_gestes", visible=VISIBLE,
                   accueil=fausse.adresse)
    try:
        ok, motif = c.ouvrir()
        verifie(ok, f"Edge s'ouvre : {motif}")
        if not ok:
            return
        verifie(c.etat()[0] == cs.PRET, f"la page est prête : {c.etat()}")
        verifie(c.attendre_pret(10, threading.Event()), "attendre_pret")
        ok, motif = c.conversation_temporaire(True)
        verifie(ok and "activée" in motif, f"bascule temporaire : {motif}")
        ok, motif = c.conversation_temporaire(True)
        verifie(ok and "déjà" in motif, f"bascule déjà faite : {motif}")

        court = "Bonjour.\nDeuxième ligne : COUNT(*) < 3 & « guillemets ».\n\nFin."
        rep = c.echanger(court, delai=30)
        verifie(rep.ok and rep.parti, f"premier échange : {rep.motif}")
        verifie(norme(fausse.recus[-1]) == norme(court),
                f"le texte arrive entier : {fausse.recus[-1]!r}")
        verifie(fausse.recus[-1].count("\n") >= 3,
                "les sauts de ligne sont conservés, et n'ont pas valu Entrée")
        verifie(fausse.temporaire[-1] == "true", "envoyé en mode temporaire")
        verifie(rep.texte.startswith("Bien reçu"), f"texte lu : {rep.texte[:60]!r}")
        verifie(len(rep.codes) == 2, f"deux blocs de code lus : {len(rep.codes)}")
        verifie(len(rep.codes) == 2 and json.loads(rep.codes[0]) == ACTION,
                "le bloc de code revient INTACT (COUNT(*), <, &, crochets)")

        # Le deuxième échange : c'est la réponse NEUVE qu'il faut rendre, pas
        # la précédente — identique à la lettre près si l'on n'y prend garde.
        long = "\n".join(f"ligne {i:04d} — " + "x" * 40 for i in range(220))
        verifie(len(long) > 11000, "message long")
        rep2 = c.echanger(long, delai=40)
        verifie(rep2.ok, f"deuxième échange (12 000 signes) : {rep2.motif}")
        verifie(norme(fausse.recus[-1]) == norme(long),
                "un message de 12 000 signes arrive entier")
        verifie(f"{len(norme(long))} signes" in rep2.texte,
                f"c'est bien la réponse neuve : {rep2.texte[:60]!r}")
        verifie(c.lire()["n"] == 2 and not c.lire()["en_cours"],
                "deux réponses à l'écran, plus rien ne s'écrit")
        verifie(c.relire().texte == rep2.texte, "relire rend la dernière")

        rep3 = c.echanger("SILENCE s'il te plaît", delai=6)
        verifie(not rep3.ok and rep3.parti and "aucune réponse" in rep3.motif
                and "quota" in rep3.motif, f"silence = quota : {rep3.motif}")

        # La frappe de secours, touche à touche : les sauts de ligne ne
        # doivent pas envoyer le message.
        def frappe(page):
            champ = cs._saisie(page)
            champ.click()
            cs._taper(page, "un\ndeux\n\ntrois")
            texte = champ.inner_text()
            cs._vider(page, champ)
            return texte
        avant = len(fausse.recus)
        tape = c.sur(frappe)
        verifie(len(fausse.recus) == avant and norme(tape) == "un deux trois"
                and "\n" in tape, f"frappe de secours sans envoi : {tape!r}")

        # Entrée sourde : le bouton d'envoi prend le relais.
        c.accueil = fausse.adresse + "?sourd"
        ok, motif = c.nouvelle_discussion()
        verifie(ok, f"discussion neuve : {motif}")
        verifie(c.lire()["n"] == 0, "la discussion neuve est vide")
        rep4 = c.echanger("Entrée ne marche pas ici.", delai=40)
        verifie(rep4.ok, f"repli sur le bouton d'envoi : {rep4.motif}")

        coupe = threading.Event()
        threading.Timer(1.0, coupe.set).start()
        rep5 = c.echanger("SILENCE encore", delai=60, coupe=coupe)
        verifie(rep5.motif == "interrompu" and rep5.duree_s < 15,
                f"l'arrêt coupe l'attente : {rep5.motif} en {rep5.duree_s:.1f} s")
    finally:
        c.fermer()
        fausse.fermer()
    verifie(not c.ouverte, "la console se ferme")


class Humain:
    def __init__(self):
        self.vues: list[dict] = []

    def __call__(self, demande: dict, stop: threading.Event):
        self.vues.append(demande)
        if demande["genre"] == "requete":
            return {"ok": True, "sql": demande["sql"]}
        demande["rendre"](())
        return {"ok": True, "masques": []}


def test_boucle(dossier: Path) -> None:
    print("boucle agentique complète à travers Edge")
    faux = FauxCopilot(delai=0)

    def repondre(texte: str):
        rep = faux.echanger(texte)
        return rep.texte.split("\n\n")[0], rep.codes

    fausse = FausseConsole(repondre)
    c = cs.Console(dossier / "profil_boucle", visible=VISIBLE,
                   accueil=fausse.adresse)
    s = ss.Session(dossier / "session")
    s.etat["contexte"] = "Instance de démonstration."
    s.etat["reglages"].update(auto_catalogue=False, auto_agregats=False)
    s.definir_perimetre(["AGENDA", "REFERENTIEL"])
    evenements: list[dict] = []
    humain = Humain()
    agent = Agent(s, sqlserver.Parametres(serveur="simu"), humain,
                  evenements.append, console=c, executeur=FauxExecuteur())
    try:
        agent.demarrer()
        agent.attendre(240)
        incidents = [e.get("texte") or e.get("detail") for e in evenements
                     if e.get("type") == "incident"]
        verifie(not agent.en_marche and s.etat["phase"] == ss.TERMINE,
                f"la boucle se termine : phase {s.etat['phase']}, "
                f"incidents {incidents}")
        verifie(not incidents, f"aucun incident : {incidents}")
        verifie(len(fausse.recus) == 7, f"7 messages envoyés : {len(fausse.recus)}")
        envois = [e["texte"] for e in s.lire_journal() if e["type"] == "envoi"]
        verifie(len(envois) == len(fausse.recus) and all(
            norme(a) == norme(b) for a, b in zip(envois, fausse.recus)),
            "chaque message journalisé est arrivé entier dans la page")
        verifie(max(map(len, envois)) > 5000, "dont la consigne, longue")
        verifie(set(fausse.temporaire) == {"true"}, "tout en mode temporaire")
        req = [d for d in humain.vues if d["genre"] == "requete"]
        res = [d for d in humain.vues if d["genre"] == "resultat"]
        verifie(len(req) == 10 and len(res) == 10,
                f"10 requêtes et 10 résultats validés : {len(req)}/{len(res)}")
        couv = s.descripteur.couverture()
        verifie(couv["tables"] == 6 and couv["tables_decrites"] == 6
                and couv["liens_inter_base"] >= 2, f"descripteur complet : {couv}")
    finally:
        agent.arreter()
        agent.attendre(20)
        c.fermer()
        fausse.fermer()


def main() -> int:
    dossier = Path(tempfile.mkdtemp(prefix="inspectdb_console_"))
    try:
        test_gestes(dossier)
        test_boucle(dossier)
    finally:
        shutil.rmtree(dossier, ignore_errors=True)
    print()
    if ECHECS:
        print(f"{len(ECHECS)} échec(s) sur {NB} critères")
        return 1
    print(f"{NB}/{NB} critères verts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
