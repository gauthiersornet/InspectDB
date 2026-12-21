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
"""La fenêtre — connexion, validations, échanges, descripteur.

Une règle la structure : **le fil d'interface ne fait qu'afficher et décider**.
L'agent tourne dans son fil, Playwright dans le sien ; tout ce qui remonte
passe par une file que la fenêtre vide à intervalle (`_pomper`). Une demande
de validation y arrive avec une boîte de réponse : l'agent y reste suspendu
jusqu'à ce que l'humain ait tranché.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from . import echange, extraction, garde_sql, protocole, sqlserver, theme, uml
from . import coffre as coffres
from . import instance as instances
from . import session as ss
from . import ui_comptes
from .agent import Agent
from .descripteur import phrase_lien, phrase_note, phrase_recette, qualifie

logger = logging.getLogger("inspectdb.ui")

TEXTE_SESSION = (
    "Un nom neuf ouvre une session : elle part de ce que la mémoire de "
    "l'instance sait déjà. Choisir une session existante la REPREND là où "
    "elle s'est arrêtée — ses échanges et la demande en cours sont relus du "
    "disque. ✚ prépare la suivante.")

AUTH = {"SQL Server (identifiant / mot de passe)": "sql",
        "Windows (authentification intégrée)": "windows"}
AUTH_INV = {v: k for k, v in AUTH.items()}

REGLAGES_UI = [
    ("max_actions", "Requêtes par réponse de Copilot", "entier"),
    ("max_message", "Taille max d'un message (signes)", "entier"),
    ("max_lignes_sql", "Lignes rapatriées par requête libre", "entier"),
    ("max_lignes_copilot", "Lignes d'un résultat montrées à Copilot", "entier"),
    ("delai_requete_s", "Délai d'une requête SQL (s)", "entier"),
    ("delai_reponse_s", "Délai d'une réponse de Copilot (s)", "entier"),
    ("tours_par_conversation",
     "Tours avant conversation neuve (0 = jamais)", "entier"),
    ("fenetre_visible", "Fenêtre Edge visible", "booleen"),
    ("conversation_temporaire",
     "Exiger une conversation temporaire (hors historique M365)", "booleen"),
    ("auto_catalogue",
     "Exécuter sans validation les relevés de catalogue prédéfinis "
     "(le résultat reste à valider)", "booleen"),
    ("auto_agregats",
     "Exécuter sans validation les requêtes qui ne rendent que des agrégats "
     "(le résultat reste à valider)", "booleen"),
    ("profil_edge", "Profil Edge (garde la session M365)", "texte"),
]

GRILLE_MAX_LIGNES = 300
GRILLE_MAX_COLONNES = 60


class App(tk.Tk):
    def __init__(self, simulation: bool = False,
                 racine: Optional[Path] = None, silencieux: bool = False,
                 coffre: Optional[coffres.Coffre] = None):
        super().__init__()
        self.simulation = simulation
        # Avec un COFFRE, l'adresse et le compte des instances y restent : la
        # fenêtre ne montre que leurs libellés, dans une liste, et rien de la
        # connexion ne s'y saisit.
        self.coffre = None if simulation else coffre
        self.au_coffre = self.coffre is not None
        self._dossiers: dict[str, Path] = {}    # libellé → dossier d'instance
        # Les sessions d'avant la mémoire d'instance (sessions/<nom>/) sont
        # rangées sous leur instance — seulement à la racine par défaut : une
        # racine donnée (les tests) ne touche à rien d'autre.
        self._migrees: list[str] = []
        if racine is None:
            racine = instances.RACINE_DEFAUT
            try:
                self._migrees = instances.migrer(ss.RACINE_DEFAUT, racine)
            except Exception:                                 # noqa: BLE001
                logger.exception("migration des anciennes sessions")
        self.racine = Path(racine)
        self.silencieux = silencieux
        self.title("InspectDB — une instance SQL Server explorée par Copilot"
                   + ("  [SIMULATION]" if simulation else ""))
        self.geometry("1280x860")
        self.minsize(1000, 680)
        theme.poser(self)

        self.instance: Optional[instances.Instance] = None
        self.session: Optional[ss.Session] = None
        self.agent: Optional[Agent] = None
        self._file: "queue.Queue" = queue.Queue()
        self._validation: Optional[tuple] = None
        self._bases: dict[str, dict] = {}       # nom → {coche, etat, …}
        self._bases_de = ""         # l'instance dont la MÉMOIRE a donné la liste
        self._nom_inst_vu: Optional[str] = None
        self._apres_serveur = None
        self._version_desc = -1
        self._version_mem = -1
        self._etat = "arrete"

        self._construire()
        self._prefill()
        self.protocol("WM_DELETE_WINDOW", self._fermer)
        self.bind("<F5>", lambda _e: self._demarrer())
        self.bind("<Control-Return>", lambda _e: self._approuver())
        self._pompe = self.after(80, self._pomper)

    def destroy(self) -> None:
        for minuterie in (self._pompe, self._apres_serveur):
            try:
                if minuterie:
                    self.after_cancel(minuterie)
            except Exception:                                 # noqa: BLE001
                pass
        super().destroy()

    # ==================================================================
    # Construction
    # ==================================================================
    def _construire(self) -> None:
        barre = ttk.Frame(self, padding=(10, 8))
        barre.pack(fill="x")
        self.l_pastille = ttk.Label(barre, text="⚫", font=("Segoe UI Emoji", 13))
        self.l_pastille.pack(side="left")
        self.l_etat = ttk.Label(
            barre, style="Faible.TLabel",
            text=("Arrêté — choisis la base puis ▶ Démarrer (F5)"
                  if self.au_coffre else
                  "Arrêté — renseigne l'instance puis ▶ Démarrer (F5)"))
        self.l_etat.pack(side="left", padx=8)
        self.b_neuve = ttk.Button(barre, text="💬 Conversation neuve",
                                  command=self._conversation_neuve)
        self.b_neuve.pack(side="right", padx=(6, 0))
        self.b_stop = ttk.Button(barre, text="⏹ Arrêter", command=self._arreter)
        self.b_stop.pack(side="right", padx=(6, 0))
        self.b_pause = ttk.Button(barre, text="⏸ Pause", command=self._pause)
        self.b_pause.pack(side="right", padx=(6, 0))
        self.b_go = ttk.Button(barre, text="▶ Démarrer", style="Marche.TButton",
                               command=self._demarrer)
        self.b_go.pack(side="right", padx=(6, 0))

        self.onglets = ttk.Notebook(self)
        self.onglets.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.o_connexion = ttk.Frame(self.onglets, padding=10)
        self.o_validation = ttk.Frame(self.onglets, padding=10)
        self.o_echanges = ttk.Frame(self.onglets, padding=10)
        self.o_descripteur = ttk.Frame(self.onglets, padding=10)
        self.o_reglages = ttk.Frame(self.onglets, padding=10)
        for cadre, nom in ((self.o_connexion, "🔌 Instance et périmètre"),
                           (self.o_validation, "✋ Validation"),
                           (self.o_echanges, "💬 Échanges"),
                           (self.o_descripteur, "🧠 Mémoire de l'instance"),
                           (self.o_reglages, "⚙ Réglages")):
            self.onglets.add(cadre, text=nom)
        self._onglet_connexion()
        self._onglet_validation()
        self._onglet_echanges()
        self._onglet_descripteur()
        self._onglet_reglages()
        self._boutons()

    # ------------------------------------------------------------------
    def _onglet_connexion(self) -> None:
        o = self.o_connexion
        o.columnconfigure(0, weight=1)
        o.columnconfigure(1, weight=1)
        o.rowconfigure(1, weight=1)

        inst = ttk.Labelframe(o, text=" Instance SQL Server ", padding=10)
        inst.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 8))
        inst.columnconfigure(1, weight=1)
        self.v_serveur = tk.StringVar()
        self.v_auth = tk.StringVar(value=AUTH_INV["sql"])
        self.v_util = tk.StringVar()
        self.v_mdp = tk.StringVar()
        self.v_driver = tk.StringVar()
        self.v_base = tk.StringVar()        # l'instance choisie au coffre
        self._champs_sql = []
        self.e_util = self.e_mdp = None
        if self.au_coffre:
            # Les comptes d'accès vivent au coffre : ici, la liste de leurs
            # identifiants, un bouton pour se connecter, un autre pour les
            # gérer. Ni adresse ni mot de passe ne se saisissent ici.
            ttk.Label(inst, text="Base").grid(row=0, column=0, sticky="w",
                                              pady=3, padx=(0, 10))
            ligne = ttk.Frame(inst)
            ligne.grid(row=0, column=1, sticky="ew", pady=3)
            ligne.columnconfigure(0, weight=1)
            self.c_base = ttk.Combobox(ligne, textvariable=self.v_base,
                                       values=[], state="readonly")
            self.c_base.grid(row=0, column=0, sticky="ew")
            self.c_base.bind(
                "<<ComboboxSelected>>",
                lambda _e: (self._dire_coffre(), self._instance_change()))
            ttk.Button(ligne, text="↻", width=3,
                       command=self._relire_coffre).grid(row=0, column=1,
                                                         padx=(6, 0))
            self.b_comptes = ttk.Button(ligne, text="🔐 Comptes…",
                                        command=self._dialogue_comptes)
            self.b_comptes.grid(row=0, column=2, padx=(6, 0))
            self.l_coffre = ttk.Label(inst, text="", style="Faible.TLabel",
                                      wraplength=520, justify="left")
            self.l_coffre.grid(row=1, column=0, columnspan=2, sticky="w",
                               pady=(4, 0))
        else:
            lignes = [
                ("Serveur", ttk.Entry(inst, textvariable=self.v_serveur)),
                ("Authentification", ttk.Combobox(
                    inst, textvariable=self.v_auth, values=list(AUTH),
                    state="readonly")),
                ("Utilisateur", ttk.Entry(inst, textvariable=self.v_util)),
                ("Mot de passe", ttk.Entry(inst, textvariable=self.v_mdp,
                                           show="•")),
                ("Driver ODBC", ttk.Combobox(
                    inst, textvariable=self.v_driver,
                    values=sqlserver.drivers_disponibles()))]
            for i, (libelle, champ) in enumerate(lignes):
                ttk.Label(inst, text=libelle).grid(row=i, column=0, sticky="w",
                                                   pady=3, padx=(0, 10))
                champ.grid(row=i, column=1, sticky="ew", pady=3)
                self._champs_sql.append(champ)
            self.e_util, self.e_mdp = lignes[2][1], lignes[3][1]
            self.v_auth.trace_add("write", lambda *_: self._auth_change())
        pied = ttk.Frame(inst)
        pied.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._nom_bouton = ("Se connecter" if self.au_coffre
                            else "Tester et lister les bases")
        self.b_lister = ttk.Button(
            pied, command=self._lister_bases,
            text=("🔌 " if self.au_coffre else "🔍 ") + self._nom_bouton)
        self.b_lister.pack(side="left")
        self.l_connexion = ttk.Label(pied, text="", style="Faible.TLabel",
                                     wraplength=380, justify="left")
        self.l_connexion.pack(side="left", padx=10)
        ttk.Label(inst, style="Faible.TLabel", wraplength=520, justify="left",
                  text=("Les comptes d'accès sont dans le coffre : « 🔐 "
                        "Comptes… » les crée, les modifie, les supprime. Un "
                        "mot de passe enregistré ne peut plus être relu. "
                        "Toutes les requêtes sont en lecture seule, dans une "
                        "transaction annulée."
                        if self.au_coffre else
                        "Le mot de passe reste en mémoire : il n'est écrit "
                        "nulle part et sera redemandé à la reprise. Toutes "
                        "les requêtes sont en lecture seule, dans une "
                        "transaction annulée.")).grid(
            row=10, column=0, columnspan=2, sticky="w", pady=(8, 0))
        # La mémoire de l'instance que désigne le serveur saisi : c'est d'elle
        # que partira la session.
        self.l_memoire = ttk.Label(inst, text="", wraplength=520,
                                   justify="left")
        self.l_memoire.grid(row=11, column=0, columnspan=2, sticky="w",
                            pady=(8, 0))
        self.v_serveur.trace_add("write", lambda *_: self._serveur_change())

        sess = ttk.Labelframe(o, text=" Session — ce que tu en attends ",
                              padding=10)
        sess.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=(0, 8))
        sess.columnconfigure(1, weight=1)
        ttk.Label(sess, text="Nom").grid(row=0, column=0, sticky="w",
                                         padx=(0, 10))
        self.v_session = tk.StringVar()
        self.c_session = ttk.Combobox(sess, textvariable=self.v_session,
                                      values=[])
        self.c_session.grid(row=0, column=1, sticky="ew")
        for evenement in ("<<ComboboxSelected>>", "<Return>", "<FocusOut>"):
            self.c_session.bind(evenement,
                                lambda _e: self._charger_session())
        ttk.Button(sess, text="✚", width=3,
                   command=self._nouvelle_session).grid(row=0, column=2,
                                                        padx=(6, 0))
        ttk.Button(sess, text="📂", width=3,
                   command=self._ouvrir_dossier).grid(row=0, column=3,
                                                      padx=(6, 0))
        self.l_session = ttk.Label(
            sess, style="Faible.TLabel", wraplength=520, justify="left",
            text=TEXTE_SESSION)
        self.l_session.grid(row=1, column=0, columnspan=4, sticky="w",
                            pady=(8, 6))
        ttk.Label(sess, text="Directive — ce que tu attends de cette session "
                             "(vide : Copilot explore l'instance)"
                  ).grid(row=2, column=0, columnspan=4, sticky="w")
        self.t_directive = theme.zone_texte(sess, height=4)
        self.t_directive.grid(row=3, column=0, columnspan=4, sticky="nsew",
                              pady=(3, 8))
        ttk.Label(sess, text="Ce que tu sais de l'instance — redit à Copilot "
                             "à chaque session (facultatif)"
                  ).grid(row=4, column=0, columnspan=4, sticky="w")
        self.t_contexte = theme.zone_texte(sess, height=3)
        self.t_contexte.grid(row=5, column=0, columnspan=4, sticky="nsew",
                             pady=(3, 0))
        sess.rowconfigure(3, weight=2)
        sess.rowconfigure(5, weight=1)

        per = ttk.Labelframe(o, text=" Périmètre — les bases que Copilot "
                                     "peut interroger ", padding=10)
        per.grid(row=1, column=0, columnspan=2, sticky="nsew")
        per.columnconfigure(0, weight=1)
        per.rowconfigure(0, weight=1)
        cadre = ttk.Frame(per)
        cadre.grid(row=0, column=0, sticky="nsew")
        self.a_bases = ttk.Treeview(cadre, columns=("etat", "acces"),
                                    selectmode="none", height=8)
        self.a_bases.heading("#0", text="Base (clic pour cocher)", anchor="w")
        self.a_bases.heading("etat", text="État", anchor="w")
        self.a_bases.heading("acces", text="Accès", anchor="w")
        self.a_bases.column("#0", width=420)
        self.a_bases.column("etat", width=140, stretch=False)
        self.a_bases.column("acces", width=200, stretch=False)
        self.a_bases.tag_configure("off", foreground=theme.FG_DIM)
        self.a_bases.bind("<Button-1>", self._clic_base)
        theme.avec_ascenseur(cadre, self.a_bases)
        bas = ttk.Frame(per)
        bas.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        for texte, f in (("Tout cocher", lambda: self._cocher(True)),
                         ("Tout décocher", lambda: self._cocher(False)),
                         ("Hors bases système", self._cocher_utiles)):
            ttk.Button(bas, text=texte, command=f).pack(side="left",
                                                        padx=(0, 6))
        self.l_perimetre = ttk.Label(bas, text="", style="Faible.TLabel")
        self.l_perimetre.pack(side="left", padx=10)

    # ------------------------------------------------------------------
    def _onglet_validation(self) -> None:
        o = self.o_validation
        o.columnconfigure(0, weight=1)
        o.rowconfigure(3, weight=1)
        self.l_v_titre = ttk.Label(o, text="Rien à valider pour l'instant.",
                                   style="Titre.TLabel")
        self.l_v_titre.grid(row=0, column=0, sticky="w")
        self.l_v_motif = ttk.Label(o, text="", wraplength=1180,
                                   justify="left")
        self.l_v_motif.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.l_v_alerte = ttk.Label(o, text="", style="Alerte.TLabel",
                                    wraplength=1180, justify="left")
        self.l_v_alerte.grid(row=2, column=0, sticky="w", pady=(4, 6))

        # -- la requête ---------------------------------------------------
        self.c_requete = ttk.Frame(o)
        self.c_requete.grid(row=3, column=0, sticky="nsew")
        self.t_sql = theme.zone_texte(self.c_requete, font=theme.MONO,
                                      wrap="none", undo=True)
        theme.avec_ascenseur(self.c_requete, self.t_sql, horizontal=True)

        # -- le résultat --------------------------------------------------
        self.c_resultat = ttk.Panedwindow(o, orient="vertical")
        self.c_resultat.grid(row=3, column=0, sticky="nsew")
        haut = ttk.Frame(self.c_resultat)
        self.a_grille = ttk.Treeview(haut, show="headings", selectmode="browse")
        theme.avec_ascenseur(haut, self.a_grille, horizontal=True)
        self.c_resultat.add(haut, weight=3)
        bas = ttk.Frame(self.c_resultat)
        bas.columnconfigure(1, weight=1)
        bas.rowconfigure(1, weight=1)
        ttk.Label(bas, text="Colonnes à MASQUER", style="Faible.TLabel").grid(
            row=0, column=0, sticky="w", pady=(6, 2))
        ttk.Label(bas, text="Ce qui partira chez Copilot — au signe près",
                  style="Faible.TLabel").grid(row=0, column=1, sticky="w",
                                              padx=(10, 0), pady=(6, 2))
        csv_ = ttk.Frame(bas)
        csv_.grid(row=0, column=1, sticky="e", pady=(4, 2))
        ttk.Button(csv_, text="💾 Ces lignes en CSV…",
                   command=self._csv_affiche).pack(side="left")
        ttk.Button(csv_, text="📤 Tout extraire en CSV…",
                   command=lambda: self._dialogue_extraction(
                       self._validation[0]["id"] if self._validation else "")
                   ).pack(side="left", padx=(6, 0))
        gauche = ttk.Frame(bas)
        gauche.grid(row=1, column=0, sticky="nsw")
        self.l_masques = tk.Listbox(
            gauche, selectmode="multiple", exportselection=False, width=30,
            background=theme.BG_ALT, foreground=theme.FG, relief="flat",
            highlightthickness=1, highlightbackground=theme.BORDURE,
            selectbackground=theme.ORANGE, selectforeground="#000000",
            font=theme.POLICE)
        theme.avec_ascenseur(gauche, self.l_masques)
        self.l_masques.bind("<<ListboxSelect>>", lambda _e: self._apercu())
        droite = ttk.Frame(bas)
        droite.grid(row=1, column=1, sticky="nsew", padx=(10, 0))
        self.t_apercu = theme.zone_texte(droite, font=theme.MONO, wrap="none",
                                         height=8)
        theme.avec_ascenseur(droite, self.t_apercu, horizontal=True)
        self.c_resultat.add(bas, weight=2)

        pied = ttk.Frame(o)
        pied.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        pied.columnconfigure(1, weight=1)
        ttk.Label(pied, text="Motif du refus (transmis à Copilot)").grid(
            row=0, column=0, sticky="w", padx=(0, 8))
        self.v_refus = tk.StringVar()
        self.e_refus = ttk.Entry(pied, textvariable=self.v_refus)
        self.e_refus.grid(row=0, column=1, sticky="ew")
        self.b_non = ttk.Button(pied, text="❌ Refuser", style="Non.TButton",
                                command=self._refuser)
        self.b_non.grid(row=0, column=2, padx=(10, 0))
        self.b_oui = ttk.Button(pied, text="✅ Approuver (Ctrl+Entrée)",
                                style="Oui.TButton", command=self._approuver)
        self.b_oui.grid(row=0, column=3, padx=(8, 0))
        self._vider_validation()

    # ------------------------------------------------------------------
    def _onglet_echanges(self) -> None:
        o = self.o_echanges
        o.columnconfigure(0, weight=1)
        o.rowconfigure(0, weight=1)
        cadre = ttk.Frame(o)
        cadre.grid(row=0, column=0, sticky="nsew")
        t = self.t_fil = theme.zone_texte(cadre, state="disabled")
        theme.avec_ascenseur(cadre, t)
        t.tag_configure("entete", foreground=theme.FG_DIM)
        t.tag_configure("envoi", foreground=theme.ACCENT)
        t.tag_configure("reponse", foreground=theme.FG)
        t.tag_configure("action", foreground=theme.ORANGE)
        t.tag_configure("bon", foreground=theme.VERT)
        t.tag_configure("mauvais", foreground=theme.ROUGE)
        t.tag_configure("faible", foreground=theme.FG_DIM)
        t.tag_configure("moi", foreground="#d7a6ff")
        t.tag_configure("code", font=theme.MONO, foreground=theme.FG_DIM,
                        lmargin1=24, lmargin2=24)
        t.tag_configure("corps", lmargin1=24, lmargin2=24)

        inj = ttk.Labelframe(
            o, text=" Injecter une consigne dans la boucle — elle partira "
                    "avec le prochain message envoyé à Copilot ", padding=8)
        inj.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        inj.columnconfigure(0, weight=1)
        self.t_injection = theme.zone_texte(inj, height=3)
        self.t_injection.grid(row=0, column=0, sticky="ew")
        self.t_injection.bind("<Control-Return>", self._injecter_touche)
        droite = ttk.Frame(inj)
        droite.grid(row=0, column=1, sticky="ns", padx=(8, 0))
        ttk.Button(droite, text="📨 Injecter", command=self._injecter).pack(
            fill="x")
        self.l_injection = ttk.Label(droite, text="", style="Faible.TLabel",
                                     wraplength=190, justify="left")
        self.l_injection.pack(fill="x", pady=(6, 0))
        ttk.Button(droite, text="📤 Extraire en CSV…",
                   command=self._dialogue_extraction).pack(fill="x",
                                                           pady=(6, 0))

    # ------------------------------------------------------------------
    def _onglet_descripteur(self) -> None:
        o = self.o_descripteur
        o.columnconfigure(0, weight=1)
        o.rowconfigure(1, weight=1)
        tete = ttk.Frame(o)
        tete.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.l_avancement = ttk.Label(tete, text="Aucune session ouverte.",
                                      style="Faible.TLabel")
        self.l_avancement.pack(side="left")
        ttk.Button(tete, text="💾 Exporter le JSON…",
                   command=self._exporter).pack(side="right")
        ttk.Button(tete, text="📐 Diagramme UML…",
                   command=self._dialogue_uml).pack(side="right", padx=6)
        ttk.Button(tete, text="📄 Fichiers de structure",
                   command=self._ouvrir_structure).pack(side="right")
        # Les connaissances en paquet : les emporter chez un collègue, ou
        # recevoir les siennes.
        self.b_paquet = ttk.Menubutton(tete, text="📦 Connaissances")
        menu = tk.Menu(self.b_paquet, tearoff=False, bg=theme.BG_ALT,
                       fg=theme.FG, activebackground=theme.ACCENT,
                       activeforeground="#ffffff", bd=0, font=theme.POLICE)
        menu.add_command(label="Exporter un paquet…",
                         command=self._exporter_paquet)
        menu.add_command(label="Importer un paquet…",
                         command=self._dialogue_import)
        self.b_paquet.configure(menu=menu)
        self.b_paquet.pack(side="right", padx=(0, 6))
        ttk.Button(tete, text="↻ Rafraîchir",
                   command=lambda: self._rafraichir_descripteur(True)).pack(
            side="right", padx=6)
        pan = ttk.Panedwindow(o, orient="horizontal")
        pan.grid(row=1, column=0, sticky="nsew")
        gauche = ttk.Frame(pan)
        self.a_desc = ttk.Treeview(gauche, columns=("info",),
                                   selectmode="browse")
        self.a_desc.heading("#0", text="Instance", anchor="w")
        self.a_desc.heading("info", text="", anchor="w")
        self.a_desc.column("#0", width=330)
        self.a_desc.column("info", width=150, stretch=False)
        self.a_desc.tag_configure("vide", foreground=theme.FG_DIM)
        self.a_desc.bind("<<TreeviewSelect>>", lambda _e: self._detail())
        theme.avec_ascenseur(gauche, self.a_desc)
        pan.add(gauche, weight=2)
        droite = ttk.Frame(pan)
        self.t_detail = theme.zone_texte(droite, font=theme.MONO,
                                         state="disabled")
        theme.avec_ascenseur(droite, self.t_detail)
        pan.add(droite, weight=3)

    # ------------------------------------------------------------------
    def _onglet_reglages(self) -> None:
        o = self.o_reglages
        o.columnconfigure(1, weight=1)
        self.v_reglages: dict[str, tk.Variable] = {}
        for i, (cle, libelle, genre) in enumerate(REGLAGES_UI):
            defaut = ss.REGLAGES_DEFAUT[cle]
            if genre == "booleen":
                v = tk.BooleanVar(value=bool(defaut))
                ttk.Checkbutton(o, text=libelle, variable=v).grid(
                    row=i, column=0, columnspan=2, sticky="w", pady=4)
            else:
                v = tk.StringVar(value=str(defaut))
                ttk.Label(o, text=libelle).grid(row=i, column=0, sticky="w",
                                                pady=4, padx=(0, 12))
                ttk.Entry(o, textvariable=v, width=44 if genre == "texte"
                          else 12).grid(row=i, column=1, sticky="w", pady=4)
            self.v_reglages[cle] = v
        n = len(REGLAGES_UI)
        ttk.Button(o, text="Appliquer à la session en cours",
                   command=self._appliquer_reglages).grid(
            row=n, column=0, sticky="w", pady=(12, 0))
        ttk.Label(o, style="Faible.TLabel", wraplength=900, justify="left",
                  text=(
                      "La connexion à Microsoft 365 se fait À LA MAIN dans la "
                      "fenêtre Edge, la première fois : le profil Edge retient "
                      "ensuite la session. L'outil ne voit jamais tes "
                      "identifiants M365.\n\n"
                      "Conversation temporaire : cochée, l'analyse REFUSE de "
                      "démarrer si la console ne la propose pas — les "
                      "résultats de requêtes ne doivent pas rester dans "
                      "l'historique M365 à ton insu.\n\n"
                      "Exécution sans validation : la requête part sans "
                      "s'arrêter devant toi, mais son RÉSULTAT attend toujours "
                      "ton accord avant d'aller chez Copilot. Un relevé de "
                      "catalogue est rédigé par l'outil et ne lit que des "
                      "métadonnées. Une requête d'agrégats (COUNT, SUM, AVG, "
                      "MIN, MAX…) est rédigée par Copilot : elle ne rend "
                      "aucune ligne, mais MIN et MAX rendent une valeur réelle, "
                      "et elle peut peser sur une grosse table (le délai d'une "
                      "requête la borne). Décoche pour tout valider à la "
                      "main.\n\n"
                      "Tours avant conversation neuve : une longue "
                      "conversation finit par perdre le fil. L'outil en rouvre "
                      "une d'office et y rejoue la consigne, la mémoire de "
                      "l'instance, la directive et le carnet de Copilot.")).grid(
            row=n + 1, column=0, columnspan=2, sticky="w", pady=(16, 0))

    # ==================================================================
    # Connexion et périmètre
    # ==================================================================
    def _prefill(self) -> None:
        if self.simulation:
            self.v_serveur.set("SIMULATION (aucune instance réelle)")
            self._poser_bases([("AGENDA", "ONLINE", True, True),
                               ("REFERENTIEL", "ONLINE", True, True),
                               ("master", "ONLINE", True, False)])
            for champ in self._champs_sql:
                champ.configure(state="disabled")
            self.b_lister.configure(state="disabled")
        elif self.au_coffre:
            # Ni l'environnement ni un .env ne sont lus : tout vient du coffre.
            self._relire_coffre(recharger=False)
        else:
            env = sqlserver.lire_env()
            self.v_serveur.set(env["serveur"])
            self.v_util.set(env["utilisateur"])
            self.v_mdp.set(env["mot_de_passe"])
            dispo = sqlserver.drivers_disponibles()
            self.v_driver.set(sqlserver.choisir_driver(env["driver"], dispo)
                              or "")
        self._instance_change()
        self.v_session.set(self._nom_neuf())
        if self._migrees:
            self.l_session.configure(text=(
                "Sessions d'avant rangées sous leur instance (dossier "
                "« instances ») :\n• " + "\n• ".join(self._migrees[:6])))

    # ==================================================================
    # L'instance — son dossier, sa mémoire
    # ==================================================================
    def _relire_coffre(self, recharger: bool = True) -> None:
        """Les comptes que le coffre propose : leurs identifiants vont dans
        la liste, et chacun retrouve son dossier — sa mémoire. ↻ relit le
        fichier : ce qui a changé dehors apparaît sans relancer."""
        if self.agent and self.agent.en_marche:
            return
        c = self.coffre
        if recharger and c.ouvert:
            c.recharger()
        connexions = c.connexions() if c.ouvert else []
        vivantes = {x.cle for x in connexions}
        self._dossiers = {}
        for x in connexions:
            try:
                self._dossiers[x.libelle] = instances.rattacher(
                    self.racine, x.libelle, x.cle, x.serveur, vivantes)
            except OSError:
                logger.exception("rattachement d'une instance du coffre")
        libelles = [x.libelle for x in connexions
                    if x.libelle in self._dossiers]
        self._libelles = libelles
        self.c_base.configure(values=libelles)
        if self.v_base.get() not in libelles:
            self.v_base.set(libelles[0] if libelles else "")
        self._dire_coffre()
        self.b_lister.configure(state="normal" if libelles else "disabled")
        self._instance_change()

    def _dire_coffre(self) -> None:
        """Sous la liste des bases : l'état du coffre et, pour la base
        choisie, le prompt système qui partira."""
        c, libelles = self.coffre, getattr(self, "_libelles", [])
        if not c.ouvert:
            texte, style = (
                f"🔒 Coffre fermé : {c.motif}. « 🔐 Comptes… » affiche "
                "l'identifiant de ce poste, à donner au collègue qui te "
                "fabriquera un coffre.", "Erreur.TLabel")
        elif not libelles:
            texte, style = (
                "Le coffre ne contient encore aucun compte : « 🔐 "
                "Comptes… » pour créer le premier — identifiant, URL du "
                "serveur, login, mot de passe.", "Alerte.TLabel")
        else:
            texte, style = (
                f"🔒 {len(libelles)} compte(s) au coffre · prompt système de "
                "cette base : "
                + ("personnalisé" if self._prompt_systeme() else "par défaut")
                + " (« 🔐 Comptes… » pour le lire ou le régler).",
                "Faible.TLabel")
        self.l_coffre.configure(text=texte, style=style)

    def _prompt_systeme(self) -> str:
        """Le prompt système du compte choisi au coffre — lu à l'instant de
        servir. Vide : celui par défaut (c'est aussi le cas sans coffre)."""
        if not (self.au_coffre and self.coffre.ouvert):
            return ""
        x = self.coffre.connexion(self.v_base.get())
        return x.prompt if x else ""

    def _dialogue_comptes(self) -> Optional[ui_comptes.Comptes]:
        """La fenêtre des comptes du coffre : créer, modifier, supprimer.
        Ce qu'elle change revient aussitôt dans la liste des bases."""
        if not self.au_coffre:
            return None
        if self.agent and self.agent.en_marche:
            self._refus("Les comptes ne se touchent pas pendant une "
                        "analyse : arrête-la d'abord.")
            return None
        return ui_comptes.Comptes(
            self, self.coffre, silencieux=self.silencieux,
            apres=lambda: self._relire_coffre(recharger=False),
            choisi=self.v_base.get(), racine=self.racine,
            dossier_de=lambda libelle: self._dossiers.get(libelle))

    def _cible(self) -> str:
        """Ce qui désigne l'instance à l'écran — et qui peut se montrer : le
        libellé du coffre, sinon le serveur saisi."""
        if self.simulation:
            return "simulation"
        return (self.v_base.get() if self.au_coffre
                else self.v_serveur.get()).strip()

    def _nom_instance(self) -> str:
        """Le nom du DOSSIER de l'instance à l'écran ; vide s'il n'y en a
        pas (coffre fermé, ou sans entrée renseignée)."""
        if self.au_coffre:
            dossier = self._dossiers.get(self.v_base.get())
            return dossier.name if dossier else ""
        return instances.nom_instance(self._cible())

    def _instance(self, creer: bool = False) -> Optional[instances.Instance]:
        """L'instance que désigne le serveur saisi, ou la base choisie au
        coffre. Son dossier n'est créé qu'au départ d'une session (`creer`) :
        taper un nom de serveur ne laisse rien sur le disque."""
        if self.agent and self.agent.en_marche:
            return self.instance
        nom = self._nom_instance()
        if not nom:
            self.instance = None
        elif self.instance is None or self.instance.nom != nom:
            if not (creer or (self.racine / nom).is_dir()):
                self.instance = None
            elif self.au_coffre:
                x = self.coffre.connexion(self.v_base.get())
                self.instance = instances.Instance(
                    self.racine / nom, libelle=self.v_base.get(),
                    entree=x.cle if x else "")
            else:
                self.instance = instances.ouvrir(self._cible(), self.racine)
        return self.instance

    def _serveur_change(self) -> None:
        """Le champ Serveur bouge : on attend la fin de la frappe."""
        if self._apres_serveur:
            self.after_cancel(self._apres_serveur)
        self._apres_serveur = self.after(500, self._instance_change)

    def _instance_change(self) -> None:
        """Le serveur saisi désigne (peut-être) une autre instance : sa
        mémoire, son contexte, ses sessions et ses bases viennent à l'écran."""
        if self._apres_serveur:
            # Appelée sans attendre la fin de la frappe : la minuterie en
            # cours n'a plus lieu de sonner.
            try:
                self.after_cancel(self._apres_serveur)
            except tk.TclError:
                pass
        self._apres_serveur = None
        if self.agent and self.agent.en_marche:
            return
        nom = self._nom_instance()
        inst = self._instance()
        if nom == self._nom_inst_vu:
            self._maj_memoire()
            return
        self._nom_inst_vu = nom
        if self.session is not None and (
                inst is None
                or self.session.dossier.parent != inst.dossier_sessions):
            self.session = None        # elle était celle d'une autre instance
        self.c_session.configure(values=inst.sessions() if inst else [])
        if self.au_coffre:
            # Changer de base dans la liste, c'est changer d'instance pour de
            # bon : ni le contexte, ni le nom de session, ni l'état de
            # connexion de la précédente ne doivent rester à l'écran.
            self.t_contexte.delete("1.0", "end")
            self.t_contexte.insert("1.0", inst.contexte if inst else "")
            self.v_session.set(self._nom_neuf())
            self.l_connexion.configure(text="")
        elif inst and inst.contexte:
            self.t_contexte.delete("1.0", "end")
            self.t_contexte.insert("1.0", inst.contexte)
        if not self.simulation:
            self._bases_de_la_memoire(inst)
        self._maj_memoire()
        self._rafraichir_descripteur(True)

    def _bases_de_la_memoire(self, inst) -> None:
        """Les bases que la mémoire connaît, cochées comme à la dernière
        session : pas besoin de relister l'instance pour repartir."""
        lignes = []
        if inst is not None:
            d = inst.descripteur
            with d.verrou:
                perim = {p.lower() for p in d.d["perimetre"]}
                lignes = [(nom, b.get("etat") or "",
                           b.get("accessible", True) is not False,
                           nom.lower() in perim)
                          for nom, b in sorted(d.d["bases"].items(),
                                               key=lambda kv: kv[0].lower())]
        self._bases_de = inst.nom if lignes else ""
        self._poser_bases(lignes)

    def _maj_memoire(self) -> None:
        inst = self.instance
        # Avec un coffre, l'instance se nomme par son libellé — jamais par
        # un nom de dossier tiré d'une adresse.
        nom = self._cible() if self.au_coffre else (
            inst.nom if inst is not None else self._nom_instance())
        if inst is not None:
            self._version_mem = inst.descripteur.version
            self.l_memoire.configure(
                text=f"🧠 Mémoire de « {nom} » : {inst.resume()}",
                style="Bon.TLabel")
        elif self._cible():
            texte = (f"🧠 « {nom} » : pas encore de mémoire — la première "
                     "session la commencera.")
            orphelines = self._memoires_sans_entree()
            if orphelines:
                texte += (f" ({orphelines} mémoire(s) du dossier "
                          "« instances » ne sont rattachées à aucune entrée "
                          "du coffre ; pour en reprendre une ici, renomme "
                          f"son dossier en « {self._nom_instance()} ».)")
            self.l_memoire.configure(text=texte, style="Faible.TLabel")
        else:
            self.l_memoire.configure(text="")

    def _memoires_sans_entree(self) -> int:
        """Les dossiers d'instance qu'aucune entrée du coffre ne tient — une
        mémoire d'avant le coffre dont le serveur s'écrivait autrement."""
        if not self.au_coffre or not self.racine.is_dir():
            return 0
        tenus = {d.name for d in self._dossiers.values()}
        return sum(1 for d in self.racine.iterdir()
                   if d.is_dir() and d.name not in tenus
                   and (d / "descripteur.json").is_file())

    def _desc(self):
        """La mémoire à l'écran : celle de l'instance, session ouverte ou
        non."""
        if self.session is not None:
            return self.session.descripteur
        return self.instance.descripteur if self.instance else None

    def _nom_memoire(self) -> str:
        return self.instance.nom if self.instance else (
            self.session.nom if self.session else "instance")

    def _auth_change(self) -> None:
        if self.simulation or self.au_coffre:
            return
        etat = "normal" if AUTH[self.v_auth.get()] == "sql" else "disabled"
        self.e_util.configure(state=etat)
        self.e_mdp.configure(state=etat)

    def _parametres(self) -> sqlserver.Parametres:
        if self.au_coffre:
            # Lus au coffre à l'instant de servir, jamais gardés par la
            # fenêtre. Sans base choisie : des paramètres vides.
            x = (self.coffre.connexion(self.v_base.get())
                 if self.coffre.ouvert else None)
            return x.parametres() if x else sqlserver.Parametres()
        return sqlserver.Parametres(
            serveur=self.v_serveur.get().strip(),
            authentification=AUTH[self.v_auth.get()],
            utilisateur=self.v_util.get().strip(),
            mot_de_passe=self.v_mdp.get(), driver=self.v_driver.get().strip())

    def _lister_bases(self) -> None:
        params = self._parametres()
        if self.au_coffre and not params.serveur:
            self.l_connexion.configure(
                text="Choisis une base dans la liste.", style="Erreur.TLabel")
            return
        self.b_lister.configure(state="disabled")
        self.l_connexion.configure(text="connexion…", style="Faible.TLabel")

        def travail():
            ex = sqlserver.Executeur(params, 20)
            ok, motif = ex.connecter()
            res = ex.bases() if ok else None
            ex.fermer()
            self._file.put(("bases", ok, motif, res))
        threading.Thread(target=travail, daemon=True).start()

    def _bases_listees(self, ok: bool, motif: str, res) -> None:
        self.b_lister.configure(state="normal")
        if not ok or res is None or res.erreur:
            self.l_connexion.configure(
                text=motif if not ok else res.erreur, style="Erreur.TLabel")
            return
        coches = {n for n, b in self._bases.items() if b["coche"]}
        lignes = []
        for l in res.dicts():
            nom = l["base"]
            utile = bool(l.get("accessible")) and l.get("etat") == "ONLINE"
            lignes.append((nom, l.get("etat"), utile,
                           (nom in coches) if coches else
                           (utile and nom.lower() not in
                            sqlserver.BASES_SYSTEME)))
        self._bases_de = ""
        self._poser_bases(lignes)
        p = res.dicts()[0] if res.lignes else {}
        self.l_connexion.configure(
            text=f"{motif} — SQL Server {p.get('version', '?')}, "
                 f"{len(lignes)} base(s)", style="Bon.TLabel")

    def _poser_bases(self, lignes) -> None:
        """`lignes` : (nom, état, accessible, cochée)."""
        self.a_bases.delete(*self.a_bases.get_children())
        self._bases = {}
        for nom, etat, accessible, coche in lignes:
            self._bases[nom] = {"coche": bool(coche and accessible),
                                "etat": etat, "accessible": accessible}
            self.a_bases.insert("", "end", iid=nom, values=(
                etat or "", "accessible" if accessible else "NON accessible"))
            self._peindre_base(nom)
        self._compter_perimetre()

    def _peindre_base(self, nom: str) -> None:
        b = self._bases[nom]
        self.a_bases.item(nom, text=("☑  " if b["coche"] else "☐  ") + nom,
                          tags=() if b["coche"] else ("off",))

    def _clic_base(self, evenement) -> None:
        nom = self.a_bases.identify_row(evenement.y)
        if not nom or nom not in self._bases:
            return
        b = self._bases[nom]
        if not b["accessible"] and not b["coche"]:
            return
        b["coche"] = not b["coche"]
        self._peindre_base(nom)
        self._compter_perimetre()

    def _cocher(self, oui: bool) -> None:
        for nom, b in self._bases.items():
            b["coche"] = oui and b["accessible"]
            self._peindre_base(nom)
        self._compter_perimetre()

    def _cocher_utiles(self) -> None:
        for nom, b in self._bases.items():
            b["coche"] = (b["accessible"]
                          and nom.lower() not in sqlserver.BASES_SYSTEME)
            self._peindre_base(nom)
        self._compter_perimetre()

    def _perimetre(self) -> list[str]:
        return [n for n, b in self._bases.items() if b["coche"]]

    def _compter_perimetre(self) -> None:
        n = len(self._perimetre())
        self.l_perimetre.configure(
            text=(f"{n} base(s) dans le périmètre" + (
                " — liste tirée de la mémoire de l'instance ; "
                f"« {self._nom_bouton} » la rafraîchit"
                if self._bases_de else ""))
            if self._bases else
            (f"« {self._nom_bouton} » liste les bases de données de "
             "l'instance : coche celles du périmètre." if self.au_coffre
             else "Liste les bases pour choisir le périmètre."))

    # ==================================================================
    # Session
    # ==================================================================
    def _nom_neuf(self) -> str:
        """Un nom de session libre dans l'instance : la date et l'heure."""
        base = f"{_dt.datetime.now():%Y%m%d-%H%M}"
        nom, n = base, 1
        while self.instance is not None and self.instance.existe(nom):
            n += 1
            nom = f"{base}-{n}"
        return nom

    def _est_ouverte(self, nom: str) -> bool:
        """`nom` est-il la session à l'écran, dans l'instance courante ?"""
        return (self.session is not None and self.session.nom == nom
                and self.instance is not None
                and self.session.dossier.parent
                == self.instance.dossier_sessions)

    def _session_nommee(self) -> Optional[ss.Session]:
        """La session dont le nom est saisi, si elle existe dans l'instance."""
        inst = self._instance()
        nom = ss.nom_valide(self.v_session.get())
        if inst is None or not inst.existe(nom):
            return None
        return self.session if self._est_ouverte(nom) else inst.session(nom)

    def _nouvelle_session(self) -> None:
        """Un nom neuf, une directive à écrire : la prochaine session de
        l'instance, qui partira de sa mémoire."""
        if self.agent and self.agent.en_marche:
            return
        self._instance()
        self.session = None
        self.v_session.set(self._nom_neuf())
        self.t_directive.delete("1.0", "end")
        self.t_fil.configure(state="normal")
        self.t_fil.delete("1.0", "end")
        self.t_fil.configure(state="disabled")
        self.l_session.configure(text=TEXTE_SESSION)
        self._maj_injections()
        self._rafraichir_descripteur(True)
        self.t_directive.focus_set()

    def _charger_session(self) -> None:
        """Une session existante est choisie : on relit tout du disque."""
        if self.agent and self.agent.en_marche:
            return
        nom = ss.nom_valide(self.v_session.get())
        if self._est_ouverte(nom):
            return
        s = self._session_nommee()
        if s is None:
            return
        self._adopter(s)
        e = s.etat
        c = e.get("connexion") or {}
        if not self.simulation and not self.au_coffre and c:
            self.v_auth.set(AUTH_INV.get(c.get("authentification"),
                                         AUTH_INV["sql"]))
            self.v_util.set(c.get("utilisateur", ""))
            if c.get("driver"):
                self.v_driver.set(c["driver"])
        self.t_directive.delete("1.0", "end")
        self.t_directive.insert("1.0", e.get("directive") or "")
        self.t_contexte.delete("1.0", "end")
        self.t_contexte.insert("1.0", e.get("contexte")
                               or self.instance.contexte)
        for cle, v in self.v_reglages.items():
            v.set(e["reglages"].get(cle, ss.REGLAGES_DEFAUT[cle]))
        connues = {n: b for n, b in self._bases.items()}
        noms = list(dict.fromkeys(list(e["perimetre"]) + list(connues)))
        self._poser_bases([(n, connues.get(n, {}).get("etat", ""),
                            connues.get(n, {}).get("accessible", True),
                            n in e["perimetre"]) for n in noms])
        phase = {ss.A_ENVOYER: "un message attend de partir",
                 ss.ATTENTE: "une réponse était attendue",
                 ss.TRAITEMENT: "des demandes étaient en cours de validation",
                 ss.TERMINE: "session TERMINÉE"}.get(e["phase"], e["phase"])
        suite = ("Changer sa directive, ou injecter une consigne, la "
                 "rouvre ; ✚ en prépare une autre."
                 if e["phase"] == ss.TERMINE else
                 "▶ Démarrer la reprend ; sa directive peut être retouchée.")
        self.l_session.configure(
            text=f"REPRISE de « {nom} » — {e['tours']} tour(s), "
                 f"{e['etape']} étape(s), {phase}. {suite}")

    def _adopter(self, s: ss.Session) -> None:
        """Fait de `s` la session affichée : fil des échanges et descripteur."""
        self.session = s
        self.t_fil.configure(state="normal")
        self.t_fil.delete("1.0", "end")
        self.t_fil.configure(state="disabled")
        evenements = list(s.lire_journal())
        if len(evenements) > 1500:
            self._ecrire([(f"… {len(evenements) - 1500} événements plus "
                           "anciens sont dans journal.jsonl\n", "faible")])
            evenements = evenements[-1500:]
        for ev in evenements:
            self._ecrire(self._mise_en_forme(ev), suivre=False)
        self.t_fil.see("end")
        self._maj_injections()
        self._rafraichir_descripteur(True)

    def _ouvrir_dossier(self) -> None:
        """Le dossier de l'instance : sa mémoire, ses sauvegardes, ses
        sessions."""
        self._instance()
        dossier = self.instance.dossier if self.instance else self.racine
        dossier.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(dossier))          # noqa: S606 — dossier local
        except Exception as e:                                # noqa: BLE001
            messagebox.showinfo("InspectDB", f"{dossier}\n\n{e}")

    # ==================================================================
    # Commandes de la boucle
    # ==================================================================
    def _demarrer(self) -> None:
        if self.agent and self.agent.en_marche:
            if self.agent.en_pause:
                self._appliquer_reglages(muet=True)
                self.agent.reprendre()
            return
        nom = ss.nom_valide(self.v_session.get())
        if not nom:
            return self._refus("Donne un nom à la session.")
        params = self._parametres()
        perimetre = self._perimetre()
        if not self.simulation:
            if not params.serveur:
                return self._refus(
                    "Choisis une base dans la liste — le coffre n'en "
                    "propose aucune tant qu'aucun compte n'y est créé "
                    "(« 🔐 Comptes… »)." if self.au_coffre
                    else "Renseigne le serveur SQL Server.")
            if params.authentification == "sql" and not (
                    params.utilisateur and params.mot_de_passe):
                return self._refus(
                    "Ce compte n'a pas de mot de passe au coffre : "
                    "complète-le par « 🔐 Comptes… »." if self.au_coffre
                    else "Renseigne l'utilisateur et le mot de passe SQL "
                         "(il n'est jamais enregistré).")
        if not perimetre:
            return self._refus("Coche au moins une base dans le périmètre "
                               f"(« {self._nom_bouton} »).")
        reglages = self._lire_reglages()
        if reglages is None:
            return

        inst = self._instance(creer=True)
        self._nom_inst_vu = inst.nom
        directive = self.t_directive.get("1.0", "end").strip()
        contexte = self.t_contexte.get("1.0", "end").strip()
        a_l_ecran = self._est_ouverte(nom)
        s = self.session if a_l_ecran else inst.session(nom)
        e = s.etat
        ancienne = str(e.get("directive") or "").strip()
        if s.neuve:
            e["directive"] = directive
        elif not a_l_ecran:
            # Une session rouverte par son seul nom : la zone ne montrait pas
            # SA directive, on ne la lui impose donc pas.
            self.t_directive.delete("1.0", "end")
            self.t_directive.insert("1.0", ancienne)
        elif directive != ancienne:
            e["directive"] = directive
            if e["tours"]:
                # Copilot a déjà reçu l'ancienne : la nouvelle lui est dite
                # comme une consigne, qui prime — et qui rouvre une session
                # close.
                s.injecter("MA DIRECTIVE CHANGE — celle-ci remplace la "
                           "précédente :\n"
                           + (directive or protocole.DIRECTIVE_EXPLORATION))
        if e["phase"] == ss.TERMINE and not s.injections():
            self._adopter(s)
            return self._refus(
                "Cette session est terminée. Pour une autre demande sur la "
                "même instance, ✚ en prépare une neuve — elle partira de la "
                "mémoire. Pour prolonger celle-ci, change sa directive ou "
                "injecte une consigne (onglet Échanges), puis relance.")
        if s.neuve:
            e["connexion"] = params.publics()
        # Le prompt système du compte, tel qu'il vaut au coffre MAINTENANT :
        # chaque départ ouvre une conversation neuve, qui le reçoit en tête.
        e["prompt"] = self._prompt_systeme()
        e["contexte"] = contexte
        inst.contexte = contexte
        e["reglages"].update(reglages)
        # Une copie de la mémoire avant que la session n'y touche : une
        # session ratée ne l'abîme pas sans retour.
        inst.sauvegarder()
        s.definir_perimetre(perimetre)
        s.neuve = False
        if self.session is not s:
            self._adopter(s)
        self.c_session.configure(values=inst.sessions())
        self._maj_memoire()

        console = executeur = None
        if self.simulation:
            from .simulation import FauxCopilot, FauxExecuteur
            console, executeur = FauxCopilot(delai=1.2), FauxExecuteur()
        self.agent = Agent(s, params, self._valider_bloquant, self._signaler,
                           console=console, executeur=executeur)
        self.agent.demarrer()
        self._changer_etat("ouverture", "démarrage…")
        self.onglets.select(self.o_echanges)

    def _refus(self, message: str) -> None:
        self.l_etat.configure(text=message, style="Alerte.TLabel")
        if not self.silencieux:
            messagebox.showwarning("InspectDB", message)

    def _pause(self) -> None:
        if self.agent and self.agent.en_marche:
            self.agent.mettre_en_pause()
            self.l_etat.configure(text="pause demandée — elle prendra effet "
                                       "à la fin de l'étape en cours")

    def _arreter(self) -> None:
        if self.agent and self.agent.en_marche:
            self.agent.arreter()
            self.l_etat.configure(text="arrêt demandé…")

    def _conversation_neuve(self) -> None:
        if self.agent and self.agent.en_marche:
            self.agent.conversation_neuve()
            self._ecrire([("⟳ conversation neuve demandée : elle s'ouvrira "
                           "au prochain envoi, réamorcée avec la mémoire de "
                           "l'instance, la directive et le carnet.\n",
                           "faible")])
            if self.agent.en_pause:
                self.agent.reprendre()

    def _boutons(self) -> None:
        marche = bool(self.agent and self.agent.en_marche)
        pause = marche and self.agent.en_pause
        self.b_go.configure(
            text="▶ Reprendre" if pause else "▶ Démarrer",
            state="normal" if (pause or not marche) else "disabled")
        self.b_pause.configure(state="normal" if marche and not pause
                               else "disabled")
        self.b_stop.configure(state="normal" if marche else "disabled")
        self.b_neuve.configure(state="normal" if marche else "disabled")
        self.c_session.configure(state="disabled" if marche else "normal")

    def _changer_etat(self, etat: str, detail: str) -> None:
        self._etat = etat
        glyphe, couleur = theme.ETATS.get(etat, ("•", theme.FG_DIM))
        self.l_pastille.configure(text=glyphe, foreground=couleur)
        self.l_etat.configure(text=detail, style="TLabel")
        self._boutons()

    # ==================================================================
    # La pompe : ce qui remonte des autres fils
    # ==================================================================
    def _signaler(self, ev: dict) -> None:           # fil de l'agent
        self._file.put(("ev", ev))

    def _valider_bloquant(self, demande: dict,
                          stop: threading.Event) -> Optional[dict]:
        """Appelée par l'AGENT : dépose la demande, attend la décision."""
        boite: "queue.Queue" = queue.Queue(maxsize=1)
        self._file.put(("valider", demande, boite))
        while True:
            try:
                return boite.get(timeout=0.3)
            except queue.Empty:
                if stop.is_set():
                    self._file.put(("annuler", demande["id"]))
                    return None

    def _pomper(self) -> None:
        try:
            for _ in range(200):
                quoi, *reste = self._file.get_nowait()
                if quoi == "ev":
                    self._evenement(reste[0])
                elif quoi == "valider":
                    self._montrer_validation(*reste)
                elif quoi == "annuler":
                    if self._validation and \
                            self._validation[0]["id"] == reste[0]:
                        self._vider_validation()
                elif quoi == "bases":
                    self._bases_listees(*reste)
        except queue.Empty:
            pass
        d = self._desc()
        if d is not None and d.version != self._version_desc:
            self._rafraichir_descripteur()
        if d is not None and d.version != self._version_mem:
            self._version_mem = d.version
            self._maj_memoire()
        # Un fil d'agent mort sans l'avoir dit ne doit pas figer les boutons.
        if self.agent and not self.agent.en_marche \
                and self._etat not in ("termine", "erreur", "arrete"):
            self._changer_etat("arrete", "arrêté")
        self._pompe = self.after(80, self._pomper)

    def _evenement(self, ev: dict) -> None:
        if ev.get("type") == "etat":
            self._changer_etat(ev["etat"], ev.get("detail") or "")
            if ev["etat"] in ("termine", "erreur", "arrete"):
                self._vider_validation()
                self._rafraichir_descripteur(True)
                self._maj_memoire()
                if ev["etat"] == "termine" and not self.silencieux:
                    # Une directive se conclut par un compte rendu, au bout
                    # du fil des échanges ; une exploration, par la mémoire.
                    directive = self.session and str(
                        self.session.etat.get("directive") or "").strip()
                    self.onglets.select(self.o_echanges if directive
                                        else self.o_descripteur)
            return
        self._ecrire(self._mise_en_forme(ev))
        if ev.get("type") == "incident":
            self.onglets.select(self.o_echanges)
            self._sonner()
        if ev.get("type") in ("envoi", "reponse"):
            self._maj_injections()

    def _sonner(self) -> None:
        if not self.silencieux:
            self.bell()

    # ==================================================================
    # Le fil des échanges
    # ==================================================================
    def _ecrire(self, morceaux, suivre: bool = True) -> None:
        t = self.t_fil
        en_bas = t.yview()[1] > 0.97
        t.configure(state="normal")
        for texte, style in morceaux:
            t.insert("end", texte, style)
        t.configure(state="disabled")
        if suivre and en_bas:
            t.see("end")

    @staticmethod
    def _mise_en_forme(ev: dict) -> list:
        """Un événement du journal → des morceaux `(texte, style)`."""
        h = (ev.get("t") or "")[11:19]
        g = ev.get("type")
        ident = ev.get("id") or ""
        if g == "envoi":
            return [(f"\n▶ {h}  → Copilot  ({len(ev['texte'])} signes, "
                     f"conversation {ev.get('conversation')})\n", "envoi"),
                    (ev["texte"].rstrip() + "\n", "corps")]
        if g == "reponse":
            note = f" — {ev['note']}" if ev.get("note") else ""
            duree = f" en {ev['duree_s']} s" if ev.get("duree_s") else ""
            return [(f"\n◀ {h}  Copilot{duree}{note}\n", "entete"),
                    (ev["texte"].rstrip() + "\n", "corps")]
        if g == "action":
            a = ev.get("action") or {}
            out = [(f"  • {ident} demande : {ev.get('titre')}\n", "action")]
            if a.get("motif"):
                out.append((f"motif : {a['motif']}\n", "corps"))
            if a.get("requete"):
                out.append((a["requete"].strip() + "\n", "code"))
            return out
        if g == "validation_requete":
            if ev.get("ok") and ev.get("par") == "auto":
                regle = {"catalogue": "relevé de catalogue",
                         "agregats": "agrégats seuls"}.get(
                    ev.get("regle"), ev.get("regle"))
                return [(f"  ✓ {ident} requête exécutée sans validation "
                         f"({regle})\n", "bon")]
            if ev.get("ok"):
                return [(f"  ✓ {ident} requête approuvée"
                         f"{' (corrigée)' if ev.get('modifiee') else ''}\n",
                         "bon")]
            par = "la garde de lecture seule" if ev.get("par") == "garde" \
                else "le validateur"
            return [(f"  ✗ {ident} requête refusée par {par} : "
                     f"{ev.get('motif')}\n", "mauvais")]
        if g == "execution":
            if ev.get("erreur"):
                return [(f"  ⚙ {ident} erreur SQL : {ev['erreur']}\n",
                         "mauvais")]
            return [(f"  ⚙ {ident} exécutée : {ev.get('lignes')} ligne(s)"
                     f"{'+' if ev.get('tronque') else ''} en "
                     f"{ev.get('duree_s')} s\n", "faible")]
        if g == "validation_resultat":
            if ev.get("ok"):
                m = f" — masquées : {', '.join(ev['masques'])}" \
                    if ev.get("masques") else ""
                return [(f"  ✓ {ident} résultat transmis{m}\n", "bon")]
            return [(f"  ✗ {ident} résultat retenu : {ev.get('motif')}\n",
                     "mauvais")]
        if g == "consignation":
            out = [(f"  ✎ {ident} consigné : "
                    f"{', '.join(ev.get('acceptes') or []) or 'rien'}\n",
                    "bon")]
            for r in ev.get("rejets") or ():
                out.append((f"rejeté : {r}\n", "corps"))
            return out
        if g == "consultation":
            return [(f"  🔎 {ident} lecture de la mémoire "
                     f"({ev.get('quoi')})\n", "faible")]
        if g == "injection":
            return [(f"\n✍ {h}  consigne injectée — elle partira avec le "
                     "prochain message\n", "moi"),
                    (ev["texte"].rstrip() + "\n", "corps")]
        if g == "extraction":
            etape = f" de {ev['etape']}" if ev.get("etape") else ""
            if ev.get("erreur"):
                return [(f"\n📤 {h}  extraction{etape} en échec : "
                         f"{ev['erreur']}\n", "mauvais")]
            return [(f"\n📤 {h}  extraction{etape} : {ev.get('lignes')} "
                     f"ligne(s){' — PLAFOND atteint' if ev.get('tronque') else ''}"
                     f" → {ev.get('fichier')}\n", "moi")]
        if g == "incident":
            return [(f"\n⚠ {h}  {ev.get('message')}\n", "mauvais")]
        if g == "conversation":
            return [(f"\n— {h}  conversation n° {ev.get('numero')}"
                     f"{' (REPRISE)' if ev.get('reprise') else ''}"
                     f"{' · temporaire' if ev.get('temporaire') else ''} —\n",
                     "entete")]
        if g == "session":
            return [(f"\n═ {ev.get('t', '').replace('T', ' ')}  "
                     f"{'reprise' if ev.get('evenement') == 'reprise' else 'début'}"
                     " de session ═\n", "entete")]
        if g == "fin":
            out = [(f"\n✅ {h}  analyse terminée — "
                    f"{ev.get('avancement')}\n", "bon")]
            if ev.get("compte_rendu"):
                out += [("COMPTE RENDU DE COPILOT\n", "entete"),
                        (ev["compte_rendu"].rstrip() + "\n", "corps")]
            return out
        return [(f"  {g} {json.dumps(ev, ensure_ascii=False)[:300]}\n",
                 "faible")]

    # ------------------------------------------------------------------
    def _injecter_touche(self, _e) -> str:
        self._injecter()
        return "break"

    def _injecter(self) -> None:
        texte = self.t_injection.get("1.0", "end").strip()
        if not texte:
            return
        if self.session is None:
            self._charger_session()
            if self.session is None:
                return self._refus("Aucune session ouverte : démarre "
                                   "l'analyse, ou choisis une session "
                                   "existante, avant d'injecter une consigne.")
        ev = self.session.injecter(texte)
        if ev:
            self._ecrire(self._mise_en_forme(ev))
            self.t_injection.delete("1.0", "end")
        self._maj_injections()

    def _maj_injections(self) -> None:
        n = len(self.session.injections()) if self.session else 0
        marche = bool(self.agent and self.agent.en_marche)
        if not n:
            texte = ""
        elif not marche:
            texte = f"{n} en attente — partira à la reprise (▶)"
        elif self.agent.en_pause:
            texte = f"{n} en attente — « Reprendre » l'enverra"
        else:
            texte = f"{n} en attente du prochain envoi"
        self.l_injection.configure(text=texte)

    # ==================================================================
    # Validation
    # ==================================================================
    def _vider_validation(self) -> None:
        self._validation = None
        self.l_v_titre.configure(text="Rien à valider pour l'instant.")
        self.l_v_motif.configure(text=(
            "Chaque requête que Copilot demande s'affiche ici AVANT d'être "
            "exécutée, avec le motif qu'il en donne. Chaque résultat "
            "s'affiche ensuite AVANT de lui être transmis : tu peux le "
            "retenir, ou masquer des colonnes."))
        self.l_v_alerte.configure(text="")
        self.c_requete.grid_remove()
        self.c_resultat.grid_remove()
        self.v_refus.set("")
        for b in (self.b_oui, self.b_non, self.e_refus):
            b.configure(state="disabled")
        self.onglets.tab(self.o_validation, text="✋ Validation")

    def _montrer_validation(self, demande: dict, boite) -> None:
        self._validation = (demande, boite)
        requete = demande["genre"] == "requete"
        self.l_v_titre.configure(
            text=f"{demande['id']} · {'REQUÊTE à valider avant exécution' if requete else 'RÉSULTAT à valider avant transmission'}"
                 f" · {demande['titre']}")
        self.l_v_motif.configure(
            text=f"Motif donné par Copilot : {demande.get('motif') or '—'}")
        self.v_refus.set("")
        for b in (self.b_oui, self.b_non, self.e_refus):
            b.configure(state="normal")
        if requete:
            self.c_resultat.grid_remove()
            self.c_requete.grid()
            alerte = []
            if demande.get("erreur"):
                alerte.append(f"⛔ La requête corrigée est refusée par la "
                              f"garde : {demande['erreur']}")
            if demande.get("donnees"):
                alerte.append("⚠ Requête LIBRE : elle lit des tables de "
                              "données, pas seulement le catalogue. Vérifie "
                              "ce qu'elle remonte.")
            elif demande["nature"] == "catalogue":
                alerte.append("Relevé de catalogue prédéfini : métadonnées "
                              "seulement, texte non modifiable.")
            else:
                alerte.append("Requête libre (modifiable avant "
                              "approbation) — elle ne lit que le catalogue "
                              "système.")
            self.l_v_alerte.configure(text="\n".join(alerte))
            self.t_sql.configure(state="normal")
            self.t_sql.delete("1.0", "end")
            self.t_sql.insert("1.0", f"-- base : {demande['base']}\n"
                              if not demande["modifiable"] else "")
            self.t_sql.insert("end", demande["sql"])
            self.t_sql.configure(
                state="normal" if demande["modifiable"] else "disabled")
            self.b_oui.configure(text="✅ Exécuter (Ctrl+Entrée)")
            self.b_non.configure(text="❌ Refuser")
        else:
            self.c_requete.grid_remove()
            self.c_resultat.grid()
            self._remplir_grille(demande)
            self.b_oui.configure(text="✅ Transmettre à Copilot (Ctrl+Entrée)")
            self.b_non.configure(text="❌ Retenir")
        self.onglets.tab(self.o_validation, text="✋ Validation ●")
        self.onglets.select(self.o_validation)
        self._sonner()

    def _remplir_grille(self, demande: dict) -> None:
        colonnes = list(demande["colonnes"])
        lignes = demande["lignes"]
        a = self.a_grille
        a.delete(*a.get_children())
        montrees = colonnes[:GRILLE_MAX_COLONNES]
        a.configure(columns=[f"c{i}" for i in range(len(montrees))])
        for i, c in enumerate(montrees):
            a.heading(f"c{i}", text=c, anchor="w")
            a.column(f"c{i}", width=max(90, min(260, 9 * len(c) + 30)),
                     stretch=False, anchor="w")
        for l in lignes[:GRILLE_MAX_LIGNES]:
            a.insert("", "end", values=[
                "∅" if v is None else " ".join(str(v).split())[:200]
                for v in l[:GRILLE_MAX_COLONNES]])
        self.l_masques.delete(0, "end")
        for c in colonnes:
            self.l_masques.insert("end", c)
        if demande.get("erreur"):
            alerte = ("La requête a échoué. Le message d'erreur est un "
                      "résultat comme un autre : il ne part que si tu "
                      "l'approuves.")
        else:
            alerte = (f"{len(lignes)} ligne(s){'+' if demande['tronque'] else ''}"
                      f" en {demande['duree_s']:.2f} s · base "
                      f"{demande['base']}")
            if len(lignes) > GRILLE_MAX_LIGNES:
                alerte += f" · {GRILLE_MAX_LIGNES} premières affichées"
            if demande["nature"] == "catalogue":
                alerte += (" · relevé de catalogue : approuvé, il est rangé "
                           "dans le descripteur")
        if demande.get("auto") == "agregats":
            # Cette requête-là, rédigée par Copilot, tu ne l'as pas vue passer.
            alerte += ("\n⚡ Exécutée sans validation (agrégats seuls) : "
                       + " ".join(demande["sql"].split())[:700])
        elif demande.get("auto"):
            alerte += "\n⚡ Requête exécutée sans validation (réglages)"
        self.l_v_alerte.configure(text=alerte)
        self._apercu()

    def _masques(self) -> list[str]:
        return [self.l_masques.get(i) for i in self.l_masques.curselection()]

    def _apercu(self) -> None:
        if not self._validation:
            return
        demande = self._validation[0]
        if demande["genre"] != "resultat":
            return
        try:
            texte = demande["rendre"](self._masques())
        except Exception as e:                                # noqa: BLE001
            texte = f"(aperçu impossible : {e})"
        self.t_apercu.configure(state="normal")
        self.t_apercu.delete("1.0", "end")
        self.t_apercu.insert("1.0", texte)
        self.t_apercu.configure(state="disabled")

    def _approuver(self) -> None:
        if not self._validation:
            return
        demande, boite = self._validation
        if demande["genre"] == "requete":
            sql = demande["sql"]
            if demande["modifiable"]:
                sql = self.t_sql.get("1.0", "end").strip()
                verdict = garde_sql.analyser(sql)
                if not verdict:
                    self.l_v_alerte.configure(
                        text=f"⛔ Refusée par la garde de lecture seule : "
                             f"{verdict.motif}")
                    return
            decision = {"ok": True, "sql": sql}
        else:
            decision = {"ok": True, "masques": self._masques()}
        self._vider_validation()
        boite.put(decision)

    def _refuser(self) -> None:
        if not self._validation:
            return
        _demande, boite = self._validation
        motif = self.v_refus.get().strip()
        self._vider_validation()
        boite.put({"ok": False, "motif": motif})

    # ==================================================================
    # Descripteur
    # ==================================================================
    def _rafraichir_descripteur(self, force: bool = False) -> None:
        d = self._desc()
        a = self.a_desc
        if d is None:
            a.delete(*a.get_children())
            self.l_avancement.configure(
                text="Aucune mémoire pour cette instance : la première "
                     "session la commencera.")
            return
        if not force and self.onglets.select() != str(self.o_descripteur):
            return        # reconstruit quand on y viendra
        self._version_desc = d.version
        ouverts = {i for i in self._tous(a) if a.item(i, "open")}
        choisi = a.selection()
        a.delete(*a.get_children())
        with d.verrou:
            doc = d.d
            self.l_avancement.configure(
                text=f"« {self._nom_memoire()} » — {d.ligne_memoire()}")
            perim = {p.lower() for p in doc["perimetre"]}
            for b, base in sorted(doc["bases"].items()):
                # La mémoire entière : ce qui a été exploré, où que ce soit,
                # et les bases du périmètre en cours même encore vierges.
                if not base["releves"] and not base.get("description") \
                        and perim and b.lower() not in perim:
                    continue
                ib = f"b|{b}"
                a.insert("", "end", iid=ib, text=f"🗄 {b}",
                         values=(", ".join(sorted(base["releves"])) or
                                 "non relevée",),
                         tags=() if base["releves"] else ("vide",),
                         open=ib in ouverts or len(doc["perimetre"]) <= 3)
                for s, schema in sorted(base["schemas"].items()):
                    i_s = f"s|{b}|{s}"
                    a.insert(ib, "end", iid=i_s, text=f"📁 {s}",
                             values=(f"{len(schema['tables'])} objet(s)",),
                             open=i_s in ouverts)
                    for t, table in sorted(schema["tables"].items()):
                        decrite = bool(table.get("description"))
                        a.insert(i_s, "end", iid=f"t|{b}|{s}|{t}",
                                 text=("✓ " if decrite else "· ") + t,
                                 values=(f"{table.get('lignes')} l."
                                         if table.get("lignes") is not None
                                         else table.get("type", ""),),
                                 tags=() if decrite else ("vide",))
            n = len(doc["liens"])
            inter = sum(1 for l in doc["liens"] if l.get("inter_base"))
            a.insert("", "end", iid="liens", text="🔗 Tous les liens",
                     values=(str(n),))
            a.insert("", "end", iid="inter", text="🌉 Liens inter-base",
                     values=(str(inter),))
            a.insert("", "end", iid="synthese", text="📝 Synthèse et domaines",
                     values=("",))
            # Le FONCTIONNEMENT de l'instance, tel que les sessions l'ont
            # établi, et le registre de ces sessions.
            a.insert("", "end", iid="notes", text="📌 Notes de fonctionnement",
                     values=(str(len(doc["notes"])),), open="notes" in ouverts)
            for n in doc["notes"]:
                a.insert("notes", "end", iid=f"n|{n['id']}",
                         text=n["sujet"], values=(n["id"],))
            a.insert("", "end", iid="recettes", text="🧪 Recettes (requêtes "
                     "qui marchent)", values=(str(len(doc["recettes"])),),
                     open="recettes" in ouverts)
            for r in doc["recettes"]:
                a.insert("recettes", "end", iid=f"r|{r['id']}",
                         text=r["titre"], values=(r["id"],),
                         tags=() if r.get("eprouvee") else ("vide",))
            a.insert("", "end", iid="sessions", text="🗂 Sessions de "
                     "l'instance", values=(str(len(doc["sessions"])),),
                     open="sessions" in ouverts)
            for s in reversed(doc["sessions"]):
                a.insert("sessions", "end", iid=f"x|{s['nom']}",
                         text=s["nom"], values=(
                             {"terminee": "terminée", "en_cours": "en cours"}
                             .get(s.get("etat"), s.get("etat") or ""),))
        for i in choisi:
            if a.exists(i):
                a.selection_set(i)
                break

    def _tous(self, arbre, parent=""):
        for i in arbre.get_children(parent):
            yield i
            yield from self._tous(arbre, i)

    def _detail(self) -> None:
        d = self._desc()
        if d is None or not self.a_desc.selection():
            return
        iid = self.a_desc.selection()[0]
        try:
            with d.verrou:
                texte = self._texte_detail(d, iid)
        except Exception as e:                                # noqa: BLE001
            texte = f"(détail indisponible : {e})"
        self.t_detail.configure(state="normal")
        self.t_detail.delete("1.0", "end")
        self.t_detail.insert("1.0", texte)
        self.t_detail.configure(state="disabled")

    @staticmethod
    def _texte_detail(d, iid: str) -> str:
        doc = d.d
        if iid in ("liens", "inter"):
            liens = [l for l in doc["liens"]
                     if iid == "liens" or l.get("inter_base")]
            out = [f"{len(liens)} lien(s)", ""]
            for l in liens[:1500]:
                out.append(phrase_lien(l))
                if l.get("justification"):
                    out.append(f"      {l['justification']}")
                if l.get("preuves"):
                    out.append(f"      preuves : {', '.join(l['preuves'])}")
            return "\n".join(out)
        if iid == "synthese":
            out = ["SYNTHÈSE", doc.get("synthese") or "(pas encore écrite)",
                   "", "DOMAINES"]
            for nom, dom in d.exporter()["domaines"].items():
                out.append(f"• {nom} — {dom.get('description', '')}")
                out += [f"    {o}" for o in dom.get("objets", [])]
            return "\n".join(out)
        if iid == "notes":
            return "\n\n".join(
                [f"{len(doc['notes'])} NOTE(S) DE FONCTIONNEMENT — ce que "
                 "les sessions ont établi sur la façon dont l'instance "
                 "marche. Elles sont redites à Copilot au départ de chaque "
                 "session."]
                + [phrase_note(n) for n in reversed(doc["notes"])])
        if iid == "recettes":
            return "\n\n".join(
                [f"{len(doc['recettes'])} RECETTE(S) — des requêtes mises au "
                 "point par Copilot. « 📤 Extraire en CSV… » (onglet "
                 "Échanges) les exécute en entier vers un fichier."]
                + [phrase_recette(r) for r in reversed(doc["recettes"])])
        if iid == "sessions":
            return "\n\n".join(
                [f"{len(doc['sessions'])} SESSION(S) sur cette instance"]
                + d.sessions_passees())
        genre, *p = iid.split("|")
        if genre == "n":
            n = next(x for x in doc["notes"] if x["id"] == p[0])
            return "\n".join(
                [f"NOTE {n['id']} — {n['sujet']}", "", n["texte"], ""]
                + ([f"objets : {', '.join(n['objets'])}"] if n.get("objets")
                   else [])
                + [f"session : {n.get('session') or '?'} · le "
                   f"{(n.get('le') or '').replace('T', ' ')}",
                   f"preuves : {', '.join(n.get('preuves') or []) or '—'}"])
        if genre == "r":
            r = next(x for x in doc["recettes"] if x["id"] == p[0])
            return "\n".join([
                f"RECETTE {r['id']} — {r['titre']}", "",
                r.get("description") or "(sans description)", "",
                f"base : {r.get('base') or '(non précisée)'}",
                "éprouvée : " + ("oui — elle a tourné telle quelle"
                                 if r.get("eprouvee") else
                                 "non — jamais exécutée telle quelle"),
                f"session : {r.get('session') or '?'} · le "
                f"{(r.get('le') or '').replace('T', ' ')}", "",
                r["requete"], "",
                "« 📤 Extraire en CSV… » (onglet Échanges) l'exécute en "
                "entier vers un fichier."])
        if genre == "x":
            s = next(x for x in doc["sessions"] if x["nom"] == p[0])
            return "\n".join([
                f"SESSION {s['nom']}",
                f"du {(s.get('debut') or '?').replace('T', ' ')}"
                + (f" au {s['fin'].replace('T', ' ')}" if s.get("fin")
                   else " — non terminée"), "",
                "DIRECTIVE",
                s.get("directive") or "(aucune : exploration de l'instance)",
                "",
                "COMPTE RENDU", s.get("compte_rendu") or "(aucun)", "",
                "CARNET (où elle en était)", s.get("carnet") or "(vide)"])
        if genre == "b":
            base = doc["bases"][p[0]]
            out = [f"BASE {p[0]}", ""]
            for k in ("description", "domaine", "etat", "collation",
                      "compatibilite", "creee_le"):
                if base.get(k) not in (None, ""):
                    out.append(f"{k} : {base[k]}")
            out.append("relevés : " + (", ".join(
                f"{v} ({'complet' if r['complet'] else 'partiel'})"
                for v, r in base["releves"].items()) or "aucun"))
            liens = d.liens_de(base=p[0], inter_base=True)
            out += ["", f"Liens inter-base ({len(liens)}) :"]
            out += [f"  {phrase_lien(l)}" for l in liens[:300]]
            return "\n".join(out)
        if genre == "s":
            schema = doc["bases"][p[0]]["schemas"][p[1]]
            out = [f"SCHÉMA {p[0]}.{p[1]}", schema.get("description") or "",
                   ""]
            for t, table in sorted(schema["tables"].items()):
                out.append(f"{t} [{table.get('type')}] — "
                           f"{table.get('description') or '(à décrire)'}")
            if schema["routines"]:
                out += ["", "Routines :"] + [
                    f"  {n} [{r.get('type')}]"
                    for n, r in sorted(schema["routines"].items())]
            if schema["synonymes"]:
                out += ["", "Synonymes :"] + [
                    f"  {n} → {r.get('cible')}"
                    for n, r in sorted(schema["synonymes"].items())]
            return "\n".join(out)
        return d.fiche_table(qualifie(*p))

    def _ouvrir_structure(self) -> None:
        """La structure versée en fichiers — un Markdown par base explorée,
        plus la vue d'ensemble : on les remet à jour, puis on ouvre leur
        dossier."""
        self._instance()
        inst = self.instance
        if inst is None:
            return self._refus("Aucune mémoire pour cette instance : rien "
                               "n'a encore été versé.")
        inst.verser_structure()
        dossier = inst.dossier_structure
        if not dossier.is_dir():
            return self._refus("Rien n'a encore été relevé sur cette "
                               "instance : les fichiers de structure "
                               "viendront avec la première exploration.")
        self.l_etat.configure(text=f"structure versée dans {dossier}",
                              style="TLabel")
        if not self.silencieux:
            try:
                os.startfile(str(dossier))      # noqa: S606 — dossier local
            except Exception as e:                            # noqa: BLE001
                messagebox.showinfo("InspectDB", f"{dossier}\n\n{e}")

    def _exporter(self) -> None:
        d = self._desc()
        if d is None:
            return
        chemin = filedialog.asksaveasfilename(
            title="Exporter le descripteur", defaultextension=".json",
            initialfile=f"descripteur_{self._nom_memoire()}.json",
            filetypes=[("JSON", "*.json")])
        if chemin:
            Path(chemin).write_text(json.dumps(
                d.exporter(), ensure_ascii=False, indent=1),
                encoding="utf-8")

    # ------------------------------------------------------------------
    # Les connaissances en paquet — les emporter, les recevoir
    # ------------------------------------------------------------------
    def _exporter_paquet(self) -> None:
        if self._instance() is None:
            return self._refus("Aucune mémoire pour cette instance : rien à "
                               "exporter.")
        chemin = filedialog.asksaveasfilename(
            title="Exporter les connaissances de l'instance",
            defaultextension=".zip",
            initialfile=f"{self._nom_memoire()}_connaissances.zip",
            filetypes=[("Paquet de connaissances InspectDB", "*.zip")])
        if chemin:
            self._ecrire_paquet(Path(chemin))

    def _ecrire_paquet(self, chemin: Path) -> Optional[dict]:
        """Met la mémoire de l'instance à l'écran en paquet. Rend le
        manifeste, ou None si rien n'a été écrit."""
        inst = self._instance()
        if inst is None:
            self._refus("Aucune mémoire pour cette instance : rien à "
                        "exporter.")
            return None
        try:
            manifeste = echange.exporter(
                inst, chemin, self._cible() if self.au_coffre else "")
        except (echange.PaquetIllisible, OSError) as e:
            self._refus(f"Export des connaissances : {e}")
            return None
        self.l_etat.configure(text=f"connaissances exportées dans {chemin}",
                              style="TLabel")
        if not self.silencieux:
            messagebox.showinfo("InspectDB", (
                f"{chemin}\n\n{echange.resume(manifeste)}.\n\n"
                "Le paquet ne porte ni la trace des sessions, ni compte, ni "
                "mot de passe. Il décrit en revanche la structure de "
                "l'instance : ne le remets qu'à qui a le droit de la "
                "connaître."))
        return manifeste

    def _dialogue_import(self) -> None:
        if self.agent and self.agent.en_marche:
            return self._refus("L'import attend la fin de l'analyse en "
                               "cours : la mémoire est en train de s'écrire.")
        if not self._nom_instance():
            return self._refus("Choisis d'abord l'instance qui recevra les "
                               "connaissances.")
        chemin = filedialog.askopenfilename(
            title="Importer un paquet de connaissances",
            filetypes=[("Paquet de connaissances InspectDB", "*.zip"),
                       ("Tous les fichiers", "*.*")])
        if not chemin:
            return
        try:
            manifeste = echange.lire(Path(chemin))[0]
        except echange.PaquetIllisible as e:
            return self._refus(f"Import des connaissances : {e}")

        f = tk.Toplevel(self)
        f.title("Importer des connaissances")
        f.configure(bg=theme.BG, padx=16, pady=14)
        f.transient(self)
        f.resizable(False, False)
        ttk.Label(f, style="Titre.TLabel",
                  text=f"Vers la mémoire de « {self._cible()} »").pack(
            anchor="w")
        ttk.Label(f, wraplength=520, justify="left",
                  text=f"Paquet {echange.resume(manifeste)}.").pack(
            anchor="w", pady=(6, 10))
        v_mode = tk.StringVar(value="fusion")
        for mode, libelle in echange.MODES.items():
            tk.Radiobutton(
                f, text=libelle[0].upper() + libelle[1:], value=mode,
                variable=v_mode, bg=theme.BG, fg=theme.FG, anchor="w",
                selectcolor=theme.BG_ALT, activebackground=theme.BG,
                activeforeground=theme.FG, font=theme.POLICE,
                highlightthickness=0).pack(anchor="w")
        ttk.Label(f, style="Faible.TLabel", wraplength=520, justify="left",
                  text=("La mémoire d'ici est sauvegardée avant d'être "
                        "touchée (dossier « sauvegardes » de l'instance). "
                        "Les recettes du paquet repassent la garde de "
                        "lecture seule. Vérifie que le paquet décrit bien "
                        "la même instance : l'outil ne peut pas le "
                        "savoir.")).pack(anchor="w", pady=(10, 12))

        def importer() -> None:
            f.destroy()
            self._importer_paquet(Path(chemin), v_mode.get())

        bas = ttk.Frame(f)
        bas.pack(fill="x")
        ttk.Button(bas, text="Annuler", command=f.destroy).pack(side="right")
        ttk.Button(bas, text="Importer", style="Oui.TButton",
                   command=importer).pack(side="right", padx=8)
        f.grab_set()

    def _importer_paquet(self, chemin: Path,
                         mode: str = "fusion") -> Optional[list]:
        """Verse un paquet dans la mémoire de l'instance à l'écran. Rend le
        bilan en phrases, ou None si rien n'a été importé."""
        if self.agent and self.agent.en_marche:
            self._refus("L'import attend la fin de l'analyse en cours : la "
                        "mémoire est en train de s'écrire.")
            return None
        if not self._nom_instance():
            self._refus("Choisis d'abord l'instance qui recevra les "
                        "connaissances.")
            return None
        try:
            # Lu AVANT de créer quoi que ce soit : un fichier qui n'est pas
            # un paquet ne laisse pas un dossier d'instance vide derrière lui.
            echange.lire(chemin)
            inst = self._instance(creer=True)
            dit = echange.importer(inst, chemin, mode)
        except (echange.PaquetIllisible, ValueError, OSError) as e:
            self._refus(f"Import des connaissances : {e}")
            return None
        # Ce que l'import a changé vient à l'écran, sans toucher à ce que
        # l'utilisateur a saisi (nom de session, contexte déjà écrit, coches).
        self._nom_inst_vu = self._nom_instance()
        if not self.t_contexte.get("1.0", "end").strip() and inst.contexte:
            self.t_contexte.insert("1.0", inst.contexte)
        self.c_session.configure(values=inst.sessions())
        if not self.simulation and (not self._bases or self._bases_de):
            coches = set(self._perimetre())
            connues = set(self._bases)
            self._bases_de_la_memoire(inst)
            for nom, b in self._bases.items():
                if nom in connues:
                    b["coche"] = nom in coches and b["accessible"]
                    self._peindre_base(nom)
            self._compter_perimetre()
        self._maj_memoire()
        self._rafraichir_descripteur(True)
        self.l_etat.configure(text="connaissances importées — " + dit[2],
                              style="TLabel")
        if not self.silencieux:
            messagebox.showinfo("InspectDB", "\n\n".join(dit))
        return dit

    # ------------------------------------------------------------------
    # L'extraction CSV — une requête de la session, rejouée en entier
    # ------------------------------------------------------------------
    def _csv_affiche(self) -> None:
        """Les lignes du résultat À L'ÉCRAN, telles quelles, sans rien
        réexécuter."""
        if not self._validation or self._validation[0]["genre"] != "resultat":
            return
        demande = self._validation[0]
        chemin = filedialog.asksaveasfilename(
            title="Enregistrer ces lignes", defaultextension=".csv",
            initialfile=f"{self.session.nom}_{demande['id']}.csv",
            filetypes=[("CSV (Excel)", "*.csv")])
        if chemin:
            self._ecrire_csv_affiche(demande, Path(chemin))

    def _ecrire_csv_affiche(self, demande: dict, chemin: Path) -> None:
        try:
            n = extraction.ecrire_csv(chemin, demande["colonnes"],
                                      demande["lignes"])
            erreur = ""
        except OSError as e:
            n, erreur = 0, f"écriture impossible : {e}"
        ev = self.session.journal(
            "extraction", etape=demande["id"], source="affichage",
            fichier=str(chemin), lignes=n, tronque=bool(demande["tronque"]),
            erreur=erreur)
        self._ecrire(self._mise_en_forme(ev))
        self.l_v_alerte.configure(text=(
            f"⛔ {erreur}" if erreur else
            f"💾 {n} ligne(s) écrite(s) dans {chemin}" + (
                " — ce n'est que le DÉBUT du résultat (plafond de lignes "
                "rapatriées) : « Tout extraire en CSV… » rejoue la requête "
                "en entier." if demande["tronque"] else "")))

    def _dialogue_extraction(self, etape: str = "") -> None:
        if getattr(self, "_f_extraction", None) is not None \
                and self._f_extraction.winfo_exists():
            self._f_extraction.lift()
            return
        if self.session is None:
            self._charger_session()
        self._instance()
        d = self._desc()
        recettes = []
        if d is not None:
            with d.verrou:
                recettes = [dict(r) for r in reversed(d.d["recettes"])]
        # Les RECETTES de la mémoire d'abord — ce sont les requêtes mises au
        # point pour être rejouées —, puis les requêtes de la session.
        liste = [{
            "id": r["id"], "t": r.get("le") or "", "nature": "recette",
            "base": r.get("base") or "", "sql": r["requete"], "params": [],
            "motif": r["titre"] + (f" — {r['description']}"
                                   if r.get("description") else ""),
            "lignes": None, "tronque": False, "erreur": "",
            "eprouvee": bool(r.get("eprouvee"))} for r in recettes]
        if self.session is not None:
            liste += extraction.requetes(self.session)
        if not liste:
            return self._refus(
                "Rien à extraire : aucune requête exécutée dans cette "
                "session, aucune recette dans la mémoire de l'instance.")
        par_id = {r["id"]: r for r in liste}
        perimetre = (list(self.session.etat["perimetre"])
                     if self.session is not None else self._perimetre())
        reglages = (self.session.etat["reglages"] if self.session is not None
                    else ss.REGLAGES_DEFAUT)
        prefixe = (self.session.nom if self.session is not None
                   else self._nom_memoire())

        f = self._f_extraction = tk.Toplevel(self)
        f.title("Extraire en CSV")
        f.configure(bg=theme.BG, padx=12, pady=10)
        f.geometry("1120x700")
        f.transient(self)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        f.rowconfigure(3, weight=2)
        ttk.Label(f, wraplength=1080, justify="left", text=(
            "Choisis une RECETTE de la mémoire de l'instance, ou une requête "
            "de la session : elle est exécutée en entier contre l'instance, "
            "et ses lignes vont droit dans un fichier CSV sur ton poste — "
            "rien ne part chez Copilot. Tu peux la retoucher avant (retirer "
            "un TOP ou un OFFSET … FETCH pour tout avoir) ; la garde de "
            "lecture seule s'applique.")).grid(
            row=0, column=0, sticky="w", pady=(0, 8))

        haut = ttk.Frame(f)
        haut.grid(row=1, column=0, sticky="nsew")
        colonnes = [("etape", "Étape", 70), ("heure", "Quand", 90),
                    ("nature", "Nature", 80), ("base", "Base", 150),
                    ("lignes", "Lignes vues", 90), ("motif", "Motif", 580)]
        arbre = ttk.Treeview(haut, show="headings", selectmode="browse",
                             columns=[c for c, _, _ in colonnes], height=8)
        for cle, titre, largeur in colonnes:
            arbre.heading(cle, text=titre, anchor="w")
            arbre.column(cle, width=largeur, anchor="w",
                         stretch=cle == "motif")
        theme.avec_ascenseur(haut, arbre)
        for r in liste:
            recette = r["nature"] == "recette"
            if recette:
                vues = "éprouvée" if r.get("eprouvee") else "à éprouver"
            else:
                vues = "erreur" if r["erreur"] else (
                    "—" if r["lignes"] is None else
                    f"{r['lignes']}{'+' if r['tronque'] else ''}")
            arbre.insert("", "end", iid=r["id"], values=(
                r["id"], r["t"][:10] if recette else r["t"][11:19],
                r["nature"], r["base"] or "master", vues,
                " ".join(r["motif"].split())[:200]))

        ttk.Label(f, text="Requête à exécuter (modifiable)",
                  style="Faible.TLabel").grid(row=2, column=0, sticky="w",
                                              pady=(8, 2))
        milieu = ttk.Frame(f)
        milieu.grid(row=3, column=0, sticky="nsew")
        t_sql = theme.zone_texte(milieu, font=theme.MONO, wrap="none",
                                 undo=True, height=12)
        theme.avec_ascenseur(milieu, t_sql, horizontal=True)

        v_base = tk.StringVar()
        v_plafond = tk.StringVar(value="1000000")
        v_delai = tk.StringVar(value=str(max(120, int(
            reglages.get("delai_requete_s") or 30))))
        opt = ttk.Frame(f)
        opt.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(opt, text="Base").pack(side="left")
        ttk.Combobox(opt, textvariable=v_base, values=perimetre, width=28,
                     state="readonly").pack(side="left", padx=(6, 16))
        ttk.Label(opt, text="Plafond de lignes (0 = tout)").pack(side="left")
        ttk.Entry(opt, textvariable=v_plafond, width=10).pack(
            side="left", padx=(6, 16))
        ttk.Label(opt, text="Délai de la requête (s)").pack(side="left")
        ttk.Entry(opt, textvariable=v_delai, width=6).pack(side="left",
                                                           padx=(6, 0))
        l_etat = ttk.Label(f, text="", wraplength=1080, justify="left")
        l_etat.grid(row=5, column=0, sticky="w", pady=(8, 4))
        bas = ttk.Frame(f)
        bas.grid(row=6, column=0, sticky="e")

        cours = {"coupe": None, "etape": ""}

        def choisir(_e=None) -> None:
            sel = arbre.selection()
            if not sel:
                return
            r = par_id[sel[0]]
            cours["etape"] = r["id"]
            t_sql.delete("1.0", "end")
            # Les paramètres liés d'un relevé de catalogue sont écrits en
            # clair : la requête affichée est celle qui s'exécute.
            t_sql.insert("1.0", sqlserver.texte_avec_parametres(
                r["sql"], r["params"]))
            v_base.set(r["base"])
        arbre.bind("<<TreeviewSelect>>", choisir)

        def dire(texte: str, style: str = "TLabel") -> None:
            l_etat.configure(text=texte, style=style)

        def lancer() -> None:
            sql = t_sql.get("1.0", "end").strip()
            _propre, refus = extraction.controler(sql, v_base.get(), perimetre)
            if refus:
                return dire(f"⛔ {refus}", "Erreur.TLabel")
            try:
                plafond, delai = int(v_plafond.get() or 0), int(v_delai.get())
                if plafond < 0 or delai < 1:
                    raise ValueError
            except ValueError:
                return dire("⛔ plafond et délai : des nombres entiers.",
                            "Erreur.TLabel")
            params = self._parametres()
            if not self.simulation:
                if not params.serveur or (
                        params.authentification == "sql" and not (
                            params.utilisateur and params.mot_de_passe)):
                    return dire(
                        "⛔ Choisis dans l'onglet « Instance et périmètre » "
                        "une base dont l'entrée du coffre est complète."
                        if self.au_coffre else
                        "⛔ Renseigne le serveur, l'utilisateur et le mot de "
                        "passe dans l'onglet « Instance et périmètre ».",
                        "Erreur.TLabel")
            chemin = filedialog.asksaveasfilename(
                parent=f, title="Enregistrer l'extraction",
                defaultextension=".csv",
                initialfile=f"{prefixe}_{cours['etape'] or 'extraction'}.csv",
                filetypes=[("CSV (Excel)", "*.csv")])
            if not chemin:
                return
            b_go.configure(state="disabled")
            b_stop.configure(state="normal")
            dire("connexion à l'instance…")
            cours["coupe"] = threading.Event()
            boite = self._extraire(sql, v_base.get(), Path(chemin), plafond,
                                   delai, params, cours["coupe"])
            suivre(boite, sql, v_base.get(), Path(chemin), cours["etape"])

        def suivre(boite, sql, base, chemin, etape) -> None:
            fini = None
            try:
                while True:
                    quoi, valeur = boite.get_nowait()
                    if quoi == "fin":
                        fini = valeur
                    elif f.winfo_exists():
                        dire(f"{valeur:,} ligne(s) écrite(s)…".replace(",", " "))
            except queue.Empty:
                pass
            if fini is None:
                self.after(150, lambda: suivre(boite, sql, base, chemin, etape))
                return
            self._extraction_finie(fini, sql, base, chemin, etape)
            if f.winfo_exists():
                b_go.configure(state="normal")
                b_stop.configure(state="disabled")
                if fini.erreur:
                    dire(f"⛔ {fini.erreur}", "Erreur.TLabel")
                else:
                    nombre = f"{fini.nombre:,}".replace(",", " ")
                    dire(f"✅ {nombre} ligne(s) en {fini.duree_s:.1f} s "
                         f"→ {chemin}" + (
                             " — PLAFOND atteint : le fichier ne contient "
                             "pas tout." if fini.tronque else ""),
                         "Alerte.TLabel" if fini.tronque else "TLabel")

        def fermer() -> None:
            if cours["coupe"] is not None:
                cours["coupe"].set()
            f.destroy()

        ttk.Button(bas, text="Fermer", command=fermer).pack(side="right")
        b_stop = ttk.Button(bas, text="⏹ Interrompre", state="disabled",
                            command=lambda: cours["coupe"].set())
        b_stop.pack(side="right", padx=8)
        b_go = ttk.Button(bas, text="📤 Extraire vers un CSV…",
                          style="Oui.TButton", command=lancer)
        b_go.pack(side="right")
        f.protocol("WM_DELETE_WINDOW", fermer)
        arbre.selection_set(etape if etape in par_id else liste[0]["id"])
        arbre.see(arbre.selection()[0])
        choisir()

    def _extraire(self, sql: str, base: str, chemin: Path, plafond: int,
                  delai: int, params: sqlserver.Parametres,
                  coupe: threading.Event) -> "queue.Queue":
        """Lance l'extraction sur SA PROPRE connexion, dans son fil : elle ne
        dérange pas celle de la boucle. Rend la file où suivre l'avancement
        (`("progres", n)` puis `("fin", Resultat)`)."""
        boite: "queue.Queue" = queue.Queue()
        perimetre = (list(self.session.etat["perimetre"])
                     if self.session is not None else self._perimetre())
        simulation = self.simulation

        def travail() -> None:
            if simulation:
                from .simulation import FauxExecuteur
                ex = FauxExecuteur()
            else:
                ex = sqlserver.Executeur(params, delai)
            try:
                ok, motif = ex.connecter()
                res = extraction.vers_csv(
                    ex, sql, base, [], chemin, perimetre, plafond, coupe,
                    lambda n: boite.put(("progres", n))) if ok \
                    else sqlserver.Resultat(erreur=motif)
            except Exception as e:                            # noqa: BLE001
                res = sqlserver.Resultat(erreur=f"extraction impossible : {e}")
            finally:
                ex.fermer()
            boite.put(("fin", res))
        threading.Thread(target=travail, daemon=True,
                         name="extraction-csv").start()
        return boite

    def _extraction_finie(self, res, sql: str, base: str, chemin: Path,
                          etape: str) -> None:
        """La trace : la requête, le fichier, le nombre de lignes — jamais
        les lignes elles-mêmes. Dans le journal de la session ; hors session,
        dans celui de l'instance."""
        champs = dict(etape=etape, source="requete", base=base, sql=sql,
                      fichier=str(chemin), lignes=res.nombre,
                      tronque=res.tronque, duree_s=round(res.duree_s, 1),
                      erreur=res.erreur)
        if self.session is not None:
            self._ecrire(self._mise_en_forme(
                self.session.journal("extraction", **champs)))
        elif self.instance is not None:
            self.instance.journal("extraction", **champs)
        # Une recette qui vient de tourner en entier est désormais éprouvée.
        d = self._desc()
        if d is not None and not res.erreur and d.eprouver(sql):
            d.enregistrer()

    # ------------------------------------------------------------------
    # Le diagramme de classes UML, tiré du descripteur
    # ------------------------------------------------------------------
    UML_FORMATS = [("Page HTML — s'ouvre dans le navigateur", ".html"),
                   ("Mermaid (.mmd)", ".mmd"),
                   ("Markdown + Mermaid (.md)", ".md"),
                   ("PlantUML (.puml)", ".puml")]
    UML_COLONNES = [("toutes les colonnes", "toutes"),
                    ("clés seulement (PK, FK)", "cles"),
                    ("aucune colonne", "aucune")]
    UML_DECOUPES = [("un seul diagramme", ""),
                    ("un diagramme par base", "base"),
                    ("un diagramme par domaine", "domaine")]

    def _dialogue_uml(self) -> None:
        d = self._desc()
        if d is None:
            return
        doc = d.exporter()
        f = tk.Toplevel(self)
        f.title("Diagramme de classes UML")
        f.configure(bg=theme.BG, padx=14, pady=12)
        f.transient(self)
        f.resizable(False, False)
        v = {"format": tk.StringVar(value=self.UML_FORMATS[0][0]),
             "base": tk.StringVar(value="(toutes)"),
             "domaine": tk.StringVar(value="(tous)"),
             "colonnes": tk.StringVar(value=self.UML_COLONNES[0][0]),
             "decouper": tk.StringVar(value=self.UML_DECOUPES[0][0]),
             "liees": tk.BooleanVar(value=False),
             "descriptions": tk.BooleanVar(value=False)}
        listes = [
            ("Format", "format", [l for l, _ in self.UML_FORMATS]),
            ("Base", "base", ["(toutes)"] + uml.groupes(doc, "base")),
            ("Domaine", "domaine", ["(tous)"] + uml.groupes(doc, "domaine")),
            ("Colonnes", "colonnes", [l for l, _ in self.UML_COLONNES]),
            ("Découpage", "decouper", [l for l, _ in self.UML_DECOUPES])]
        for i, (libelle, cle, valeurs) in enumerate(listes):
            ttk.Label(f, text=libelle).grid(row=i, column=0, sticky="w",
                                            pady=4, padx=(0, 12))
            ttk.Combobox(f, textvariable=v[cle], values=valeurs, width=42,
                         state="readonly").grid(row=i, column=1, sticky="w")
        n = len(listes)
        ttk.Checkbutton(f, text="Seulement les tables qui portent un lien",
                        variable=v["liees"]).grid(
            row=n, column=0, columnspan=2, sticky="w", pady=(8, 2))
        ttk.Checkbutton(f, text="Description de chaque table en note",
                        variable=v["descriptions"]).grid(
            row=n + 1, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Label(f, style="Faible.TLabel", wraplength=470, justify="left",
                  text=("Une instance entière ne tient pas sur un diagramme "
                        "lisible : filtre par base ou par domaine, ou "
                        "découpe. Une table d'en face hors sélection reste "
                        "dessinée, vide, marquée « externe ».\n"
                        "La page HTML charge la bibliothèque Mermaid depuis "
                        "Internet ; le schéma, lui, reste sur le poste. "
                        "PlantUML demande Java — n'utilise pas le serveur "
                        "PlantUML public, il recevrait la structure de "
                        "l'instance.")).grid(
            row=n + 2, column=0, columnspan=2, sticky="w", pady=(10, 10))

        def enregistrer() -> None:
            ext = dict(self.UML_FORMATS)[v["format"].get()]
            options = {
                "bases": [] if v["base"].get() == "(toutes)"
                else [v["base"].get()],
                "domaine": "" if v["domaine"].get() == "(tous)"
                else v["domaine"].get(),
                "colonnes": dict(self.UML_COLONNES)[v["colonnes"].get()],
                "liees": v["liees"].get(),
                "descriptions": v["descriptions"].get()}
            chemin = filedialog.asksaveasfilename(
                parent=f, title="Enregistrer le diagramme",
                defaultextension=ext,
                initialfile=f"uml_{self._nom_memoire()}{ext}",
                filetypes=[(v["format"].get(), f"*{ext}")])
            if not chemin:
                return
            faits = self._ecrire_uml(
                Path(chemin).with_suffix(ext), options,
                dict(self.UML_DECOUPES)[v["decouper"].get()])
            if faits is not None:
                f.destroy()

        bas = ttk.Frame(f)
        bas.grid(row=n + 3, column=0, columnspan=2, sticky="e")
        ttk.Button(bas, text="Annuler", command=f.destroy).pack(side="right")
        ttk.Button(bas, text="Enregistrer…", style="Oui.TButton",
                   command=enregistrer).pack(side="right", padx=8)
        f.grab_set()

    def _ecrire_uml(self, chemin: Path, options: dict,
                    decouper: str = "") -> Optional[list]:
        """Écrit le ou les diagrammes ; ouvre une page HTML unique."""
        try:
            faits = uml.ecrire(self._desc().exporter(), chemin,
                               decouper, **options)
        except (OSError, ValueError) as e:
            if not self.silencieux:
                messagebox.showerror("InspectDB", f"Diagramme UML : {e}")
            return None
        if not self.silencieux:
            if not faits:
                messagebox.showinfo("InspectDB", "Rien à dessiner : aucun "
                                    "groupe dans le descripteur.")
            elif len(faits) == 1 and faits[0][0].suffix == ".html":
                os.startfile(faits[0][0])                    # noqa: S606
            else:
                messagebox.showinfo("InspectDB", "\n".join(
                    f"{c.name} — {nc} classe(s), {na} association(s)"
                    for c, nc, na in faits[:25]))
        return faits

    # ==================================================================
    # Réglages
    # ==================================================================
    def _lire_reglages(self) -> Optional[dict]:
        out = {}
        for cle, libelle, genre in REGLAGES_UI:
            v = self.v_reglages[cle].get()
            if genre == "entier":
                try:
                    out[cle] = int(str(v).strip())
                    if out[cle] < 0 or (out[cle] == 0 and
                                        cle != "tours_par_conversation"):
                        raise ValueError
                except ValueError:
                    self._refus(f"Réglage « {libelle} » : un entier positif "
                                "est attendu.")
                    return None
            elif genre == "booleen":
                out[cle] = bool(v)
            else:
                out[cle] = str(v).strip() or ss.REGLAGES_DEFAUT[cle]
        return out

    def _appliquer_reglages(self, muet: bool = False) -> None:
        reglages = self._lire_reglages()
        if reglages is None or not self.session:
            return
        # Mise à jour EN PLACE : l'agent lit ce même dictionnaire.
        self.session.etat["reglages"].update(reglages)
        if not muet:
            self.l_etat.configure(text="réglages appliqués — pris en compte "
                                       "dès la prochaine étape")

    # ==================================================================
    def _fermer(self) -> None:
        if self.agent and self.agent.en_marche:
            if not self.silencieux and not messagebox.askokcancel(
                    "InspectDB", "Une analyse est en cours. L'arrêter et "
                                 "quitter ? L'état est enregistré : la "
                                 "session pourra être reprise."):
                return
            self.agent.arreter()
            self.agent.attendre(8)
        self.destroy()


def lancer(simulation: bool = False,
           coffre: Optional[coffres.Coffre] = None) -> None:
    try:                       # texte net sur les écrans à forte densité
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:                                         # noqa: BLE001
        pass
    App(simulation=simulation, coffre=coffre).mainloop()
