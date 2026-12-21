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
"""L'INSTANCE — un dossier par serveur SQL, et sa mémoire.

Une session passe ; l'instance reste. Tout ce que Copilot établit sur une
instance — le rôle des tables, les liens, les règles de gestion, les requêtes
qui marchent — est rangé dans le dossier de CETTE instance et relu au départ
de chaque session suivante. Plus on la travaille, mieux elle est connue :

    instances/<instance>/
        descripteur.json    la MÉMOIRE : structure, liens, notes, recettes,
                            registre des sessions. Partagée par toutes les
                            sessions de l'instance.
        structure/          la même structure, versée en fichiers lisibles :
                            `_instance.md` (vue d'ensemble) et un `<BASE>.md`
                            par base explorée. Réécrits quand la mémoire
                            change.
        contexte.txt        ce que TU sais de l'instance, redit à chaque
                            session.
        instance.json       le serveur, tel qu'il a été saisi — ou, quand la
                            connexion vient du coffre, le libellé de son
                            entrée et son identifiant, sans l'adresse.
        sauvegardes/        une copie de la mémoire à chaque départ de
                            session (les dernières sont gardées) : une session
                            ratée ne peut pas l'abîmer sans retour.
        sessions/<nom>/     la trace et l'état d'UNE session (journal.jsonl,
                            etat.json, injections.json).

Le dossier porte l'IDENTIFIANT DU COMPTE au coffre, tel qu'il y est écrit
(`nom_dossier`, `rattacher`) : même compte, même mémoire. Sans coffre, il est
choisi par le nom du serveur saisi à la connexion (`nom_instance`).
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import shutil
from pathlib import Path
from typing import Optional

from . import session as ss
from .descripteur import Descripteur
from .disque import ecrire_atomique

RACINE_DEFAUT = Path(__file__).resolve().parent.parent / "instances"
SAUVEGARDES_GARDEES = 10


def nom_instance(serveur: str) -> str:
    """Le nom de dossier d'une instance, tiré du serveur saisi."""
    s = (serveur or "").strip().lower()
    if s.startswith("simulation"):
        return "simulation"
    s = re.sub(r"^(tcp|np|lpc):", "", s)
    s = re.sub(r"\s*,\s*1433$", "", s)       # le port par défaut ne dit rien
    return ss.nom_valide(s) or "instance"


_RESERVES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10)}


def nom_dossier(ident: str) -> str:
    """Le nom de dossier d'une instance du COFFRE : l'identifiant de son
    compte, tel qu'il est écrit. Seuls les signes qu'un nom de dossier ne
    porte pas sont remplacés (« Easily — PROD » → `Easily_PROD`)."""
    nom = ss.nom_valide(" ".join(str(ident or "").split())).rstrip("._ ")
    if not nom:
        return "instance"
    if nom.split(".")[0].upper() in _RESERVES:    # CON, NUL… : pas un dossier
        nom = "instance_" + nom
    return nom


def _reel(racine: Path, nom: str) -> Optional[Path]:
    """Le dossier de ce nom tel qu'il est écrit SUR LE DISQUE : Windows ne
    distingue pas la casse, le nom qu'on lit dans l'explorateur, si."""
    racine = Path(racine)
    if not racine.is_dir():
        return None
    bas = nom.lower()
    return next((d for d in sorted(racine.iterdir())
                 if d.is_dir() and d.name.lower() == bas), None)


def _fiche(dossier: Path) -> dict:
    """`instance.json` d'un dossier, ou rien."""
    try:
        lu = json.loads((Path(dossier) / "instance.json").read_text("utf-8"))
        return lu if isinstance(lu, dict) else {}
    except (OSError, ValueError):
        return {}


def rattacher(racine: Path, libelle: str, entree: str,
              serveur: str = "", vivantes: Optional[set] = None) -> Path:
    """Le dossier de l'instance que désigne un COMPTE DU COFFRE.

    Le dossier — celui que Copilot enrichit — porte l'IDENTIFIANT du compte
    (`nom_dossier`), et `instance.json` retient l'entrée qui le tient
    (`entree`, l'UUID KeePass) — renommer l'entrée ne perd donc pas sa
    mémoire, le dossier suit.

    Une mémoire d'avant le coffre, rangée sous le nom du serveur, est
    ADOPTÉE : renommée au libellé, et sa fiche réécrite sans l'adresse. Rien
    d'autre n'y est touché. Rend le dossier — qui n'existe pas encore si
    l'instance n'a jamais servi.

    `vivantes` — les identifiants des entrées que le coffre tient encore :
    un dossier au libellé voulu dont l'entrée n'existe PLUS (compte supprimé
    puis recréé sous le même identifiant) est repris, sa mémoire avec.
    """
    racine = Path(racine)
    voulu = racine / nom_dossier(libelle)
    tenu = None
    if entree and racine.is_dir():
        tenu = next((d for d in sorted(racine.iterdir())
                     if d.is_dir() and _fiche(d).get("entree") == entree),
                    None)
    if tenu is None and serveur:
        ancien = _reel(racine, nom_instance(serveur))
        if ancien is not None and not _fiche(ancien).get("entree"):
            tenu = ancien
    if tenu is None:
        la = _reel(racine, voulu.name)
        if la is not None:
            tenue_par = _fiche(la).get("entree")
            if not tenue_par or (vivantes is not None
                                 and tenue_par not in vivantes):
                tenu = la
    if tenu is None:
        # Jamais servie : son dossier sera créé au départ d'une session. Un
        # dossier du même nom tenu par une AUTRE entrée n'est pas le sien.
        # (À la casse près : « Easily » et « easily » sont le même dossier
        # sous Windows, et doivent le rester ailleurs.)
        libre, n = voulu, 1
        while libre.exists() or _reel(racine, libre.name) is not None:
            n += 1
            libre = voulu.with_name(f"{voulu.name}_{n}")
        return libre
    if tenu.name != voulu.name and (
            tenu.name.lower() == voulu.name.lower()     # seule la casse change
            or not voulu.exists()):
        try:
            tenu.rename(voulu)
            tenu = voulu
        except OSError:
            pass                  # un fichier ouvert ailleurs : on garde le nom
    fiche = _fiche(tenu)
    neuve = {"libelle": libelle, "entree": entree,
             "creee_le": fiche.get("creee_le") or ss.horodatage()}
    if fiche != neuve:
        try:
            ecrire_atomique(tenu / "instance.json", json.dumps(
                neuve, ensure_ascii=False, indent=1))
        except OSError:
            pass
    return tenu


def oublier(racine: Path, dossier: Path, entree: str) -> tuple[bool, str]:
    """Supprime le dossier d'une instance du coffre — sa mémoire, sa
    structure, ses sessions et leurs traces — quand son COMPTE est supprimé.

    Ne supprime qu'un dossier posé DIRECTEMENT sous `racine` et tenu par
    l'entrée `entree` (`instance.json`) : jamais la racine, jamais le dossier
    d'un autre compte. Rend `(fait, motif)` — `fait` est vrai aussi quand il
    n'y avait rien à supprimer."""
    racine, dossier = Path(racine), Path(dossier)
    if not dossier.is_dir():
        return True, ""
    try:
        direct = dossier.resolve().parent == racine.resolve()
    except OSError:
        direct = False
    if not direct or not entree or _fiche(dossier).get("entree") != entree:
        return False, "ce dossier n'est pas tenu par ce compte"
    # Renommé d'abord : sous Windows, un fichier ouvert ailleurs fait échouer
    # ICI, avant qu'on ait rien détruit — tout part, ou rien.
    parti = dossier.with_name(f".supprime_{dossier.name}")
    try:
        if parti.exists():
            shutil.rmtree(parti)
        dossier.rename(parti)
    except OSError as e:
        return False, (f"{type(e).__name__} — un de ses fichiers est "
                       "peut-être ouvert ailleurs")
    shutil.rmtree(parti, ignore_errors=True)
    if parti.exists():
        return False, f"il en reste des fichiers dans « {parti.name} »"
    return True, ""


class Instance:
    def __init__(self, dossier: Path, serveur: str = "", libelle: str = "",
                 entree: str = ""):
        self.dossier = Path(dossier)
        self.dossier.mkdir(parents=True, exist_ok=True)
        self.nom = self.dossier.name
        self.dossier_sessions = self.dossier / "sessions"
        self.dossier_structure = self.dossier / "structure"
        self.descripteur = Descripteur(self.dossier / "descripteur.json")
        # Chaque enregistrement de la mémoire verse aussi la structure en
        # fichiers lisibles, base par base (`structure.py`).
        self.descripteur.dossier_structure = self.dossier_structure
        self._chemin_contexte = self.dossier / "contexte.txt"
        fiche = self.dossier / "instance.json"
        if (serveur or libelle) and not fiche.is_file():
            # Une instance du coffre ne retient que son libellé et
            # l'identifiant de son entrée — pas l'adresse du serveur.
            qui = ({"libelle": libelle, "entree": entree} if libelle
                   else {"serveur": serveur.strip()})
            ecrire_atomique(fiche, json.dumps(
                dict(qui, creee_le=ss.horodatage()),
                ensure_ascii=False, indent=1))
        if self.descripteur.chemin.is_file() \
                and not self.dossier_structure.is_dir():
            self.verser_structure()   # une mémoire d'avant ces fichiers

    # ------------------------------------------------------------------
    @property
    def contexte(self) -> str:
        try:
            return self._chemin_contexte.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    @contexte.setter
    def contexte(self, texte: str) -> None:
        texte = (texte or "").strip()
        if texte != self.contexte:
            ecrire_atomique(self._chemin_contexte, texte + "\n")

    def sessions(self) -> list[str]:
        return ss.lister(self.dossier_sessions)

    def session(self, nom: str) -> ss.Session:
        """Ouvre (ou crée) une session de cette instance : elle écrit dans LA
        mémoire de l'instance, pas dans un descripteur à elle."""
        return ss.Session(self.dossier_sessions / ss.nom_valide(nom),
                          self.descripteur)

    def existe(self, nom: str) -> bool:
        nom = ss.nom_valide(nom)
        return bool(nom) and (self.dossier_sessions / nom
                              / "etat.json").is_file()

    def sauvegarder(self) -> Optional[Path]:
        """Copie la mémoire telle qu'elle est sur disque, avant qu'une
        session n'y touche. Rend le chemin de la copie, ou `None`."""
        source = self.descripteur.chemin
        if not source.is_file():
            return None
        dossier = self.dossier / "sauvegardes"
        dossier.mkdir(exist_ok=True)
        base = f"descripteur_{_dt.datetime.now():%Y%m%d-%H%M%S}"
        copie, n = dossier / f"{base}.json", 1
        while copie.exists():       # deux sauvegardes dans la même seconde
            n += 1
            copie = dossier / f"{base}-{n}.json"
        shutil.copy2(source, copie)
        for vieille in sorted(dossier.glob("descripteur_*.json"))[
                :-SAUVEGARDES_GARDEES]:
            try:
                vieille.unlink()
            except OSError:
                pass
        return copie

    def verser_structure(self) -> list:
        """(Re)verse la structure en fichiers : la vue d'ensemble et un
        fichier par base explorée. Rend ceux qui ont été réécrits."""
        from . import structure
        try:
            # Sous le verrou de la mémoire : une session en marche verse
            # les mêmes fichiers à chaque enregistrement.
            with self.descripteur.verrou:
                return structure.verser(self.descripteur.exporter(),
                                        self.dossier_structure)
        except OSError:
            return []

    def resume(self) -> str:
        n = len(self.sessions())
        return (f"{n} session(s) · " + self.descripteur.ligne_memoire())

    def journal(self, genre: str, **champs) -> dict:
        """Ce qui se fait sur l'instance HORS session (une extraction lancée
        depuis une recette) : une ligne dans `journal.jsonl`, ajout seul."""
        ev = {"t": ss.horodatage(), "type": genre, **champs}
        with open(self.dossier / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        return ev


def ouvrir(serveur: str, racine: Path = RACINE_DEFAUT) -> Instance:
    return Instance(Path(racine) / nom_instance(serveur), serveur)


def lister(racine: Path = RACINE_DEFAUT) -> list[str]:
    if not Path(racine).is_dir():
        return []
    return sorted(d.name for d in Path(racine).iterdir() if d.is_dir())


# ----------------------------------------------------------------------
# D'avant la mémoire d'instance : sessions/<nom>/ portait son descripteur
# ----------------------------------------------------------------------
def _qualifier_preuves(noeud, session: str):
    """Les étapes citées dans un ancien descripteur (E0007) sont celles de SA
    session : on le leur fait dire, avant qu'elles ne se mêlent aux autres."""
    def q(p):
        return f"{session}:{p}" if isinstance(p, str) \
            and re.fullmatch(r"E\d+", p) else p
    if isinstance(noeud, dict):
        for k, v in noeud.items():
            if k == "preuves" and isinstance(v, list):
                noeud[k] = [q(p) for p in v]
            elif k in ("preuve", "releve") and isinstance(v, str):
                noeud[k] = q(v)
            else:
                _qualifier_preuves(v, session)
    elif isinstance(noeud, list):
        for v in noeud:
            _qualifier_preuves(v, session)


def migrer(anciennes: Path, racine: Path = RACINE_DEFAUT) -> list[str]:
    """Range les sessions de l'ancienne disposition sous leur instance.

    Le descripteur de la première session d'une instance DEVIENT la mémoire
    de cette instance ; ceux des suivantes ne sont pas fondus. Chaque
    original est gardé à côté de sa session
    (`descripteur_avant_migration.json`) : rien n'est supprimé. Rend ce qui a
    été fait, en phrases.
    """
    anciennes, fait = Path(anciennes), []
    if not anciennes.is_dir():
        return fait
    for dossier in sorted(d for d in anciennes.iterdir() if d.is_dir()):
        chemin_etat = dossier / "etat.json"
        if not chemin_etat.is_file():
            continue
        try:
            etat = json.loads(chemin_etat.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            fait.append(f"{dossier.name} : état illisible, laissé en place")
            continue
        serveur = (etat.get("connexion") or {}).get("serveur") or ""
        inst = ouvrir(serveur or "simulation", racine)
        cible = inst.dossier_sessions / dossier.name
        if cible.exists():
            fait.append(f"{dossier.name} : déjà présente dans {inst.nom}, "
                        "laissée en place")
            continue
        try:
            inst.dossier_sessions.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dossier), str(cible))
        except OSError as e:
            fait.append(f"{dossier.name} : déplacement impossible ({e})")
            continue
        ancien = cible / "descripteur.json"
        if ancien.is_file():
            if not inst.descripteur.chemin.is_file():
                try:
                    doc = json.loads(ancien.read_text(encoding="utf-8"))
                    _qualifier_preuves(doc, dossier.name)
                    ecrire_atomique(inst.descripteur.chemin, json.dumps(
                        doc, ensure_ascii=False, indent=1))
                    inst.descripteur.charger()
                    # L'original est gardé tel quel : rien ne se perd.
                    ancien.rename(cible / "descripteur_avant_migration.json")
                    suite = "son descripteur devient la mémoire de l'instance"
                except (OSError, ValueError) as e:
                    suite = f"descripteur illisible, gardé tel quel ({e})"
            else:
                ancien.rename(cible / "descripteur_avant_migration.json")
                suite = ("son descripteur est gardé à côté d'elle "
                         "(descripteur_avant_migration.json), non fondu")
        else:
            suite = "sans descripteur"
        d = inst.descripteur
        d.ouvrir_session(dossier.name, etat.get("directive") or "")
        d.noter_session(dossier.name, debut=etat.get("cree_le") or "",
                        carnet=(etat.get("carnet") or "")[:800])
        if etat.get("phase") == ss.TERMINE:
            d.noter_session(dossier.name, etat="terminee")
        d.enregistrer()
        fait.append(f"{dossier.name} → instances/{inst.nom} ; {suite}")
    try:
        anciennes.rmdir()                 # seulement s'il est vide
    except OSError:
        pass
    return fait


__all__ = ["Instance", "ouvrir", "lister", "migrer", "nom_instance",
           "nom_dossier", "rattacher", "oublier", "RACINE_DEFAUT"]
