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
"""La BOUCLE AGENTIQUE — Copilot demande, l'humain valide, l'outil exécute.

Un tour :

    message → Copilot → réponse → demandes (blocs JSON)
        pour chaque demande qui interroge l'instance :
            garde de lecture seule → VALIDATION de la requête (humain)
            exécution bornée       → VALIDATION du résultat (humain)
        les retours forment le message suivant

C'est une machine à états, et CHAQUE transition est écrite sur disque avant
la suivante (`session.etat` : phase, message en instance, statut de chaque
demande). La reprise n'est donc pas un mode à part : c'est la même boucle,
relancée sur l'état relu — dans une conversation Copilot neuve, réamorcée avec
la mémoire de l'instance et le carnet que Copilot tient lui-même.

Ce que la boucle poursuit, c'est la DIRECTIVE de la session (`etat["directive"]`
— vide : l'exploration de l'instance). Ce sur quoi elle s'appuie et
ce qu'elle enrichit, c'est la MÉMOIRE DE L'INSTANCE (`session.descripteur`,
partagé par toutes les sessions d'une même instance) : chaque conversation
s'ouvre sur ce qui est déjà su, et se clôt en y laissant ce qui resservira.

Ce module ne connaît ni tkinter ni Playwright : il reçoit une console, un
exécuteur, et deux fonctions — `valider` (bloquante, rend la décision de
l'humain) et `signaler` (ce qui se passe, pour l'interface). C'est ce qui le
rend éprouvable sans Edge, sans instance et sans fenêtre.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from . import extraction, garde_sql, protocole, sqlserver
from . import session as ss
from .descripteur import norme_sql, phrase_lien

logger = logging.getLogger("inspectdb.agent")

RACINE = Path(__file__).resolve().parent.parent

# Une réponse SANS demande qui parle de limite : on s'arrête tout de suite,
# relancer ne ferait que brûler ce qui reste du quota.
RE_QUOTA = re.compile(
    r"quota|limite (quotidienne|journali[èe]re|de messages|d'utilisation|"
    r"atteinte)|atteint (la|votre) limite|r[ée]essaye[rz]? (plus tard|"
    r"ult[ée]rieurement)|try again later|rate limit|message limit|"
    r"too many requests|reached (the|your) limit", re.I)

PROPOSEE, APPROUVEE, FAITE = "proposee", "approuvee", "faite"

# Les colonnes d'un relevé de catalogue qu'on peut masquer sans le rendre
# inrangeable : du texte libre, jamais un nom d'objet.
MASQUABLES = {"description", "defaut", "definition"}


class Arret(Exception):
    """L'utilisateur a arrêté : on sort proprement, l'état est déjà écrit."""


class Bloque(Exception):
    """Impossible de continuer sans l'humain. Le message dit quoi faire."""


class Agent:
    def __init__(self, session: ss.Session, params_sql: sqlserver.Parametres,
                 valider: Callable[[dict, threading.Event], Optional[dict]],
                 signaler: Callable[[dict], None],
                 console=None, executeur=None):
        self.session = session
        self.desc = session.descripteur
        if session.partage:
            # La mémoire est partagée : c'est CETTE session qui y écrit
            # maintenant, sur SON périmètre — quelle que soit la dernière
            # session ouverte sur l'instance.
            self.desc.origine = session.nom
            if session.etat["perimetre"]:
                self.desc.definir_perimetre(session.etat["perimetre"])
        self.valider = valider
        self.signaler = signaler
        self.reglages = session.etat["reglages"]
        self.executeur = executeur or sqlserver.Executeur(
            params_sql, self.reglages["delai_requete_s"])
        self.console = console
        self._fil: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._pause = threading.Event()
        # La conversation Copilot en cours porte-t-elle notre consigne ? Faux
        # au lancement, TOUJOURS : une conversation d'avant un redémarrage est
        # perdue, on réamorce.
        self._vive = False
        self._neuve_demandee = False

    # ------------------------------------------------------------------
    # Commandes (appelées depuis l'interface)
    # ------------------------------------------------------------------
    @property
    def en_marche(self) -> bool:
        return self._fil is not None and self._fil.is_alive()

    @property
    def en_pause(self) -> bool:
        return self._pause.is_set()

    def demarrer(self) -> None:
        if self.en_marche:
            return
        self._stop.clear()
        self._pause.clear()
        self._fil = threading.Thread(target=self._tourner, daemon=True,
                                     name="agent")
        self._fil.start()

    def arreter(self) -> None:
        self._stop.set()

    def mettre_en_pause(self) -> None:
        self._pause.set()

    def reprendre(self) -> None:
        self._pause.clear()

    def conversation_neuve(self) -> None:
        """Au prochain envoi, repartir d'une conversation réamorcée."""
        self._neuve_demandee = True

    def attendre(self, delai: Optional[float] = None) -> None:
        if self._fil is not None:
            self._fil.join(delai)

    @property
    def directive(self) -> str:
        """Ce que l'utilisateur attend de cette session ; vide : explorer."""
        return str(self.session.etat.get("directive") or "").strip()

    def _avancement(self) -> tuple[str, str]:
        """`(libellé, ligne)` — sur le périmètre pour une exploration, sur
        toute la mémoire de l'instance pour une directive."""
        if self.directive:
            return "Mémoire de l'instance", self.desc.ligne_memoire()
        return "Avancement", self.desc.ligne_avancement()

    # ------------------------------------------------------------------
    # Signaux
    # ------------------------------------------------------------------
    def _dire(self, etat: str, detail: str = "") -> None:
        self.signaler({"type": "etat", "etat": etat, "detail": detail})

    def _journal(self, genre: str, **champs) -> None:
        self.signaler(self.session.journal(genre, **champs))

    def _incident(self, message: str) -> None:
        """Quelque chose demande l'humain : on consigne, et l'on se met en
        PAUSE — l'état est sur disque, « Reprendre » repart d'ici."""
        self._journal("incident", message=message)
        self._pause.set()

    def _point_de_pause(self) -> None:
        if self._stop.is_set():
            raise Arret()
        if self._pause.is_set():
            self._dire("pause", "en pause — « Reprendre » pour continuer")
            while self._pause.is_set():
                if self._stop.wait(0.2):
                    raise Arret()
            self._dire("marche", "reprise")

    # ------------------------------------------------------------------
    # La boucle
    # ------------------------------------------------------------------
    def _tourner(self) -> None:
        e = self.session.etat
        fin = "arrete"
        try:
            self._journal("session", evenement="reprise" if e["tours"]
                          else "debut", phase=e["phase"], etape=e["etape"])
            self._dire("ouverture", "connexion à SQL Server…")
            ok, motif = self.executeur.connecter()
            if not ok:
                raise Bloque(motif)
            self._ouvrir_console()
            if e["phase"] == ss.TERMINE and self.session.injections():
                # Une consigne injectée après la clôture ROUVRE l'analyse.
                e["phase"] = ss.A_ENVOYER
                e["sortant"] = ("La session avait été close ; je la rouvre "
                                "pour la consigne qui suit.")
                self.session.enregistrer()
            if e["phase"] != ss.TERMINE:
                # La session s'inscrit au registre de l'instance : c'est par
                # lui que les suivantes sauront ce qui a déjà été demandé.
                self.desc.ouvrir_session(self.session.nom, self.directive)
                self.desc.enregistrer()
            self._dire("marche", "analyse en cours")
            while e["phase"] != ss.TERMINE:
                self._point_de_pause()
                if e["phase"] == ss.TRAITEMENT:
                    self._traiter()
                else:
                    self._tour()
            fin = "termine"
            self.desc.enregistrer()
        except Arret:
            pass
        except Bloque as b:
            self._journal("incident", message=str(b))
            fin = "erreur"
        except Exception as x:                                # noqa: BLE001
            logger.exception("la boucle a levé")
            self._journal("incident",
                          message=f"erreur inattendue : {type(x).__name__} : {x}")
            fin = "erreur"
        finally:
            try:
                self.session.enregistrer()
            except Exception:                                 # noqa: BLE001
                logger.exception("état non enregistré")
            for fermer in (getattr(self.console, "fermer", None),
                           self.executeur.fermer):
                try:
                    if fermer:
                        fermer()
                except Exception:                             # noqa: BLE001
                    pass
            self._dire(fin, {"termine": "analyse terminée — la mémoire de "
                                        "l'instance est à jour",
                             "erreur": "arrêté sur une erreur — voir les "
                                       "échanges",
                             "arrete": "arrêté — l'état est enregistré, la "
                                       "session peut être reprise"}[fin])

    def _ouvrir_console(self) -> None:
        if self.console is None:
            from .console import Console
            profil = Path(self.reglages["profil_edge"])
            if not profil.is_absolute():
                profil = RACINE / profil
            self.console = Console(profil,
                                   visible=bool(self.reglages["fenetre_visible"]))
        self._dire("ouverture", "ouverture de la console Copilot (Edge)…")
        ok, motif = self.console.ouvrir()
        if not ok:
            raise Bloque(motif)
        etat, _ = self.console.etat()
        if etat != "pret" and not getattr(self.console, "visible", True):
            # Invisible devant une page de connexion : personne ne pourrait
            # s'y connecter. On rouvre en fenêtre.
            self.console.fermer()
            self.console.visible = True
            ok, motif = self.console.ouvrir()
            if not ok:
                raise Bloque(motif)
        if not self.console.attendre_pret(
                900.0, self._stop, lambda m: self._dire("connexion", m)):
            if self._stop.is_set():
                raise Arret()
            raise Bloque("la console Copilot n'est pas prête : la connexion "
                         "à Microsoft 365 n'a pas abouti en 15 minutes")

    # ------------------------------------------------------------------
    # Un tour : envoyer, lire
    # ------------------------------------------------------------------
    def _tour(self) -> None:
        e, reg = self.session.etat, self.reglages
        sortant = e["sortant"] or "Commence."
        plafond = int(reg["tours_par_conversation"] or 0)
        neuve = (not self._vive or self._neuve_demandee
                 or (plafond and e["conversation"]["tours"] >= plafond))
        message = sortant
        if neuve:
            tetes = self._amorcer()
            if tetes is None:
                return
            prealable, tete = tetes
            if prealable:
                # La consigne et la mémoire ne tiennent pas ensemble dans un
                # message : la consigne (et son cadre) part d'abord, seule.
                rep = self._echanger(
                    prealable + "\n\nRéponds seulement « prêt » ; la mémoire "
                    "de l'instance et ma directive arrivent au message "
                    "suivant.")
                if not rep.ok:
                    self._echec_echange(rep)
                    return
            if len(tete) + len(sortant) + 2 <= int(reg["max_message"]):
                message = f"{tete}\n\n{sortant}"
            else:
                # Trop long pour un seul message : la tête d'abord.
                rep = self._echanger(tete + "\n\nRéponds seulement « prêt » ; "
                                            "ma demande suit.")
                if not rep.ok:
                    self._echec_echange(rep)
                    return
        # Ce que l'utilisateur a injecté depuis le dernier envoi part ICI, en
        # fin de message. Tant que Copilot n'y a pas répondu, ces consignes
        # restent en attente : un envoi perdu ne les perd pas.
        injectees = self.session.injections()
        if injectees:
            message += "\n\n" + protocole.message_utilisateur(
                [i["texte"] for i in injectees])
        e["phase"] = ss.ATTENTE
        self.session.enregistrer()
        rep = self._echanger(message)
        if not rep.ok:
            self._echec_echange(rep)
            return
        if injectees:
            self.session.injections_livrees([i["n"] for i in injectees])
        e["tours"] += 1
        e["conversation"]["tours"] += 1
        self._lire(rep)

    def _amorcer(self) -> Optional[tuple[str, str]]:
        """Ouvre une conversation neuve. Rend la tête de la conversation
        (`_tete`), ou `None` si la console s'y refuse (l'incident est déjà
        signalé)."""
        e, reg = self.session.etat, self.reglages
        self._dire("marche", "ouverture d'une conversation neuve…")
        ok, motif = self.console.nouvelle_discussion()
        if not ok:
            self._incident(f"conversation neuve impossible : {motif}")
            return None
        if reg["conversation_temporaire"]:
            ok, motif = self.console.conversation_temporaire(True)
            if not ok:
                self._incident(
                    f"conversation temporaire impossible : {motif}. Rien n'a "
                    "été envoyé. Pour continuer SANS (les échanges resteront "
                    "dans l'historique M365), décoche « Conversation "
                    "temporaire » dans les réglages puis « Reprendre ».")
                return None
        reprise = e["tours"] > 0
        e["conversation"] = {"numero": e["conversation"]["numero"] + 1,
                             "tours": 0}
        self._vive, self._neuve_demandee = True, False
        self._journal("conversation", numero=e["conversation"]["numero"],
                      reprise=reprise,
                      temporaire=bool(reg["conversation_temporaire"]))
        return self._tete(reprise)

    def _tete(self, reprise: bool) -> tuple[str, str]:
        """La tête d'une conversation : consigne, contexte, mémoire de
        l'instance, carnet, dernières étapes, directive.

        Rend `(préalable, tête)`. Tant que tout tient dans UN message, le
        préalable est vide. Quand la mémoire a grossi, la consigne (et son
        cadre) part seule en préalable, et la mémoire garde toute sa place
        dans le message suivant : c'est elle qui fait qu'on ne repart pas de
        zéro, on ne la rogne pas pour gagner un aller-retour.
        """
        e, reg = self.session.etat, self.reglages
        plafond = int(reg["max_message"]) - 60
        contexte = str(e.get("contexte") or "").strip()
        carnet = (e.get("carnet") or "")[:1500]
        historique = e["historique"][-10:] if reprise else ()
        directive = self.directive
        pris = (len(contexte) + len(carnet)
                + sum(len(h) + 1 for h in historique)
                + len(directive or protocole.DIRECTIVE_EXPLORATION) + 500)
        budget = max(1500, min(6000, plafond - pris))
        memoire = self.desc.memoire(budget, directive, self.session.nom,
                                    exhaustif=not directive)
        args = (int(reg["max_actions"]), contexte, memoire, carnet,
                historique, reprise, directive)
        # Le prompt système du compte (coffre), posé au départ de la session ;
        # vide : celui par défaut.
        prompt = str(e.get("prompt") or "")
        entiere = protocole.amorce(*args, prompt=prompt)
        if len(entiere) <= plafond:
            return "", entiere
        return (protocole.consigne(int(reg["max_actions"]), prompt),
                protocole.amorce(*args, avec_consigne=False))

    def _echanger(self, message: str):
        self._journal("envoi", texte=message,
                      conversation=self.session.etat["conversation"]["numero"])
        self._dire("copilot", "Copilot réfléchit…")
        rep = self.console.echanger(
            message, delai=float(self.reglages["delai_reponse_s"]),
            coupe=self._stop)
        if self._stop.is_set():
            raise Arret()
        if rep.ok:
            self._journal("reponse", texte=rep.texte, duree_s=round(
                rep.duree_s, 1), note=rep.motif)
        return rep

    def _echec_echange(self, rep) -> None:
        """Un envoi sans réponse. Le message reste en instance ; si le texte
        est PARTI, la conversation est tenue pour perdue et la reprise en
        ouvrira une neuve — c'est le cas du quota."""
        e = self.session.etat
        e["phase"] = ss.A_ENVOYER
        if rep.parti:
            self._vive = False
        self.session.enregistrer()
        self._incident(
            f"{rep.motif}. L'état est enregistré : « Reprendre » "
            + ("rouvrira une conversation neuve et y rejouera le contexte."
               if rep.parti else
               "retentera l'envoi. Si le message reste bloqué dans la zone "
               "de saisie, il est peut-être trop long pour la console : "
               "réduis « Taille max d'un message » dans les réglages."))

    def _lire(self, rep) -> None:
        e, reg = self.session.etat, self.reglages
        actions, erreur = protocole.extraire(rep.texte, rep.codes)
        if not actions:
            # Lu trop tôt ? Relire ne coûte rien — relancer coûte un tour.
            if self._stop.wait(4.0):
                raise Arret()
            encore = self.console.relire()
            if encore.ok and encore.texte != rep.texte:
                self._journal("reponse", texte=encore.texte, note="relue")
                rep = encore
                actions, erreur = protocole.extraire(rep.texte, rep.codes)
        if not actions:
            e["relances"] += 1
            e["sortant"] = erreur or protocole.RELANCE_SANS_ACTION
            e["phase"] = ss.A_ENVOYER
            self.session.enregistrer()
            if RE_QUOTA.search(rep.texte) or e["relances"] > 1:
                self._vive = not RE_QUOTA.search(rep.texte)
                self._incident(
                    "Copilot ne formule plus de demande"
                    + (" et parle d'une LIMITE — quota probablement atteint"
                       if not self._vive else "")
                    + ". Sa réponse est dans les échanges. « Reprendre » "
                      "le relancera"
                    + (" dans une conversation neuve." if not self._vive
                       else " ; « Conversation neuve » repart d'un contexte "
                            "propre."))
            return

        e["relances"] = 0
        # GARDE-FOU DE QUOTA : la même réponse, trois fois de suite, n'est
        # plus une analyse — c'est une boucle. On s'arrête et on le dit,
        # plutôt que de la payer tour après tour.
        empreinte = json.dumps(actions, sort_keys=True, ensure_ascii=False)
        if empreinte == e.get("derniere_demande"):
            e["repetitions"] = int(e.get("repetitions") or 0) + 1
        else:
            e["derniere_demande"], e["repetitions"] = empreinte, 0
        if e["repetitions"] >= 2:
            e["repetitions"] = 0
            e["derniere_demande"] = ""
            e["sortant"] = ("Tu viens de me renvoyer trois fois la même "
                            "demande, avec le même retour. Change "
                            "d'approche : relis mon dernier retour et "
                            "consulte ce que la mémoire de l'instance sait "
                            "déjà.")
            e["phase"] = ss.A_ENVOYER
            self.session.enregistrer()
            self._incident(
                "Copilot répète la même demande pour la troisième fois — la "
                "boucle est suspendue pour ne pas brûler le quota. Injecte "
                "une consigne pour le réorienter (onglet Échanges), puis "
                "« Reprendre ».")
            return
        fiches, nb_sql = [], 0
        for a in actions:
            ident = self.session.prochaine_etape()
            fiche = {"id": ident, "action": a, "statut": PROPOSEE,
                     "retour": ""}
            if str(a.get("action")).lower() in protocole.ACTIONS_SQL:
                nb_sql += 1
                if nb_sql > int(reg["max_actions"]):
                    fiche["statut"] = FAITE
                    fiche["retour"] = (
                        f"{protocole.titre(a)} — NON TRAITÉE : plus de "
                        f"{reg['max_actions']} demandes dans la même "
                        "réponse. Redemande-la.")
            fiches.append(fiche)
            self._journal("action", id=ident, action=a,
                          titre=protocole.titre(a))
        e["actions"] = fiches
        e["phase"] = ss.TRAITEMENT
        self.session.enregistrer()

    # ------------------------------------------------------------------
    # Traiter les demandes d'une réponse
    # ------------------------------------------------------------------
    def _traiter(self) -> None:
        e, reg = self.session.etat, self.reglages
        fiches = e["actions"]
        lourdes = sum(1 for f in fiches if str(f["action"].get("action"))
                      .lower() in ("catalogue", "sql", "consulter"))
        budget = max(800, (int(reg["max_message"]) - 500) // max(1, lourdes))
        termine = False
        for fiche in fiches:
            if fiche["statut"] == FAITE:
                continue
            self._point_de_pause()
            termine = self._une(fiche, budget) or termine
            self.session.enregistrer()

        libelle, ligne = self._avancement()
        if termine:
            e["phase"], e["actions"], e["sortant"] = ss.TERMINE, [], ""
            self._journal("fin", avancement=ligne,
                          compte_rendu=e.get("compte_rendu") or "")
        else:
            e["sortant"] = protocole.message_resultats(
                [(f["id"], f["retour"]) for f in fiches], ligne,
                libelle=libelle)
            e["actions"] = []
            e["phase"] = ss.A_ENVOYER
        self.session.enregistrer()

    def _clore(self, fiche: dict, retour: str) -> None:
        fiche["statut"], fiche["retour"] = FAITE, retour
        premiere = retour.splitlines()[0] if retour else ""
        issue = premiere.split(" — ", 1)[-1][:110]
        self.session.retenir(fiche["id"], protocole.titre(fiche["action"]),
                             issue)

    def _une(self, fiche: dict, budget: int) -> bool:
        """Traite UNE demande. Rend vrai si elle termine l'analyse."""
        a = fiche["action"]
        nom = str(a.get("action") or "").lower()
        titre = protocole.titre(a)
        defaut = protocole.verifier(a)
        if defaut:
            self._clore(fiche, f"{titre} — REFUSÉE (forme) : {defaut}")
            return False

        if nom == "consigner":
            executees = None
            if a.get("recettes"):
                # Une recette n'est « éprouvée » que si CETTE requête, à la
                # lettre, a tourné sans erreur dans la session.
                executees = {norme_sql(r["sql"])
                             for r in extraction.requetes(self.session)
                             if r["lignes"] is not None and not r["erreur"]}
            acceptes, rejets = self.desc.consigner(a, fiche["id"], executees)
            e = self.session.etat
            if acceptes:
                e["consignations"] = int(e.get("consignations") or 0) + 1
            if isinstance(a.get("carnet"), str) and a["carnet"].strip():
                e["carnet"] = a["carnet"].strip()[:3000]
                acceptes.append("carnet")
                # Le registre de l'instance en garde le début : si la session
                # s'arrête là, la suivante saura où elle en était.
                self.desc.noter_session(self.session.nom,
                                        carnet=e["carnet"][:800])
            self.desc.enregistrer()
            self._journal("consignation", id=fiche["id"], acceptes=acceptes,
                          rejets=rejets)
            retour = f"consigner — {', '.join(acceptes) or 'rien retenu'}"
            if rejets:
                retour += ("\nREJETS (rien d'écrit pour eux — corrige) :\n- "
                           + "\n- ".join(rejets[:12])
                           + (f"\n- … (+{len(rejets) - 12})"
                              if len(rejets) > 12 else ""))
            self._clore(fiche, retour)
            return False

        if nom == "consulter":
            texte = self._consulter(a, budget)
            self._journal("consultation", id=fiche["id"], quoi=a.get("quoi"),
                          texte=texte)
            self._clore(fiche, f"{titre} — lu dans la mémoire de l'instance"
                               f"\n{texte}")
            return False

        if nom == "terminer":
            return self._terminer(fiche)

        self._interroger(fiche, budget)
        return False

    def _terminer(self, fiche: dict) -> bool:
        """Clôt la session — si ce qu'on attendait d'elle est fait.

        Sans directive, la session EXPLORE : elle ne se clôt que le périmètre
        relevé et décrit — d'ici là elle avance, et s'arrête quand on
        l'arrête. Avec une directive, c'est à Copilot de dire qu'elle est
        remplie — par un compte rendu, et après avoir laissé dans la mémoire
        de l'instance ce qu'il a appris en chemin.
        """
        a, e = fiche["action"], self.session.etat

        def texte(champ: str) -> str:
            v = a.get(champ)
            return v.strip() if isinstance(v, str) else ""
        synthese = texte("synthese")
        rendu = texte("compte_rendu") or synthese

        if not self.directive:
            couv = self.desc.couverture()["bases"]
            vierges = [b for b, c in couv.items()
                       if "tables" not in c["releves"]] or (
                [] if couv else list(e["perimetre"]) or ["l'instance"])
            if vierges:
                self._clore(fiche, (
                    f"terminer — PAS ENCORE : aucune table relevée pour "
                    f"{len(vierges)} base(s) du périmètre "
                    f"({', '.join(vierges[:15])}"
                    f"{' …' if len(vierges) > 15 else ''}). Poursuis "
                    "l'exploration par leur catalogue."))
                return False
            reste = self.desc.tables_non_decrites()
            if reste and not a.get("confirme"):
                self._clore(fiche, (
                    f"terminer — PAS ENCORE : {len(reste)} table(s) du "
                    f"périmètre sans description ({', '.join(reste[:25])}"
                    f"{' …' if len(reste) > 25 else ''}). Poursuis ; ou, si "
                    'ce reste est voulu, renvoie terminer avec "confirme": '
                    "true et dis pourquoi dans la synthèse."))
                return False
            if synthese:
                self.desc.consigner({"synthese": synthese}, fiche["id"])
        else:
            if not rendu:
                self._clore(fiche, (
                    "terminer — PAS ENCORE : il manque le « compte_rendu » — "
                    "ce que tu as fait et trouvé, la réponse à ma directive."))
                return False
            if int(e.get("executions") or 0) \
                    and not int(e.get("consignations") or 0) \
                    and not a.get("confirme"):
                self._clore(fiche, (
                    "terminer — PAS ENCORE : tu as interrogé l'instance "
                    f"{e['executions']} fois dans cette session sans rien "
                    "consigner dans sa mémoire. Consigne d'abord ce qui "
                    "resservira (descriptions de tables et de colonnes, "
                    "liens, notes de fonctionnement, recettes), puis termine "
                    '; ou, s\'il n\'y a vraiment rien à retenir, renvoie '
                    'terminer avec "confirme": true.'))
                return False
        e["compte_rendu"] = rendu
        self.desc.clore_session(self.session.nom, rendu)
        self.desc.enregistrer()
        self._clore(fiche, "terminer — session close")
        return True

    # ------------------------------------------------------------------
    def _base_admise(self, base: str) -> tuple[str, str]:
        """La base, telle que le périmètre l'écrit — ou le motif du refus."""
        if not base:
            return "", ""
        perimetre = self.session.etat["perimetre"]
        for p in perimetre:
            if p.lower() == str(base).lower():
                return p, ""
        return "", (f"base « {base} » hors du périmètre validé "
                    f"({', '.join(perimetre)})")

    def _interroger(self, fiche: dict, budget: int) -> None:
        """catalogue / sql : requête validée, exécutée, résultat validé."""
        a = fiche["action"]
        nom = str(a["action"]).lower()
        titre = protocole.titre(a)
        vue = a.get("vue") if nom == "catalogue" else ""

        # ---- 1. LA REQUÊTE : garde, puis validation humaine ---------------
        if fiche["statut"] == PROPOSEE:
            veut_base = nom == "sql" or sqlserver.VUES[vue]["base"]
            base, refus = self._base_admise(a.get("base") if veut_base else "")
            if refus:
                self._clore(fiche, f"{titre} — REFUSÉE : {refus}")
                return
            params: list = []
            if nom == "catalogue":
                try:
                    sql, params = sqlserver.requete_catalogue(vue, a)
                except ValueError as x:
                    self._clore(fiche, f"{titre} — REFUSÉE (forme) : {x}")
                    return
            else:
                verdict = garde_sql.analyser(a.get("requete") or "")
                if not verdict:
                    self._journal("validation_requete", id=fiche["id"],
                                  ok=False, par="garde", motif=verdict.motif,
                                  sql=a.get("requete"))
                    self._clore(fiche, f"{titre} — REFUSÉE par la garde de "
                                       f"lecture seule : {verdict.motif}")
                    return
                sql = verdict.sql

            # Dispense de validation de la REQUÊTE, si les réglages le veulent :
            # un relevé de catalogue (rédigé par l'outil, métadonnées seules)
            # ou une requête qui ne rend que des agrégats. Le RÉSULTAT, lui,
            # s'arrête toujours devant l'humain.
            auto = self._dispense(nom, sql)
            erreur_garde = ""
            while not auto:
                decision = self._valider({
                    "genre": "requete", "id": fiche["id"], "titre": titre,
                    "nature": nom, "base": base or "master",
                    "motif": str(a.get("motif") or ""),
                    "sql": sqlserver.texte_avec_parametres(sql, params),
                    "modifiable": nom == "sql",
                    "donnees": nom == "sql" and garde_sql.lit_des_donnees(sql),
                    "erreur": erreur_garde})
                if not decision.get("ok"):
                    motif = decision.get("motif") or "sans motif"
                    self._journal("validation_requete", id=fiche["id"],
                                  ok=False, par="humain", motif=motif, sql=sql)
                    self._clore(fiche, f"{titre} — requête REFUSÉE par le "
                                       f"validateur : {motif}")
                    return
                if nom == "sql" and decision.get("sql") \
                        and decision["sql"].strip() != sql.strip():
                    # Une requête corrigée à la main repasse par la garde :
                    # l'humain aussi peut laisser passer un point-virgule.
                    verdict = garde_sql.analyser(decision["sql"])
                    if not verdict:
                        erreur_garde = verdict.motif
                        sql = decision["sql"]
                        continue
                    sql, fiche["modifiee"] = verdict.sql, True
                break
            fiche.update(sql=sql, params=params, base=base, statut=APPROUVEE,
                         auto=auto)
            self._journal("validation_requete", id=fiche["id"], ok=True,
                          par="auto" if auto else "humain", regle=auto,
                          sql=sql, params=params, base=base,
                          modifiee=bool(fiche.get("modifiee")))
            self.session.enregistrer()

        # ---- 2. L'EXÉCUTION (rejouée telle quelle après une coupure) ------
        self._dire("sql", f"exécution de {fiche['id']}…")
        plafond = (sqlserver.MAX_CATALOGUE if nom == "catalogue"
                   else int(self.reglages["max_lignes_sql"]))
        res = self.executeur.executer(fiche["sql"], fiche.get("base") or "",
                                      fiche.get("params") or [], plafond)
        self._journal("execution", id=fiche["id"], duree_s=round(res.duree_s, 2),
                      lignes=len(res.lignes), tronque=res.tronque,
                      erreur=res.erreur)
        decalage = int(a.get("decalage") or 0) if nom == "catalogue" else 0
        max_copilot = int(self.reglages["max_lignes_copilot"])

        def rendre(masques=()) -> str:
            """Le texte EXACT qui partira — c'est lui que l'humain valide."""
            if res.erreur:
                return f"ERREUR SQL : {res.erreur}"
            if nom == "catalogue":
                lignes = _masquer(res.colonnes, res.lignes, masques)
                return protocole.rendre_catalogue(vue, res.colonnes, lignes,
                                                  budget, decalage)
            return protocole.rendre_tableau(
                res.colonnes, res.lignes, budget, max_copilot, res.tronque,
                masques)

        # ---- 3. LE RÉSULTAT : validation humaine --------------------------
        decision = self._valider({
            "genre": "resultat", "id": fiche["id"], "titre": titre,
            "nature": nom, "base": fiche.get("base") or "master",
            "motif": str(a.get("motif") or ""), "sql": fiche["sql"],
            "colonnes": res.colonnes, "lignes": res.lignes,
            "tronque": res.tronque, "duree_s": res.duree_s,
            "erreur": res.erreur, "rendre": rendre,
            "auto": fiche.get("auto") or ""})
        masques =[m for m in decision.get("masques") or ()
                   if m in res.colonnes]
        if not decision.get("ok"):
            motif = decision.get("motif") or "sans motif"
            self._journal("validation_resultat", id=fiche["id"], ok=False,
                          motif=motif)
            self._clore(fiche, f"{titre} — résultat RETENU par le validateur "
                               f"(il ne t'est pas transmis) : {motif}")
            return
        texte = rendre(masques)
        entete = titre
        if res.erreur:
            entete += " — en erreur"
        else:
            entete += f" — {len(res.lignes)} ligne(s)"
            if fiche.get("modifiee"):
                entete += " · requête CORRIGÉE par le validateur : " \
                          + " ".join(fiche["sql"].split())[:300]
            if nom == "catalogue" and set(masques) - MASQUABLES:
                # Sans ses colonnes de structure, un relevé ne se range plus.
                entete += " · NON rangé dans le descripteur (colonnes de " \
                          "structure masquées par le validateur)"
            elif nom == "catalogue":
                filtre = any(a.get(k) for k in ("schema", "table", "objet"))
                bilan = self.desc.ingerer(
                    vue, fiche.get("base") or "",
                    [dict(zip(res.colonnes, l)) for l in
                     _masquer(res.colonnes, res.lignes, masques, None)],
                    fiche["id"], complet=not filtre and not res.tronque)
                self.desc.enregistrer()
                entete += f" · {bilan}"
        self._journal("validation_resultat", id=fiche["id"], ok=True,
                      masques=masques, texte=texte)
        e = self.session.etat
        e["executions"] = int(e.get("executions") or 0) + 1
        self._clore(fiche, f"{entete}\n{texte}")

    def _dispense(self, nom: str, sql: str) -> str:
        """La règle qui dispense cette requête de validation humaine, ou ""."""
        if nom == "catalogue":
            return "catalogue" if self.reglages.get("auto_catalogue") else ""
        if self.reglages.get("auto_agregats") \
                and garde_sql.que_des_agregats(sql):
            return "agregats"
        return ""

    def _valider(self, demande: dict) -> dict:
        self._dire("validation",
                   f"{demande['id']} attend ta validation "
                   f"({'requête' if demande['genre'] == 'requete' else 'résultat'})")
        decision = self.valider(demande, self._stop)
        if decision is None or self._stop.is_set():
            raise Arret()
        self._dire("marche", "analyse en cours")
        return decision

    # ------------------------------------------------------------------
    def _consulter(self, a: dict, budget: int) -> str:
        quoi = str(a.get("quoi") or "").lower()
        decalage = int(a.get("decalage") or 0)
        try:
            if quoi == "couverture":
                reste = self.desc.tables_non_decrites(str(a.get("base") or ""))
                return protocole._borner(
                    ["périmètre de la session : "
                     + self.desc.ligne_avancement(),
                     "mémoire de l'instance (toutes bases) : "
                     + self.desc.ligne_memoire()]
                    + [f"à décrire : {t}" for t in reste],
                    budget, decalage, "lignes")
            if quoi == "tables":
                # LIRE la mémoire n'interroge pas l'instance : toute base
                # qu'elle connaît se consulte, périmètre ou non.
                if not a.get("base"):
                    return "« base » manquante"
                base = self.desc.base_connue(a["base"])
                if not base:
                    return (f"base « {a['base']} » inconnue de la mémoire "
                            "(catalogue/bases pour la liste)")
                schema = str(a.get("schema") or "").lower()
                lignes = []
                with self.desc.verrou:
                    for b, s, t, table in self.desc._tables():
                        if b != base or (schema and s.lower() != schema):
                            continue
                        lignes.append(
                            f"{s}.{t} [{table.get('type')}] · "
                            f"{table.get('lignes')} lignes · "
                            f"{len(table['colonnes'])} col. relevées · "
                            f"{'décrite' if table.get('description') else 'À DÉCRIRE'}")
                return protocole._borner(lignes or ["(aucune table relevée)"],
                                         budget, decalage, "tables")
            if quoi == "table":
                texte = self.desc.fiche_table(str(a.get("nom") or
                                                  a.get("table") or ""))
                return texte if len(texte) <= budget else texte[:budget] + "…"
            if quoi == "liens":
                liens = self.desc.liens_de(
                    str(a.get("base") or ""), str(a.get("table") or ""),
                    bool(a.get("inter_base")))
                return protocole._borner(
                    [phrase_lien(l) for l in liens] or ["(aucun lien)"],
                    budget, decalage, "liens")
            if quoi == "chercher":
                trouve = self.desc.chercher(str(a.get("motif") or ""))
                return protocole._borner(trouve or ["(rien ne répond à ce "
                                                    "motif)"],
                                         budget, decalage, "résultats")
            if quoi == "homonymes":
                h = self.desc.homonymes(bool(a.get("inter_base", True)))
                return protocole._borner(h or ["(aucun nom de colonne "
                                               "partagé)"],
                                         budget, decalage, "noms")
            if quoi == "notes":
                notes = self.desc.notes_de(str(a.get("motif") or ""))
                return protocole._borner(
                    notes or ["(aucune note"
                              + (" ne répond à ce motif)" if a.get("motif")
                                 else " dans la mémoire)")],
                    budget, decalage, "notes")
            if quoi == "recettes":
                recettes = self.desc.recettes_de(str(a.get("motif") or ""))
                return protocole._borner(
                    recettes or ["(aucune recette"
                                 + (" ne répond à ce motif)" if a.get("motif")
                                    else " dans la mémoire)")],
                    budget, decalage, "recettes")
            if quoi == "recette":
                texte = self.desc.recette(str(
                    a.get("id") or a.get("nom") or a.get("titre") or ""))
                return texte if len(texte) <= budget else texte[:budget] + "…"
            if quoi == "sessions":
                return protocole._borner(
                    self.desc.sessions_passees(sauf=self.session.nom)
                    or ["(aucune session avant celle-ci)"],
                    budget, decalage, "sessions")
            if quoi == "carnet":
                return self.session.etat.get("carnet") or "(carnet vide)"
        except LookupError as x:
            return str(x)
        return ("« quoi » inconnu — attendu : couverture, tables, table, "
                "liens, chercher, homonymes, notes, recettes, recette, "
                "sessions, carnet")


def _masquer(colonnes, lignes, masques, valeur=protocole.MASQUE) -> list:
    """Les lignes, colonnes masquées remplacées — `None` pour le descripteur."""
    caches = {i for i, c in enumerate(colonnes) if c in set(masques or ())}
    if not caches:
        return lignes
    return [[valeur if i in caches else v for i, v in enumerate(l)]
            for l in lignes]


__all__ = ["Agent", "Arret", "Bloque"]
