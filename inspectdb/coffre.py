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
"""Le COFFRE — le magasin des comptes d'accès aux instances.

Un fichier KeePass (`.kdbx`, KDBX 4, AES-256, Argon2), comme dans I.V.A. :

    coffre/inspectdb.kdbx   le coffre
    coffre/inspectdb.key    son fichier clé (64 octets tirés au hasard)

Son mot de passe maître est **l'identifiant du poste** (`id_du_pc()`), que
l'outil affiche. Un coffre est donc fait POUR un poste : il s'ouvre là, avec
son fichier clé, et nulle part ailleurs. Pour équiper un collègue, on lui
fabrique le sien (`Coffre.copie_pour`) à partir de l'identifiant que SON
outil lui affiche, et on lui remet le coffre et le fichier clé ensemble.

S'il n'y a pas de coffre, l'outil en crée un, vide, pour ce poste.

Un COMPTE du coffre = une instance proposée dans la liste de l'outil :

    identifiant     le nom affiché dans la liste (le titre de l'entrée) — et
                    le nom du dossier où s'accumule la mémoire de l'instance
    URL             l'adresse du serveur SQL
    login           le compte SQL — vide : authentification Windows
    mot de passe    celui du compte SQL
    prompt système  ce que Copilot reçoit en tout premier pour CETTE base
                    (propriété `prompt_systeme`) — absent : celui par défaut

Les comptes se créent, se modifient et se suppriment DANS l'outil
(`Coffre.enregistrer`, `Coffre.supprimer`). **Un mot de passe entré n'en
ressort plus** : rien ici ne le rend à l'écran, et la fenêtre ne le charge
jamais dans un champ.

**Ce que le coffre ne fait pas.** L'identifiant du poste n'est pas un
secret : c'est le fichier clé qui en est un. Qui détient le coffre, sa clé
et l'identifiant du poste peut l'ouvrir dans KeePass et y lire les mots de
passe. Les comptes SQL doivent donc rester des comptes de lecture seule, et
le dossier `coffre/` ne pas traîner.

    python -m inspectdb.coffre id                 # l'identifiant de ce poste
    python -m inspectdb.coffre creer              # un coffre vide pour ce poste
    python -m inspectdb.coffre creer --pour <id> --dossier <où>
"""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from . import protocole, sqlserver

logger = logging.getLogger("inspectdb.coffre")

PROJET = Path(__file__).resolve().parent.parent
DOSSIER_DEFAUT = PROJET / "coffre"
NOM_COFFRE = "inspectdb.kdbx"
NOM_CLE = "inspectdb.key"

OCTETS_CLE = 64
ID_MIN = 8                  # un identifiant de poste plus court est une faute
IDENT_MAX = 80              # de frappe, pas un identifiant
# Ce qu'une adresse ou un login ne peut pas contenir : ces signes
# découperaient la chaîne de connexion ODBC.
INTERDITS = set(";{}=\r\n\t\0")
# Où une entrée garde le prompt système de son compte, quand il n'est pas
# celui par défaut.
PROPRIETE_PROMPT = "prompt_systeme"


class CoffreIndisponible(Exception):
    """Le coffre ne se crée pas, ne s'ouvre pas, ou ne s'écrit pas."""


class CompteRefuse(ValueError):
    """Ce compte ne peut pas être enregistré tel quel — le message dit
    pourquoi, et peut s'afficher."""


# ----------------------------------------------------------------------
# L'identifiant du poste
# ----------------------------------------------------------------------
def normaliser_id(texte: str) -> str:
    """Un identifiant de poste tel qu'il sert de maître : sans espaces ni
    accolades, en majuscules — recopié à la main ou collé, il reste le même."""
    return "".join(str(texte or "").split()).strip("{}").upper()


def id_du_pc() -> str:
    """L'identifiant de CE poste : le `MachineGuid` que Windows tire au
    hasard à l'installation (il ne suit ni le nom du poste ni l'utilisateur).
    À défaut — hors Windows —, le nom du poste."""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as cle:
            lu = normaliser_id(winreg.QueryValueEx(cle, "MachineGuid")[0])
        if len(lu) >= ID_MIN:
            return lu
    except Exception:                                         # noqa: BLE001
        pass
    import platform
    lu = normaliser_id(platform.node())
    if len(lu) < ID_MIN:
        lu = (lu + "-INSPECTDB")[:max(ID_MIN, len(lu) + 10)]
    return lu


# ----------------------------------------------------------------------
# Un compte
# ----------------------------------------------------------------------
@dataclass
class Connexion:
    """Un compte du coffre. Le mot de passe n'est jamais dans son `repr`,
    et ne sert qu'à ouvrir la connexion."""
    libelle: str                        # l'identifiant affiché
    cle: str = ""                       # l'UUID de l'entrée : stable si le
    serveur: str = ""                   # titre change
    utilisateur: str = ""
    mot_de_passe: str = field(default="", repr=False)
    driver: str = ""
    # Le prompt système propre à ce compte ; vide : celui par défaut.
    prompt: str = field(default="", repr=False)

    @property
    def authentification(self) -> str:
        return "sql" if self.utilisateur else "windows"

    @property
    def prompt_effectif(self) -> str:
        """Ce que Copilot recevra en premier pour ce compte."""
        return protocole.prompt_effectif(self.prompt)

    @property
    def a_mot_de_passe(self) -> bool:
        return bool(self.mot_de_passe)

    def parametres(self) -> sqlserver.Parametres:
        return sqlserver.Parametres(
            serveur=self.serveur, authentification=self.authentification,
            utilisateur=self.utilisateur, mot_de_passe=self.mot_de_passe,
            driver=self.driver, libelle=self.libelle)


def _propre(ident: str) -> str:
    return " ".join(str(ident or "").split())


def prompt_a_garder(prompt: str) -> str:
    """Ce qu'il faut ÉCRIRE au coffre pour ce prompt : rien s'il est vide ou
    s'il est celui par défaut — le compte suivra alors le défaut, même s'il
    évolue."""
    texte = str(prompt or "").replace("\r\n", "\n").strip()
    return "" if texte == protocole.PROMPT_DEFAUT.strip() else texte


def _lire_propriete(entree, cle: str) -> str:
    try:
        return str(entree.get_custom_property(cle) or "")
    except Exception:                                         # noqa: BLE001
        return ""


def _poser_propriete(entree, cle: str, valeur: str) -> None:
    if valeur:
        entree.set_custom_property(cle, valeur)
    elif _lire_propriete(entree, cle):
        entree.delete_custom_property(cle)


def _pykeepass():
    try:
        import pykeepass
        return pykeepass
    except Exception as e:                                    # noqa: BLE001
        raise CoffreIndisponible(
            f"pykeepass n'est pas installé (pip install pykeepass) : {e}"
        ) from None


def _creer(fichier: Path, cle: Path, id_pc: str,
           comptes: Iterable[Connexion] = ()) -> list[str]:
    fichier, cle = Path(fichier), Path(cle)
    id_pc = normaliser_id(id_pc) if id_pc else id_du_pc()
    if len(id_pc) < ID_MIN:
        raise CoffreIndisponible(
            f"« {id_pc} » n'est pas un identifiant de poste (au moins "
            f"{ID_MIN} signes) : recopie celui que l'outil affiche sur le "
            "poste destinataire.")
    for chemin in (fichier, cle):
        if chemin.exists():
            raise CoffreIndisponible(
                f"« {chemin} » existe déjà — on n'écrase ni un coffre ni sa "
                "clé. Choisis un autre dossier, ou retire toi-même ces deux "
                "fichiers.")
    kpm = _pykeepass()
    comptes = list(comptes)
    faits: list[Path] = []
    try:
        fichier.parent.mkdir(parents=True, exist_ok=True)
        cle.parent.mkdir(parents=True, exist_ok=True)
        cle.write_bytes(secrets.token_bytes(OCTETS_CLE))
        faits.append(cle)
        kp = kpm.create_database(str(fichier), password=id_pc,
                                 keyfile=str(cle))
        faits.append(fichier)
        for c in comptes:
            e = kp.add_entry(kp.root_group, c.libelle, c.utilisateur,
                             c.mot_de_passe, url=c.serveur,
                             force_creation=True)
            if c.driver:
                e.set_custom_property("driver", c.driver)
            _poser_propriete(e, PROPRIETE_PROMPT, prompt_a_garder(c.prompt))
        kp.save()
        # On ne rend la main que si le coffre SE ROUVRE avec ce qu'on écrit.
        relu = kpm.PyKeePass(str(fichier), password=id_pc, keyfile=str(cle))
        if len(relu.entries) != len(comptes):
            raise CoffreIndisponible("le coffre créé ne se relit pas")
    except Exception as e:                                    # noqa: BLE001
        for chemin in faits:                # rien d'à moitié fait
            try:
                chemin.unlink()
            except OSError:
                pass
        if isinstance(e, CoffreIndisponible):
            raise
        raise CoffreIndisponible(
            f"création impossible : {type(e).__name__}") from None
    return [f"coffre créé pour le poste {id_pc} : {fichier}",
            f"fichier clé : {cle} ({OCTETS_CLE} octets aléatoires)",
            (f"{len(comptes)} compte(s) : "
             + ", ".join(c.libelle for c in comptes)) if comptes
            else "aucun compte encore : ils se créent dans l'outil"]


def creer(dossier: Path = DOSSIER_DEFAUT, id_pc: str = "",
          comptes: Iterable[Connexion] = ()) -> list[str]:
    """Crée un coffre et son fichier clé dans `dossier`, POUR le poste
    `id_pc` (ce poste, par défaut). **N'écrase jamais.** Rend ce qui a été
    fait, en clair."""
    dossier = Path(dossier)
    return _creer(dossier / NOM_COFFRE, dossier / NOM_CLE, id_pc, comptes)


class Coffre:
    """Le `.kdbx` : on y lit les comptes pour se connecter, on y écrit pour
    les créer, les modifier, les supprimer."""

    def __init__(self, fichier: Path, cle: Optional[Path] = None):
        self.fichier = Path(fichier)
        self.cle = Path(cle) if cle else None
        self._kp = None
        # Pourquoi il est fermé, tel qu'on peut le dire à l'écran.
        self.motif = "le coffre n'est pas ouvert"

    @property
    def ouvert(self) -> bool:
        return self._kp is not None

    def oublier(self) -> None:
        self._kp = None
        self.motif = "le coffre n'est pas ouvert"

    def _ferme(self, motif: str) -> tuple[bool, str]:
        self._kp, self.motif = None, motif
        return False, motif

    def ouvrir(self, maitre: str = "") -> tuple[bool, str]:
        """Ouvre le coffre avec l'identifiant de ce poste (ou `maitre`, pour
        les bancs). Le motif d'un refus ne distingue pas « fait pour un autre
        poste » de « fichier abîmé »."""
        try:
            kpm = _pykeepass()
        except CoffreIndisponible as e:
            return self._ferme(str(e))
        if not self.fichier.is_file():
            return self._ferme(f"aucun coffre à « {self.fichier} »")
        if self.cle is not None and not self.cle.is_file():
            return self._ferme(f"fichier clé introuvable : « {self.cle} »")
        maitre = normaliser_id(maitre) if maitre else id_du_pc()
        try:
            self._kp = kpm.PyKeePass(
                str(self.fichier), password=maitre,
                keyfile=str(self.cle) if self.cle else None)
        except Exception as e:                                # noqa: BLE001
            logger.info("coffre : ouverture refusée (%s)", type(e).__name__)
            return self._ferme(
                "ce coffre ne s'ouvre pas sur ce poste — il a été fait pour "
                "un autre poste, son fichier clé n'est pas le bon, ou il est "
                "abîmé")
        self.motif = ""
        return True, f"coffre ouvert — {len(self.libelles())} compte(s)"

    def recharger(self) -> tuple[bool, str]:
        """Relit le fichier : ce qui a changé dehors (KeePass) apparaît sans
        relancer l'outil."""
        if self._kp is None:
            return False, self.motif
        try:
            self._kp.reload()
        except Exception as e:                                # noqa: BLE001
            logger.info("coffre : relecture refusée (%s)", type(e).__name__)
            return self._ferme("le coffre ne se relit plus — fichier "
                               "déplacé, abîmé, ou refait pour un autre poste")
        return True, f"coffre relu — {len(self.libelles())} compte(s)"

    # ------------------------------------------------------------------
    # Lire
    # ------------------------------------------------------------------
    def _entrees(self) -> list:
        """Les entrées vivantes : ni la corbeille, ni l'historique."""
        kp = self._kp
        if kp is None:
            return []
        corbeille = getattr(kp, "recyclebin_group", None)
        jete = corbeille.uuid if corbeille is not None else None
        out = []
        for e in kp.entries:
            g, dehors = e.group, False
            while g is not None and jete is not None:
                if g.uuid == jete:
                    dehors = True
                    break
                g = g.parentgroup
            if not dehors:
                out.append(e)
        return out

    def connexions(self, toutes: bool = False) -> list[Connexion]:
        """Les comptes proposés : les entrées qui ont une URL, triées par
        identifiant (`toutes` : même sans URL, pour les compléter). Deux
        titres identiques — posés à la main dans KeePass — sont numérotés :
        choisir « le mauvais des deux » ne doit pas arriver en silence."""
        out, vus = [], {}
        for e in sorted((e for e in self._entrees()
                         if toutes or (e.url or "").strip()),
                        key=lambda e: ((e.title or "").lower(), str(e.uuid))):
            titre = _propre(e.title) or "(sans titre)"
            vus[titre.lower()] = n = vus.get(titre.lower(), 0) + 1
            out.append(Connexion(
                libelle=titre if n == 1 else f"{titre} ({n})",
                cle=str(e.uuid), serveur=(e.url or "").strip(),
                utilisateur=(e.username or "").strip(),
                mot_de_passe=e.password or "",
                driver=_lire_propriete(e, "driver").strip(),
                prompt=_lire_propriete(e, PROPRIETE_PROMPT).strip()))
        return out

    def libelles(self) -> list[str]:
        return [c.libelle for c in self.connexions()]

    def connexion(self, libelle: str) -> Optional[Connexion]:
        return next((c for c in self.connexions() if c.libelle == libelle),
                    None)

    def trouver(self, ident: str) -> Optional[Connexion]:
        """Le compte qui porte cet identifiant — la casse et les espaces ne
        font pas deux comptes."""
        voulu = _propre(ident).lower()
        if not voulu:
            return None
        return next((c for c in self.connexions(toutes=True)
                     if c.libelle.lower() == voulu), None)

    # ------------------------------------------------------------------
    # Écrire
    # ------------------------------------------------------------------
    def _entree(self, cle: str):
        return next((e for e in self._entrees() if str(e.uuid) == cle), None)

    def _ecrire(self) -> None:
        """Enregistre : dans un fichier voisin d'abord, RELU avant de prendre
        la place du coffre. Un échec laisse le coffre comme il était, sur le
        disque et en mémoire."""
        kp = self._kp
        neuf = self.fichier.with_name(self.fichier.name + ".neuf")
        try:
            kp.save(filename=str(neuf))
            _pykeepass().PyKeePass(str(neuf), password=kp.password,
                                   keyfile=kp.keyfile)
            os.replace(neuf, self.fichier)
        except Exception as e:                                # noqa: BLE001
            logger.info("coffre : écriture refusée (%s)", type(e).__name__)
            for reste in (neuf, neuf.with_suffix(".tmp")):
                try:
                    reste.unlink()
                except OSError:
                    pass
            self.recharger()            # oublie la modification non écrite
            raise CoffreIndisponible(
                "le coffre n'a pas pu être enregistré (fichier en lecture "
                "seule, ou ouvert ailleurs ?) — rien n'a été changé") from None

    def controler(self, ident: str, serveur: str, utilisateur: str = "",
                  mot_de_passe: Optional[str] = None,
                  prompt: Optional[str] = None) -> Optional[Connexion]:
        """Dit si ce compte peut s'enregistrer (`CompteRefuse` sinon), et
        rend le compte EXISTANT de même identifiant — None : ce sera une
        création."""
        if self._kp is None:
            raise CoffreIndisponible(self.motif)
        ident, serveur = _propre(ident), str(serveur or "").strip()
        utilisateur = str(utilisateur or "").strip()
        if not ident:
            raise CompteRefuse("Donne un identifiant au compte : c'est le "
                               "nom affiché dans la liste des bases.")
        if len(ident) > IDENT_MAX:
            raise CompteRefuse(f"Identifiant trop long ({IDENT_MAX} signes "
                               "au plus).")
        if not serveur:
            raise CompteRefuse("Donne l'URL du serveur SQL.")
        for quoi, valeur in (("L'URL", serveur), ("Le login", utilisateur)):
            if INTERDITS & set(valeur):
                raise CompteRefuse(f"{quoi} ne peut contenir ni « ; », ni "
                                   "« = », ni accolade.")
        if prompt is not None \
                and len(prompt_a_garder(prompt)) > protocole.PROMPT_MAX:
            raise CompteRefuse(
                f"Prompt système trop long ({len(prompt_a_garder(prompt))} "
                f"signes, {protocole.PROMPT_MAX} au plus) : avec le mode "
                "d'emploi de l'outil, il doit tenir dans un message.")
        existant = self.trouver(ident)
        if utilisateur and not mot_de_passe and not (
                existant is not None and existant.a_mot_de_passe):
            raise CompteRefuse(
                "Ce compte n'a pas encore de mot de passe : saisis-le."
                if existant is not None else
                "Nouveau compte : le mot de passe est obligatoire.")
        return existant

    def enregistrer(self, ident: str, serveur: str, utilisateur: str = "",
                    mot_de_passe: Optional[str] = None,
                    prompt: Optional[str] = None) -> str:
        """Crée le compte `ident`, ou le MODIFIE s'il existe déjà. Rend
        « cree » ou « modifie ».

        À la modification, un `mot_de_passe` vide ou None garde celui du
        coffre ; à la création, il est obligatoire (sauf login vide :
        authentification Windows, sans mot de passe).

        `prompt` — le prompt système du compte. None : on n'y touche pas.
        Vide, ou identique à celui par défaut : le compte suit le défaut."""
        existant = self.controler(ident, serveur, utilisateur, mot_de_passe,
                                  prompt)
        serveur = str(serveur).strip()
        utilisateur = str(utilisateur or "").strip()
        if existant is None:
            e = self._kp.add_entry(
                self._kp.root_group, _propre(ident), utilisateur,
                (mot_de_passe or "") if utilisateur else "", url=serveur,
                force_creation=True)
            if prompt is not None:
                _poser_propriete(e, PROPRIETE_PROMPT,
                                 prompt_a_garder(prompt))
            fait = "cree"
        else:
            e = self._entree(existant.cle)
            e.url, e.username = serveur, utilisateur
            if not utilisateur:
                e.password = ""        # Windows : pas de mot de passe à garder
            elif mot_de_passe:
                e.password = mot_de_passe
            if prompt is not None:
                _poser_propriete(e, PROPRIETE_PROMPT,
                                 prompt_a_garder(prompt))
            try:
                e.touch(modify=True)
            except Exception:                                 # noqa: BLE001
                pass
            fait = "modifie"
        self._ecrire()
        return fait

    def supprimer(self, ident: str) -> bool:
        """Retire le compte du coffre, pour de bon (pas de corbeille : un mot
        de passe supprimé ne doit pas y rester). Faux s'il n'existait pas."""
        if self._kp is None:
            raise CoffreIndisponible(self.motif)
        existant = self.trouver(ident)
        if existant is None:
            return False
        self._kp.delete_entry(self._entree(existant.cle))
        self._ecrire()
        return True

    def copie_pour(self, id_pc: str, dossier: Path,
                   libelles: Optional[Iterable[str]] = None) -> list[str]:
        """Fabrique, dans `dossier`, un coffre POUR UN AUTRE POSTE — celui
        dont l'identifiant est `id_pc` — avec son propre fichier clé et les
        comptes choisis (tous, par défaut). À remettre ensemble."""
        if self._kp is None:
            raise CoffreIndisponible(self.motif)
        voulus = None if libelles is None else set(libelles)
        comptes = [c for c in self.connexions()
                   if voulus is None or c.libelle in voulus]
        return creer(Path(dossier), id_pc, comptes)


def par_defaut(creer_au_besoin: bool = False) -> Optional[Coffre]:
    """Le coffre du paquet. `INSPECTDB_COFFRE` et `INSPECTDB_CLE` le
    désignent ailleurs. S'il n'existe pas : None — ou, `creer_au_besoin`, un
    coffre vide créé pour ce poste."""
    fichier = Path(os.environ.get("INSPECTDB_COFFRE")
                   or DOSSIER_DEFAUT / NOM_COFFRE)
    cle = Path(os.environ.get("INSPECTDB_CLE") or fichier.with_name(NOM_CLE))
    coffre = Coffre(fichier, cle)
    if not fichier.is_file():
        if not creer_au_besoin:
            return None
        try:
            _creer(fichier, cle, "")
            logger.info("coffre : aucun coffre — un coffre vide a été créé "
                        "pour ce poste")
        except CoffreIndisponible as e:
            coffre.motif = str(e)
    return coffre


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(
        prog="python -m inspectdb.coffre",
        description="Le coffre KeePass des comptes d'accès d'InspectDB.")
    sous = p.add_subparsers(dest="commande", required=True)
    sous.add_parser("id", help="affiche l'identifiant de ce poste")
    c = sous.add_parser("creer", help="crée un coffre vide et son fichier "
                                      "clé ; n'écrase jamais")
    c.add_argument("--dossier", default=str(DOSSIER_DEFAUT),
                   help="où poser le coffre et sa clé")
    c.add_argument("--pour", default="", metavar="ID",
                   help="l'identifiant du poste destinataire (ce poste, par "
                        "défaut)")
    a = p.parse_args(argv)
    if a.commande == "id":
        print(id_du_pc())
        return 0
    try:
        for ligne in creer(Path(a.dossier), a.pour):
            print(ligne)
    except CoffreIndisponible as e:
        print(f"échec : {e}")
        return 1
    return 0


__all__ = ["Coffre", "Connexion", "CoffreIndisponible", "CompteRefuse",
           "creer", "par_defaut", "id_du_pc", "normaliser_id",
           "prompt_a_garder", "PROPRIETE_PROMPT"]

if __name__ == "__main__":
    raise SystemExit(main())
