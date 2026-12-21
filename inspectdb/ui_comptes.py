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
"""La fenêtre des COMPTES — créer, modifier, supprimer les accès du coffre.

Un compte : un identifiant (le nom affiché dans la liste des bases), l'URL du
serveur, un login, un mot de passe.

**Un mot de passe entre, il ne ressort pas.** Le champ n'est jamais chargé
avec celui du coffre : pour un compte existant, il porte un LEURRE — des
points, rien derrière — qui s'efface dès qu'on y entre. Laissé vide, le mot
de passe du coffre est gardé ; saisi, il le remplace.

Trois cas, décidés par l'identifiant :

    il existe déjà      MODIFICATION — confirmée, puis ses valeurs sont
                        écrasées (mot de passe gardé s'il n'est pas resaisi)
    il n'existe pas     CRÉATION — le mot de passe est obligatoire
    suppression         confirmée, elle aussi — et le DOSSIER DES
                        CONNAISSANCES de la base part avec le compte (la
                        confirmation rappelle qu'on peut l'exporter d'abord)

**Chaque compte a son PROMPT SYSTÈME** — ce que Copilot reçoit en tout
premier pour cette base : qui tu es, à quoi sert la session, le cadre. Il se
lit et se règle ici. Ce que la zone montre est ce qui sera enregistré ; un
compte qui n'a pas le sien suit celui par défaut, le plus strict. Le mode
d'emploi de l'outil, qui le suit dans le message, ne se règle pas.

La fenêtre montre aussi l'identifiant du poste — le maître du coffre — et
fabrique un coffre pour un collègue à partir du sien.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional

from . import coffre as coffres
from . import instance as instances
from . import protocole, theme

LEURRE = "•" * 12       # ce que porte le champ quand il ne porte rien de vrai


class Comptes(tk.Toplevel):
    def __init__(self, parent, coffre: coffres.Coffre,
                 apres: Callable[[], None] = lambda: None,
                 silencieux: bool = False, choisi: str = "",
                 racine: Optional[Path] = None,
                 dossier_de: Callable[[str], Optional[Path]] = lambda _l: None):
        super().__init__(parent)
        self.coffre = coffre
        self.apres = apres                  # appelée quand le coffre a changé
        # Où vivent les connaissances de chaque base : supprimer un compte
        # supprime AUSSI son dossier (`instance.oublier`).
        self.racine = Path(racine) if racine else None
        self.dossier_de = dossier_de        # identifiant → dossier d'instance
        self.silencieux = silencieux
        self.reponse = True                 # ce que « confirmer » répond, muet
        self._leurre = False                # le champ porte-t-il le leurre ?
        # Le prompt que la zone a REÇU (pour savoir si on l'a retouché), et
        # le compte dont il vient — vide : celui par défaut.
        self._prompt_charge = ""
        self._prompt_de = ""
        self.title("Comptes d'accès aux bases")
        self.configure(bg=theme.BG, padx=14, pady=12)
        self.geometry("980x850")
        self.minsize(780, 620)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.rowconfigure(2, weight=2)
        self._construire()
        self._remplir()
        if choisi and self.a_comptes.exists(choisi):
            self.a_comptes.selection_set(choisi)
            self._choisir()
        else:
            self.nouveau()
        if silencieux:
            self.withdraw()
        else:
            self.transient(parent)
            self.grab_set()
            self.e_id.focus_set()

    # ------------------------------------------------------------------
    def _construire(self) -> None:
        poste = ttk.Labelframe(self, text=" Ce poste ", padding=10)
        poste.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        poste.columnconfigure(1, weight=1)
        ttk.Label(poste, text="Identifiant du poste").grid(
            row=0, column=0, sticky="w", padx=(0, 10))
        self.v_poste = tk.StringVar(value=coffres.id_du_pc())
        ttk.Entry(poste, textvariable=self.v_poste, state="readonly",
                  font=theme.MONO).grid(row=0, column=1, sticky="ew")
        ttk.Button(poste, text="Copier", command=self._copier_id).grid(
            row=0, column=2, padx=(6, 0))
        ttk.Button(poste, text="📤 Coffre pour un collègue…",
                   command=self._dialogue_collegue).grid(row=0, column=3,
                                                         padx=(6, 0))
        ttk.Label(poste, style="Faible.TLabel", wraplength=840,
                  justify="left", text=(
                      "C'est lui qui ouvre le coffre, avec le fichier clé : "
                      "un coffre est fait pour UN poste. Pour équiper un "
                      "collègue, demande-lui l'identifiant que son outil "
                      "affiche ici, fabrique son coffre, et remets-lui le "
                      "coffre et le fichier clé ensemble.")).grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))

        corps = ttk.Frame(self)
        corps.grid(row=1, column=0, sticky="nsew")
        corps.columnconfigure(0, weight=3)
        corps.columnconfigure(1, weight=2)
        corps.rowconfigure(0, weight=1)

        gauche = ttk.Frame(corps)
        gauche.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.a_comptes = ttk.Treeview(gauche,
                                      columns=("url", "login", "prompt"),
                                      selectmode="browse", height=6)
        for col, titre, large in (("#0", "Identifiant", 180),
                                  ("url", "URL du serveur", 200),
                                  ("login", "Login", 100),
                                  ("prompt", "Prompt système", 110)):
            self.a_comptes.heading(col, text=titre, anchor="w")
            self.a_comptes.column(col, width=large)
        self.a_comptes.bind("<<TreeviewSelect>>", lambda _e: self._choisir())
        theme.avec_ascenseur(gauche, self.a_comptes)

        fiche = ttk.Labelframe(corps, text=" Le compte ", padding=10)
        fiche.grid(row=0, column=1, sticky="nsew")
        fiche.columnconfigure(0, weight=1)
        self.v_id, self.v_url = tk.StringVar(), tk.StringVar()
        self.v_login, self.v_mdp = tk.StringVar(), tk.StringVar()
        self.e_id = ttk.Entry(fiche, textvariable=self.v_id)
        self.e_mdp = ttk.Entry(fiche, textvariable=self.v_mdp, show="•")
        champs = (
            ("Identifiant — le nom affiché dans la liste des bases",
             self.e_id),
            ("URL du serveur SQL", ttk.Entry(fiche, textvariable=self.v_url)),
            ("Login (vide : authentification Windows)",
             ttk.Entry(fiche, textvariable=self.v_login)),
            ("Mot de passe", self.e_mdp))
        for i, (libelle, champ) in enumerate(champs):
            ttk.Label(fiche, text=libelle).grid(row=2 * i, column=0,
                                                sticky="w", pady=(6, 2))
            champ.grid(row=2 * i + 1, column=0, sticky="ew")
        # Entrer dans le champ efface le leurre — au clavier, à la souris, ou
        # à la première frappe si le champ avait déjà la main.
        for evenement in ("<FocusIn>", "<Button-1>", "<Key>", "<<Paste>>"):
            self.e_mdp.bind(evenement, self._mdp_entre, add="+")
        self.e_mdp.bind("<FocusOut>", self._mdp_sort, add="+")
        self.l_cas = ttk.Label(fiche, style="Faible.TLabel", wraplength=300,
                               justify="left")
        self.l_cas.grid(row=8, column=0, sticky="w", pady=(10, 0))
        ttk.Label(fiche, style="Faible.TLabel", wraplength=300,
                  justify="left", text=(
                      "Un mot de passe enregistré ne peut plus être relu ici : "
                      "le champ ne montre qu'un leurre, qui s'efface quand tu "
                      "y entres.")).grid(row=9, column=0, sticky="w",
                                         pady=(8, 0))
        for v in (self.v_id, self.v_login):
            v.trace_add("write", lambda *_: self._cas())

        cadre = ttk.Labelframe(
            self, padding=10,
            text=" Prompt système de ce compte — ce que Copilot reçoit en "
                 "tout premier pour cette base ")
        cadre.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
        cadre.columnconfigure(0, weight=1)
        cadre.rowconfigure(1, weight=1)
        ttk.Label(cadre, style="Faible.TLabel", wraplength=920,
                  justify="left", text=(
                      "Qui tu es, à quoi sert la session, et le CADRE : ce "
                      "que Copilot ne doit pas faire sur CETTE base. Celui "
                      "par défaut est le plus strict (ni données de santé, "
                      "ni identités, ni qualité des données) : renforce-le "
                      "pour une base qui en porte, allège-le pour une base "
                      "qui n'en porte pas. Ce qui est affiché ici est ce qui "
                      "sera enregistré avec le compte.")).grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        zone = ttk.Frame(cadre)
        zone.grid(row=1, column=0, sticky="nsew")
        self.t_prompt = theme.zone_texte(zone, height=7, undo=True)
        theme.avec_ascenseur(zone, self.t_prompt)
        self.t_prompt.bind("<<Modified>>", self._prompt_modifie)
        pied = ttk.Frame(cadre)
        pied.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(pied, text="↺ Prompt par défaut",
                   command=self.prompt_par_defaut).pack(side="left")
        ttk.Button(pied, text="👁 Message complet…",
                   command=self.voir_message).pack(side="left", padx=8)
        self.l_prompt = ttk.Label(pied, style="Faible.TLabel")
        self.l_prompt.pack(side="left")

        bas = ttk.Frame(self)
        bas.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(bas, text="✚ Nouveau", command=self.nouveau).pack(
            side="left")
        ttk.Button(bas, text="💾 Enregistrer", style="Oui.TButton",
                   command=self.enregistrer).pack(side="left", padx=8)
        ttk.Button(bas, text="🗑 Supprimer", style="Non.TButton",
                   command=self.supprimer).pack(side="left")
        ttk.Button(bas, text="Fermer", command=self.destroy).pack(
            side="right")
        self.l_etat = ttk.Label(self, style="Faible.TLabel", wraplength=940,
                                justify="left")
        self.l_etat.grid(row=4, column=0, sticky="w", pady=(8, 0))

    # ------------------------------------------------------------------
    # Dire, confirmer
    # ------------------------------------------------------------------
    def _dire(self, message: str, style: str = "Faible") -> None:
        self.l_etat.configure(text=message, style=f"{style}.TLabel")

    def confirmer(self, question: str) -> bool:
        if self.silencieux:
            return bool(self.reponse)
        return bool(messagebox.askyesno("InspectDB", question, parent=self,
                                        icon="warning", default="no"))

    def _copier_id(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.v_poste.get())
        self._dire("Identifiant du poste copié.")

    # ------------------------------------------------------------------
    # La liste
    # ------------------------------------------------------------------
    def _remplir(self) -> None:
        a = self.a_comptes
        a.delete(*a.get_children())
        if not self.coffre.ouvert:
            self._dire(
                f"🔒 Coffre fermé : {self.coffre.motif}. Pour recevoir les "
                "comptes d'un collègue, donne-lui l'identifiant du poste "
                "ci-dessus : il te fabriquera un coffre. Pour repartir d'un "
                "coffre vide, retire les deux fichiers du dossier "
                f"« {self.coffre.fichier.parent} » et relance l'outil.",
                "Erreur")
            return
        for c in self.coffre.connexions(toutes=True):
            a.insert("", "end", iid=c.libelle, text=c.libelle, values=(
                c.serveur or "(à compléter)",
                c.utilisateur or "(Windows)",
                "personnalisé" if c.prompt else "par défaut"))

    def _choisir(self) -> None:
        choix = self.a_comptes.selection()
        c = self.coffre.trouver(choix[0]) if choix else None
        if c is None:
            return
        self.v_mdp.set("")
        self._leurre = False
        self.v_url.set(c.serveur)
        self.v_login.set(c.utilisateur)
        self.v_id.set(c.libelle)            # … et accorde le leurre
        # Choisir un compte charge SA fiche, prompt compris : ce qui était
        # tapé sans être enregistré laisse la place.
        self._poser_prompt(c.prompt_effectif, c.libelle.lower())

    def nouveau(self) -> None:
        """Une fiche vide, pour un compte à créer."""
        if self.a_comptes.selection():
            self.a_comptes.selection_remove(*self.a_comptes.selection())
        self._leurre = False
        for v in (self.v_mdp, self.v_url, self.v_login, self.v_id):
            v.set("")
        self._poser_prompt(protocole.PROMPT_DEFAUT)
        self._cas()

    # ------------------------------------------------------------------
    # Le prompt système du compte
    # ------------------------------------------------------------------
    def prompt_saisi(self) -> str:
        """Le prompt tel que la zone le montre : c'est lui qui s'enregistre."""
        return self.t_prompt.get("1.0", "end-1c").strip()

    def _poser_prompt(self, texte: str, de: str = "") -> None:
        """Charge un prompt dans la zone — celui du compte `de`, ou celui
        par défaut. On repart d'une zone « non retouchée »."""
        texte = str(texte or "").strip()
        self._prompt_charge, self._prompt_de = texte, de
        self.t_prompt.delete("1.0", "end")
        self.t_prompt.insert("1.0", texte)
        self.t_prompt.edit_reset()      # Ctrl+Z ne ramène pas le prompt d'un
        self.t_prompt.edit_modified(False)              # autre compte
        self._etat_prompt()

    def _accorder_prompt(self) -> None:
        """Tant qu'on n'y a pas touché, la zone montre le prompt du compte
        que désigne l'identifiant saisi — celui par défaut s'il n'existe pas
        encore. Retouché, le texte reste : c'est lui qui sera enregistré."""
        c = self._existant()
        de = c.libelle.lower() if c is not None else ""
        if de != self._prompt_de \
                and self.prompt_saisi() == self._prompt_charge:
            self._poser_prompt(c.prompt_effectif if c is not None
                               else protocole.PROMPT_DEFAUT, de)

    def prompt_par_defaut(self) -> None:
        """Remet dans la zone le prompt par défaut. Rien n'est enregistré
        tant qu'on n'enregistre pas le compte."""
        self.t_prompt.delete("1.0", "end")
        self.t_prompt.insert("1.0", protocole.PROMPT_DEFAUT)
        self._etat_prompt()
        self._dire("Prompt par défaut remis dans la zone — il sera celui du "
                   "compte quand tu l'enregistreras.")

    def _prompt_modifie(self, _evenement=None) -> None:
        if not self.t_prompt.edit_modified():
            return
        self._etat_prompt()
        self.t_prompt.edit_modified(False)

    def _etat_prompt(self) -> None:
        """Ce que vaut le texte de la zone, dit sous elle."""
        texte = self.prompt_saisi()
        garde = coffres.prompt_a_garder(texte)
        style = "Faible"
        if not texte:
            dit = "vide : ce compte suivra le prompt par défaut"
        elif not garde:
            dit = "prompt par défaut — le cadre le plus strict"
        elif len(garde) > protocole.PROMPT_MAX:
            dit, style = (f"personnalisé — {len(garde)} signes : trop long, "
                          f"{protocole.PROMPT_MAX} au plus"), "Erreur"
        else:
            dit = (f"personnalisé — {len(garde)} signes sur "
                   f"{protocole.PROMPT_MAX} · le cadre est alors celui que "
                   "tu écris : relis-le")
        self.l_prompt.configure(text=dit, style=f"{style}.TLabel")

    def message_complet(self) -> str:
        """Ce qui ouvrira la conversation avec ce prompt : lui, puis le mode
        d'emploi de l'outil."""
        return protocole.consigne(3, self.prompt_saisi())

    def voir_message(self) -> tk.Toplevel:
        """Montre, en lecture seule, le début du premier message tel que
        Copilot le recevra."""
        f = tk.Toplevel(self)
        f.title("Ce que Copilot reçoit en tout premier")
        f.configure(bg=theme.BG, padx=14, pady=12)
        f.geometry("900x640")
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        ttk.Label(f, style="Faible.TLabel", wraplength=860, justify="left",
                  text=("D'abord le prompt système du compte, tel qu'il est "
                        "dans la zone ; puis le mode d'emploi de l'outil "
                        "(forme des demandes, actions, règles), qui ne se "
                        "règle pas. Suivent, à chaque session : ce que la "
                        "mémoire sait de l'instance, puis ta directive.")
                  ).grid(row=0, column=0, sticky="w", pady=(0, 8))
        zone = ttk.Frame(f)
        zone.grid(row=1, column=0, sticky="nsew")
        t = theme.zone_texte(zone)
        theme.avec_ascenseur(zone, t)
        t.insert("1.0", self.message_complet())
        t.configure(state="disabled")
        f.t_message = t
        ttk.Button(f, text="Fermer", command=f.destroy).grid(
            row=2, column=0, sticky="e", pady=(10, 0))
        if self.silencieux:
            f.withdraw()
        else:
            f.transient(self)
        return f

    # ------------------------------------------------------------------
    # Le mot de passe : un leurre, jamais le vrai
    # ------------------------------------------------------------------
    def _existant(self) -> Optional[coffres.Connexion]:
        return (self.coffre.trouver(self.v_id.get())
                if self.coffre.ouvert else None)

    def _mdp_entre(self, _evenement=None) -> None:
        if self._leurre:
            self._leurre = False
            self.v_mdp.set("")

    def _mdp_sort(self, _evenement=None) -> None:
        self._accorder_leurre(sorti=True)

    def _accorder_leurre(self, sorti: bool = False) -> None:
        """Le leurre est posé si — et seulement si — l'identifiant saisi est
        celui d'un compte dont le coffre garde un mot de passe, et que rien
        n'a été tapé à sa place."""
        c = self._existant()
        garde = (c is not None and c.a_mot_de_passe
                 and bool(self.v_login.get().strip()))
        if self._leurre:
            if not garde:
                self._leurre = False
                self.v_mdp.set("")
            return
        try:
            dedans = not sorti and self.focus_get() is self.e_mdp
        except Exception:                                     # noqa: BLE001
            dedans = False
        if garde and not self.v_mdp.get() and not dedans:
            self._leurre = True
            self.v_mdp.set(LEURRE)

    def _cas(self) -> None:
        """Ce que fera « Enregistrer », dit avant de le faire."""
        self._accorder_leurre()
        self._accorder_prompt()
        ident = " ".join(self.v_id.get().split())
        c = self._existant()
        if not self.coffre.ouvert:
            texte = "Coffre fermé : rien ne peut être enregistré."
        elif not ident:
            texte = "Nouveau compte : donne-lui un identifiant."
        elif c is not None:
            texte = (f"« {c.libelle} » existe déjà : l'enregistrer le "
                     "MODIFIERA. Son mot de passe est gardé si tu n'en "
                     "saisis pas un autre.")
        elif self.v_login.get().strip():
            texte = (f"« {ident} » n'existe pas : ce sera une CRÉATION, le "
                     "mot de passe est obligatoire.")
        else:
            texte = (f"« {ident} » n'existe pas : ce sera une CRÉATION, en "
                     "authentification Windows (sans mot de passe).")
        self.l_cas.configure(text=texte)

    def saisie(self) -> tuple[str, str, str, Optional[str]]:
        """Ce que la fiche demande d'enregistrer. Le mot de passe est None
        quand rien de VRAI n'a été saisi."""
        return (self.v_id.get(), self.v_url.get(), self.v_login.get(),
                None if self._leurre else (self.v_mdp.get() or None))

    # ------------------------------------------------------------------
    # Enregistrer, supprimer
    # ------------------------------------------------------------------
    def enregistrer(self) -> bool:
        ident, url, login, mdp = self.saisie()
        prompt = self.prompt_saisi()
        try:
            existant = self.coffre.controler(ident, url, login, mdp, prompt)
        except (coffres.CompteRefuse, coffres.CoffreIndisponible) as e:
            self._dire(str(e), "Erreur")
            return False
        avec_mdp = bool(mdp and login.strip())
        garde = coffres.prompt_a_garder(prompt)
        if existant is not None:
            change = [quoi for quoi, avant, apres in (
                ("l'URL", existant.serveur, url.strip()),
                ("le login", existant.utilisateur, login.strip()))
                if avant != apres]
            if not self.confirmer(
                    f"Le compte « {existant.libelle} » existe déjà.\n\n"
                    "L'enregistrer va le MODIFIER et écraser ses valeurs. "
                    + ("Changent : " + " et ".join(change) + ". " if change
                       else "Ni l'URL ni le login ne changent. ")
                    + ("Le mot de passe est REMPLACÉ." if avec_mdp else
                       "Le mot de passe reste celui du coffre."
                       if login.strip() else
                       "Plus de mot de passe : authentification Windows.")
                    + ("" if garde == coffres.prompt_a_garder(existant.prompt)
                       else " Le prompt système CHANGE : il devient celui "
                            "de la zone." if garde else
                       " Le prompt système REVIENT à celui par défaut.")
                    + "\n\nContinuer ?"):
                self._dire("Modification abandonnée : rien n'a été changé.")
                return False
        try:
            fait = self.coffre.enregistrer(ident, url, login, mdp, prompt)
        except (coffres.CompteRefuse, coffres.CoffreIndisponible) as e:
            self._dire(str(e), "Erreur")
            return False
        c = self.coffre.trouver(ident)
        self._remplir()
        self.apres()
        if c is not None and self.a_comptes.exists(c.libelle):
            # La fiche est rechargée du coffre : le mot de passe tapé quitte
            # le champ, le leurre le remplace.
            self.a_comptes.selection_set(c.libelle)
            self._choisir()
        self._dire(
            f"Compte « {c.libelle if c else ident} » "
            + ("créé" if fait == "cree" else
               "modifié — mot de passe remplacé" if avec_mdp else
               "modifié — mot de passe inchangé")
            + (" — prompt système personnalisé." if garde else
               " — prompt système par défaut."), "Bon")
        return True

    def supprimer(self) -> bool:
        if not self.coffre.ouvert:
            self._dire(f"🔒 Coffre fermé : {self.coffre.motif}.", "Erreur")
            return False
        c = self._existant()
        if c is None:
            self._dire("Aucun compte de cet identifiant à supprimer : "
                       "choisis-le dans la liste.", "Alerte")
            return False
        dossier = self.dossier_de(c.libelle) if self.racine else None
        a_dossier = dossier is not None and Path(dossier).is_dir()
        if not self.confirmer(
                f"Supprimer le compte « {c.libelle} » ?\n\n"
                "Son mot de passe sera perdu."
                + (f"\n\nLe dossier des connaissances de cette base — "
                   f"« {Path(dossier).name} » : sa mémoire, sa structure, ses "
                   "sessions et leurs traces — sera SUPPRIMÉ avec lui, sans "
                   "retour.\n\nPour les garder, réponds Non et exporte-les "
                   "d'abord : « 📦 Connaissances » → « Exporter un paquet… »."
                   if a_dossier else
                   " Cette base n'a pas encore de dossier de connaissances.")):
            self._dire("Suppression abandonnée : rien n'a été changé.")
            return False
        try:
            self.coffre.supprimer(c.libelle)
        except coffres.CoffreIndisponible as e:
            self._dire(str(e), "Erreur")
            return False
        # Le compte d'abord, le dossier ensuite : un coffre qui ne s'écrit
        # pas ne doit rien avoir coûté aux connaissances.
        fait, motif = (instances.oublier(self.racine, dossier, c.cle)
                       if a_dossier else (True, ""))
        self._remplir()
        self.nouveau()
        self.apres()
        if not fait:
            self._dire(f"Compte « {c.libelle} » supprimé — mais son dossier "
                       f"de connaissances « {Path(dossier).name} » n'a pas "
                       f"pu l'être ({motif}) : supprime-le à la main.",
                       "Alerte")
        else:
            self._dire(f"Compte « {c.libelle} » supprimé"
                       + (", son dossier de connaissances aussi."
                          if a_dossier else "."), "Bon")
        return True

    # ------------------------------------------------------------------
    # Un coffre pour un collègue
    # ------------------------------------------------------------------
    def creer_pour_collegue(self, id_pc: str, dossier: Path,
                            libelles=None) -> Optional[list]:
        """Fabrique dans `dossier` un coffre que seul le poste `id_pc`
        ouvrira, avec son fichier clé et les comptes choisis."""
        try:
            dit = self.coffre.copie_pour(id_pc, dossier, libelles)
        except coffres.CoffreIndisponible as e:
            self._dire(str(e), "Erreur")
            return None
        self._dire(f"Coffre fait pour le poste {coffres.normaliser_id(id_pc)}"
                   f" dans {dossier} — remets-lui les DEUX fichiers.", "Bon")
        if not self.silencieux:
            messagebox.showinfo("InspectDB", "\n".join(dit) + (
                "\n\nRemets à ton collègue ces DEUX fichiers. Il les dépose "
                "dans le dossier « coffre » de son InspectDB, à la place des "
                "siens, puis relance l'outil.\n\nIl pourra se servir de ces "
                "comptes : ne lui donne que ceux auxquels il a droit."),
                parent=self)
        return dit

    def _dialogue_collegue(self) -> None:
        if not self.coffre.ouvert:
            return self._dire(f"🔒 Coffre fermé : {self.coffre.motif}.",
                              "Erreur")
        comptes = self.coffre.connexions()
        if not comptes:
            return self._dire("Aucun compte à remettre : crée-les d'abord.",
                              "Alerte")
        f = tk.Toplevel(self)
        f.title("Un coffre pour un collègue")
        f.configure(bg=theme.BG, padx=16, pady=14)
        f.transient(self)
        f.resizable(False, False)
        ttk.Label(f, text="Identifiant du poste de ton collègue — celui que "
                          "SON outil affiche").pack(anchor="w")
        v_id = tk.StringVar()
        e_id = ttk.Entry(f, textvariable=v_id, width=52, font=theme.MONO)
        e_id.pack(anchor="w", pady=(4, 12))
        ttk.Label(f, text="Comptes à lui remettre").pack(anchor="w")
        coches = {c.libelle: tk.BooleanVar(value=True) for c in comptes}
        for libelle, v in coches.items():
            ttk.Checkbutton(f, text=libelle, variable=v).pack(anchor="w")
        ttk.Label(f, style="Faible.TLabel", wraplength=460, justify="left",
                  text=("Un coffre et un fichier clé neufs sont créés dans "
                        "un sous-dossier de celui que tu vas choisir. Seul "
                        "ce poste-là pourra l'ouvrir. Ne coche que les "
                        "comptes auxquels ton collègue a droit.")).pack(
            anchor="w", pady=(10, 12))

        def creer() -> None:
            id_pc = coffres.normaliser_id(v_id.get())
            if len(id_pc) < coffres.ID_MIN:
                return self._dire("Recopie l'identifiant du poste de ton "
                                  "collègue.", "Erreur")
            choisis = [n for n, v in coches.items() if v.get()]
            if not choisis:
                return self._dire("Coche au moins un compte.", "Erreur")
            dossier = filedialog.askdirectory(
                parent=f, title="Où poser le coffre de ton collègue")
            if not dossier:
                return
            f.destroy()
            self.creer_pour_collegue(
                id_pc, Path(dossier) / f"coffre_pour_{id_pc[:8]}", choisis)

        bas = ttk.Frame(f)
        bas.pack(fill="x")
        ttk.Button(bas, text="Annuler", command=f.destroy).pack(side="right")
        ttk.Button(bas, text="Choisir le dossier et créer…",
                   style="Oui.TButton", command=creer).pack(side="right",
                                                            padx=8)
        f.grab_set()
        e_id.focus_set()


__all__ = ["Comptes", "LEURRE"]
