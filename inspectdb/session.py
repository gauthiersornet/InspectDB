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
"""La SESSION — tout ce qui doit survivre à une coupure.

Copilot a un quota, et une session de navigateur casse sans prévenir : rien de
ce qui compte ne vit donc en mémoire. Un dossier par session, sous le dossier
de son instance (voir `instance.py`) :

    instances/<instance>/sessions/<nom>/
        journal.jsonl      la TRACE : chaque message envoyé, chaque réponse,
                           chaque requête, chaque décision du validateur.
                           Ajout seul, une ligne par événement, vidée sur
                           disque à chaque écriture.
        etat.json          OÙ L'ON EN EST : la directive, la phase de la
                           boucle, le message en instance, les demandes en
                           cours et leur statut, le carnet de Copilot. Écrit
                           atomiquement.
        injections.json    les consignes que l'utilisateur a glissées dans la
                           boucle et qui ne sont pas encore parties.

Le descripteur, lui, appartient à l'INSTANCE : c'est sa mémoire, que toutes
ses sessions lisent et enrichissent.

Reprendre, c'est relire `etat.json` et continuer la machine à états là où
elle s'est arrêtée — dans une conversation Copilot NEUVE, réamorcée avec
la mémoire de l'instance, la directive et le carnet.

Ce qui n'est PAS écrit : le mot de passe SQL, et les lignes brutes des
résultats. Le journal ne garde d'un résultat que ce qui est parti chez
Copilot, c'est-à-dire ce que le validateur a laissé passer.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Iterator, Optional

from .descripteur import Descripteur
from .disque import ecrire_atomique

RACINE_DEFAUT = Path(__file__).resolve().parent.parent / "sessions"

# Les phases de la boucle. Elles sont PERSISTÉES : c'est par elles qu'une
# reprise sait quoi faire en premier.
A_ENVOYER = "a_envoyer"        # un message attend de partir chez Copilot
ATTENTE = "attente"            # il est parti, la réponse n'est pas lue
TRAITEMENT = "traitement"      # la réponse est lue, ses demandes sont en cours
TERMINE = "termine"

REGLAGES_DEFAUT = {
    "max_actions": 3,              # demandes par réponse de Copilot
    "max_message": 12000,          # signes par message envoyé
    "max_lignes_sql": 200,         # lignes rapatriées par requête libre
    "max_lignes_copilot": 50,      # lignes d'un résultat montrées à Copilot
    "delai_requete_s": 30,
    "delai_reponse_s": 240,
    "tours_par_conversation": 40,  # 0 = ne jamais repartir de soi-même
    "fenetre_visible": True,
    "conversation_temporaire": True,
    # Requêtes exécutées SANS validation préalable (le résultat reste validé) :
    "auto_catalogue": True,        # les relevés de catalogue prédéfinis
    "auto_agregats": True,         # les requêtes qui ne rendent que des agrégats
    "profil_edge": "profils_navigateur/copilot",
}


def horodatage() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def nom_valide(nom: str) -> str:
    """Un nom de dossier sûr, tiré de ce que l'utilisateur a tapé."""
    propre = re.sub(r"[^\w.\-]+", "_", (nom or "").strip(), flags=re.U)
    return propre.strip("._")[:60]


def lister(racine: Path = RACINE_DEFAUT) -> list[str]:
    if not racine.is_dir():
        return []
    return sorted((d.name for d in racine.iterdir()
                   if (d / "etat.json").is_file()), reverse=True)


class Session:
    def __init__(self, dossier: Path,
                 descripteur: Optional[Descripteur] = None):
        """`descripteur` : la mémoire de l'INSTANCE, quand la session en a
        une (`instance.Instance.session`). Sans lui, la session tient son
        propre descripteur dans son dossier."""
        self.dossier = Path(dossier)
        self.dossier.mkdir(parents=True, exist_ok=True)
        self.nom = self.dossier.name
        self._verrou = threading.RLock()
        self._chemin_etat = self.dossier / "etat.json"
        self._chemin_journal = self.dossier / "journal.jsonl"
        self._chemin_injections = self.dossier / "injections.json"
        self.partage = descripteur is not None
        self.descripteur = descripteur if self.partage \
            else Descripteur(self.dossier / "descripteur.json")
        if self.partage:
            self.descripteur.origine = self.nom
        self.neuve = not self._chemin_etat.is_file()
        self.etat: dict = self._etat_neuf()
        if not self.neuve:
            lu = json.loads(self._chemin_etat.read_text(encoding="utf-8"))
            self.etat.update(lu)
            self.etat["reglages"] = {**REGLAGES_DEFAUT,
                                     **(lu.get("reglages") or {})}
            # Le périmètre de l'ÉTAT fait foi : un descripteur encore jamais
            # écrit (aucun relevé avant la coupure) renaîtrait vide, sans
            # périmètre — et une analyse vide se laisserait « terminer ».
            if self.etat["perimetre"]:
                self.descripteur.definir_perimetre(self.etat["perimetre"])
        self._seq = self._dernier_numero()

    @staticmethod
    def _etat_neuf() -> dict:
        return {
            "version": 1, "cree_le": horodatage(), "maj_le": horodatage(),
            "connexion": {}, "perimetre": [], "contexte": "",
            # Ce que l'utilisateur attend de CETTE session. Vide : Copilot
            # explore l'instance et enrichit sa mémoire.
            "directive": "", "compte_rendu": "",
            # Le prompt système du compte (coffre), tel qu'il vaut au dernier
            # départ. Vide : celui par défaut (`protocole.PROMPT_DEFAUT`).
            "prompt": "",
            "reglages": dict(REGLAGES_DEFAUT),
            "phase": A_ENVOYER,
            "sortant": "",            # le message en instance d'envoi
            "actions": [],            # les demandes de la réponse en cours
            "etape": 0,               # compteur des étiquettes E0001…
            "tours": 0,               # allers-retours avec Copilot, au total
            "conversation": {"numero": 0, "tours": 0},
            "carnet": "",
            "historique": [],         # titres des dernières étapes
            "relances": 0,            # réponses consécutives sans demande
            "executions": 0,          # résultats rendus à Copilot
            "consignations": 0,       # consignations retenues par la mémoire
        }

    # ------------------------------------------------------------------
    def enregistrer(self) -> None:
        """Écriture ATOMIQUE de l'état : jamais de fichier à moitié écrit."""
        with self._verrou:
            self.etat["maj_le"] = horodatage()
            ecrire_atomique(self._chemin_etat, json.dumps(
                self.etat, ensure_ascii=False, indent=1))

    def definir_perimetre(self, bases: list) -> None:
        """Les bases que Copilot peut interroger — état ET descripteur, écrits
        tous les deux : c'est sur ce périmètre que se juge la couverture."""
        self.etat["perimetre"] = list(bases)
        self.descripteur.definir_perimetre(self.etat["perimetre"])
        self.descripteur.enregistrer()
        self.enregistrer()

    def prochaine_etape(self) -> str:
        with self._verrou:
            self.etat["etape"] += 1
            return f"E{self.etat['etape']:04d}"

    def retenir(self, ident: str, titre: str, issue: str) -> None:
        """Une ligne d'historique — rejouée à Copilot lors d'une reprise."""
        h = self.etat["historique"]
        h.append(f"{ident} {titre} → {issue}")
        del h[:-25]

    # ------------------------------------------------------------------
    # Le journal — ajout seul
    # ------------------------------------------------------------------
    def _dernier_numero(self) -> int:
        n = 0
        for ev in self.lire_journal():
            n = max(n, int(ev.get("n") or 0))
        return n

    def journal(self, genre: str, **champs: Any) -> dict:
        """Écrit un événement et le REND (l'interface l'affiche tel quel)."""
        with self._verrou:
            self._seq += 1
            ev = {"n": self._seq, "t": horodatage(), "type": genre, **champs}
            with open(self._chemin_journal, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            return ev

    # ------------------------------------------------------------------
    # Les consignes INJECTÉES par l'utilisateur en cours de boucle
    # ------------------------------------------------------------------
    # Elles vivent dans leur propre fichier, sous verrou : l'interface les
    # dépose depuis SON fil pendant que l'agent écrit `etat.json` depuis le
    # sien, et deux fils ne doivent jamais écrire le même document.
    def _lire_injections(self) -> list:
        try:
            return json.loads(self._chemin_injections.read_text("utf-8"))
        except (OSError, ValueError):
            return []

    def injecter(self, texte: str) -> Optional[dict]:
        """Met une consigne en attente : elle partira avec le PROCHAIN message
        envoyé à Copilot. Rend l'événement de journal, ou `None` si vide."""
        texte = (texte or "").strip()
        if not texte:
            return None
        with self._verrou:
            ev = self.journal("injection", texte=texte)
            attente = self._lire_injections()
            attente.append({"n": ev["n"], "texte": texte})
            ecrire_atomique(self._chemin_injections,
                            json.dumps(attente, ensure_ascii=False, indent=1))
            return ev

    def injections(self) -> list[dict]:
        with self._verrou:
            return self._lire_injections()

    def injections_livrees(self, numeros: list) -> None:
        """Copilot a répondu au message qui les portait : elles sont dites."""
        with self._verrou:
            reste = [i for i in self._lire_injections()
                     if i["n"] not in set(numeros)]
            ecrire_atomique(self._chemin_injections,
                            json.dumps(reste, ensure_ascii=False, indent=1))

    def lire_journal(self) -> Iterator[dict]:
        if not self._chemin_journal.is_file():
            return
        with open(self._chemin_journal, encoding="utf-8") as f:
            for ligne in f:
                ligne = ligne.strip()
                if not ligne:
                    continue
                try:
                    yield json.loads(ligne)
                except json.JSONDecodeError:
                    # Une dernière ligne coupée par un arrêt brutal : elle
                    # n'invalide pas ce qui la précède.
                    continue


def ouvrir(nom: str, racine: Path = RACINE_DEFAUT) -> Session:
    return Session(Path(racine) / nom_valide(nom))


def nom_par_defaut(serveur: str) -> str:
    return nom_valide(f"{_dt.datetime.now():%Y%m%d-%H%M}_{serveur or 'instance'}")


__all__ = ["Session", "ouvrir", "lister", "nom_valide", "nom_par_defaut",
           "REGLAGES_DEFAUT", "RACINE_DEFAUT", "A_ENVOYER", "ATTENTE",
           "TRAITEMENT", "TERMINE", "horodatage"]
