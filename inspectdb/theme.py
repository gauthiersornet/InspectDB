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
"""La palette — reprise d'I.V.A. (`core/ui/theme.py`).

Sombre et dense : on passe des heures devant cette fenêtre à valider des
requêtes. Trois choses qui ne se devinent pas, héritées telles quelles :
« clam » est le seul thème ttk qui accepte qu'on lui impose ses couleurs ; une
liste déroulante a deux moitiés et le style n'en atteint qu'une ; la molette
ne doit pas dérégler une liste qu'on survole.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

BG = "#1e1f24"
BG_ALT = "#26272e"
BG_SEL = "#33343c"
FG = "#e8e8ea"
FG_DIM = "#9a9aa5"
ACCENT = "#4f8cff"
VERT = "#3ddc84"
ORANGE = "#ffb454"
ROUGE = "#ff6b6b"
BORDURE = "#3a3b44"

POLICE = ("Segoe UI Emoji", 9)
POLICE_GRAS = ("Segoe UI Emoji", 10, "bold")
MONO = ("Consolas", 10)

# L'état de la boucle : la pastille, et sa couleur.
ETATS = {
    "arrete": ("⚫", FG_DIM), "ouverture": ("⏳", FG_DIM),
    "connexion": ("🔐", ORANGE), "marche": ("🟢", VERT),
    "copilot": ("🤔", ACCENT), "sql": ("⚙", ACCENT),
    "validation": ("✋", ORANGE), "pause": ("⏸", ORANGE),
    "termine": ("✅", VERT), "erreur": ("❌", ROUGE),
}


def poser(racine: tk.Misc) -> ttk.Style:
    racine.configure(bg=BG)
    s = ttk.Style(racine)
    try:
        s.theme_use("clam")
    except tk.TclError:
        pass
    s.configure(".", background=BG, foreground=FG, fieldbackground=BG_ALT,
                font=POLICE)
    s.configure("TFrame", background=BG)
    s.configure("TLabel", background=BG, foreground=FG)
    s.configure("Faible.TLabel", background=BG, foreground=FG_DIM)
    s.configure("Titre.TLabel", background=BG, foreground=FG, font=POLICE_GRAS)
    s.configure("Alerte.TLabel", background=BG, foreground=ORANGE)
    s.configure("Erreur.TLabel", background=BG, foreground=ROUGE)
    s.configure("Bon.TLabel", background=BG, foreground=VERT)

    s.configure("TNotebook", background=BG, borderwidth=0)
    s.configure("TNotebook.Tab", background=BG_ALT, foreground=FG_DIM,
                padding=(14, 6), font=POLICE)
    s.map("TNotebook.Tab", background=[("selected", BG_SEL)],
          foreground=[("selected", FG)])
    s.configure("TLabelframe", background=BG, foreground=FG_DIM,
                bordercolor=BORDURE)
    s.configure("TLabelframe.Label", background=BG, foreground=FG_DIM)
    s.configure("TPanedwindow", background=BG)
    s.configure("TCheckbutton", background=BG, foreground=FG,
                indicatorcolor=BG_ALT)
    s.map("TCheckbutton", background=[("active", BG)],
          indicatorcolor=[("selected", ACCENT), ("pressed", ACCENT)])

    s.configure("TCombobox", fieldbackground=BG_ALT, background=BG_ALT,
                foreground=FG, arrowcolor=FG, selectbackground=BG_ALT,
                selectforeground=FG, bordercolor=BORDURE, lightcolor=BG_ALT,
                darkcolor=BG_ALT)
    s.map("TCombobox",
          fieldbackground=[("readonly", BG_ALT), ("disabled", BG)],
          foreground=[("readonly", FG), ("disabled", FG_DIM)],
          selectbackground=[("readonly", BG_ALT), ("focus", BG_ALT)],
          selectforeground=[("readonly", FG), ("focus", FG)])
    racine.option_add("*TCombobox*Listbox.background", BG_ALT)
    racine.option_add("*TCombobox*Listbox.foreground", FG)
    racine.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    racine.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    racine.option_add("*TCombobox*Listbox.font", POLICE)
    for classe in ("TCombobox", "TSpinbox"):
        racine.bind_class(classe, "<MouseWheel>", lambda _e: None)

    s.configure("TEntry", fieldbackground=BG_ALT, foreground=FG,
                insertcolor=FG, bordercolor=BORDURE, lightcolor=BG_ALT,
                darkcolor=BG_ALT)
    s.map("TEntry", fieldbackground=[("disabled", BG)],
          foreground=[("disabled", FG_DIM)])
    s.configure("TButton", font=POLICE, background=BG_ALT, foreground=FG,
                bordercolor=BORDURE, focuscolor=BG_ALT, padding=(10, 5))
    s.map("TButton", background=[("active", BG_SEL), ("disabled", BG)],
          foreground=[("disabled", FG_DIM)])
    s.configure("TMenubutton", font=POLICE, background=BG_ALT, foreground=FG,
                bordercolor=BORDURE, arrowcolor=FG_DIM, padding=(10, 5))
    s.map("TMenubutton", background=[("active", BG_SEL), ("disabled", BG)],
          foreground=[("disabled", FG_DIM)])
    s.configure("Marche.TButton", font=POLICE_GRAS, padding=(16, 7))
    s.configure("Oui.TButton", font=POLICE_GRAS, padding=(16, 8),
                foreground=VERT)
    s.configure("Non.TButton", font=POLICE_GRAS, padding=(16, 8),
                foreground=ROUGE)

    s.configure("Treeview", background=BG_ALT, fieldbackground=BG_ALT,
                foreground=FG, bordercolor=BORDURE, borderwidth=0,
                rowheight=22)
    s.configure("Treeview.Heading", background=BG_SEL, foreground=FG_DIM,
                relief="flat", font=POLICE)
    s.map("Treeview", background=[("selected", ACCENT)],
          foreground=[("selected", "#ffffff")])
    s.map("Treeview.Heading", background=[("active", BG_SEL)])
    s.configure("TScrollbar", background=BG_ALT, troughcolor=BG,
                bordercolor=BG, arrowcolor=FG_DIM)
    s.map("TScrollbar", background=[("active", BG_SEL)])
    return s


def zone_texte(parent, **kw) -> tk.Text:
    """Un `tk.Text` accordé à la palette — le style ttk ne l'atteint pas."""
    defauts = dict(background=BG_ALT, foreground=FG, insertbackground=FG,
                   selectbackground=ACCENT, selectforeground="#ffffff",
                   relief="flat", borderwidth=0, highlightthickness=1,
                   highlightbackground=BORDURE, highlightcolor=BORDURE,
                   font=POLICE, wrap="word", padx=6, pady=4)
    defauts.update(kw)
    return tk.Text(parent, **defauts)


def avec_ascenseur(parent, widget, horizontal: bool = False) -> None:
    """Pose `widget` dans `parent` (grille) avec ses barres de défilement."""
    parent.rowconfigure(0, weight=1)
    parent.columnconfigure(0, weight=1)
    widget.grid(row=0, column=0, sticky="nsew")
    v = ttk.Scrollbar(parent, orient="vertical", command=widget.yview)
    v.grid(row=0, column=1, sticky="ns")
    widget.configure(yscrollcommand=v.set)
    if horizontal:
        h = ttk.Scrollbar(parent, orient="horizontal", command=widget.xview)
        h.grid(row=1, column=0, sticky="ew")
        widget.configure(xscrollcommand=h.set)
