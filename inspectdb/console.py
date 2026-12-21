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
"""Les GESTES dans la console Copilot M365 — la seule partie qui touche Edge.

Repris du connecteur Copilot d'I.V.A. (`AIConnector/copilot/console.py`), dont
viennent les sélecteurs — tous RELEVÉS sur la vraie page — et trois lois
apprises en séance :

  • l'API synchrone de Playwright est liée au fil qui l'a créée : un seul fil
    possède la page, et l'on lui parle par une file (`sur`) ;
  • un envoi se VÉRIFIE : le texte doit être dans le champ avant Entrée, et le
    champ doit s'être vidé après. Un champ vide ne prouve rien s'il n'a jamais
    été rempli ;
  • on attend la réponse NEUVE (un bloc de plus, ou un texte qui a changé),
    jamais « la dernière réponse » — qui est encore la précédente tant que
    Copilot n'a pas commencé à écrire.

Tout ce qui dépend de la page est dans les tables ci-dessous. La console
changera ; c'est ici, et seulement ici, qu'il faudra recalibrer.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("inspectdb.console")

ACCUEIL = "https://m365.cloud.microsoft/chat/"

# La zone de saisie est un SPAN contenteditable (relevé août 2026).
SAISIE = ('#m365-chat-editor-target-element',
          '[role="textbox"][contenteditable="true"]',
          'span[contenteditable="true"]',
          'div[contenteditable="true"]',
          'textarea[data-testid="chat-input"]', 'textarea')

# Le CONTENU d'une réponse. Surtout pas un conteneur plus large : on lirait
# toute la conversation.
REPONSE = ('[data-testid="markdown-reply"]',
           '[data-testid="chat-message-assistant"]',
           '[data-content="ai-message"]')

# Le bouton d'arrêt : lui seul répond à « la console écrit-elle encore ? ».
ARRET = ('button:has(.fai-SendButton__stopBackground)',
         '.fai-SendButton__stopBackground',
         'button[aria-label*="génération" i]',
         'button[aria-label*="Stop generating" i]',
         'button[aria-label*="Stop responding" i]',
         'button[title*="génération" i]',
         '[data-testid*="stop" i]')

TEMPORAIRE = ("Conversation temporaire", "Temporary chat", "Chat temporaire")

AUTH_HOTES = ("login.microsoftonline.com", "login.live.com",
              "login.microsoft.com", "msauth", "adfs")

PRET, CONNEXION, AILLEURS = "pret", "connexion", "ailleurs"

PAS_S = 0.5
STABLE_S = 3.0             # texte inchangé ET console muette : c'est fini
DEPART_DELAI_S = 6.0       # le champ doit se vider ; au-delà c'est un refus
GENERATION_DELAI_S = 60.0  # ce qu'on laisse finir avant d'écrire
RETAPE_MAX = 1500          # au-delà, pas de frappe touche à touche

# Tout l'état utile de la page en UN aller-retour : nombre de réponses, texte
# et blocs de code de la dernière, et si la console écrit encore.
JS_LIRE = """
([reponses, arret]) => {
  let blocs = [], sel = "";
  for (const s of reponses) {
    const b = document.querySelectorAll(s);
    if (b.length) { blocs = b; sel = s; break; }
  }
  const dernier = blocs.length ? blocs[blocs.length - 1] : null;
  let codes = [];
  if (dernier) {
    let pres = dernier.querySelectorAll('pre');
    if (!pres.length) pres = dernier.querySelectorAll('code');
    codes = [...pres].map(p => {
      const c = p.tagName === 'PRE' ? p.querySelector('code') : null;
      return (c || p).innerText || "";
    });
  }
  let en_cours = false;
  for (const s of arret) {
    let n = null;
    try { n = document.querySelector(s); } catch (e) { continue; }
    if (n && n.getClientRects().length) { en_cours = true; break; }
  }
  return {n: blocs.length, sel: sel,
          texte: dernier ? (dernier.innerText || "") : "",
          codes: codes, en_cours: en_cours};
}
"""

JS_BOUTON_ENVOI = """
() => {
  const b = [...document.querySelectorAll('button')].filter(x => {
    const l = (x.getAttribute('aria-label') || x.title || '').toLowerCase();
    return l.includes('envoyer') || l.includes('send');
  });
  if (!b.length) return "absent";
  const actif = b.find(
    x => !(x.disabled || x.getAttribute('aria-disabled') === 'true'));
  return actif ? "actif" : "inactif";
}
"""

JS_CLIQUER_ENVOI = """
() => {
  const b = [...document.querySelectorAll('button')].filter(x => {
    const l = (x.getAttribute('aria-label') || x.title || '').toLowerCase();
    return (l.includes('envoyer') || l.includes('send'))
        && !(x.disabled || x.getAttribute('aria-disabled') === 'true');
  });
  if (!b.length) return false;
  b[0].click();
  return true;
}
"""

_SENTINELLE = object()


@dataclass
class Echange:
    """L'issue d'un aller-retour. `parti` dit si le message a quitté le champ :
    c'est ce qui sépare « à renvoyer tel quel » de « conversation perdue »."""
    ok: bool = False
    texte: str = ""
    codes: list = field(default_factory=list)
    motif: str = ""
    parti: bool = False
    duree_s: float = 0.0


class Console:
    """Un fil de travail qui possède Playwright, et une file pour lui parler."""

    def __init__(self, profil: Path, visible: bool = True,
                 accueil: str = ACCUEIL, canal: Optional[str] = "msedge"):
        self.profil = Path(profil)
        self.visible = visible
        self.accueil = accueil
        self.canal = canal
        self._travaux: "queue.Queue" = queue.Queue()
        self._fil: Optional[threading.Thread] = None
        self._prete = threading.Event()
        self._motif = ""
        self.page = None

    # ------------------------------------------------------------------
    def ouvrir(self, delai: float = 90.0) -> tuple[bool, str]:
        if self._fil is not None and self._fil.is_alive():
            return True, "déjà ouverte"
        self._prete.clear()
        self._motif = ""
        self._travaux = queue.Queue()
        self._fil = threading.Thread(target=self._boucle, daemon=True,
                                     name="console-copilot")
        self._fil.start()
        if not self._prete.wait(delai):
            return False, "Edge n'a pas répondu à temps"
        return (not self._motif), self._motif or "console ouverte"

    def _boucle(self) -> None:
        pw = navigateur = None
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            self.profil.mkdir(parents=True, exist_ok=True)
            options = dict(user_data_dir=str(self.profil),
                           headless=not self.visible,
                           args=["--disable-blink-features="
                                 "AutomationControlled"])
            if self.canal:
                options["channel"] = self.canal
            navigateur = pw.chromium.launch_persistent_context(**options)
            self.page = (navigateur.pages[0] if navigateur.pages
                         else navigateur.new_page())
            self.page.goto(self.accueil, wait_until="domcontentloaded",
                           timeout=60000)
        except ImportError:
            self._motif = ("playwright n'est pas installé "
                           "(pip install playwright)")
        except Exception as e:                                # noqa: BLE001
            self._motif = (f"Edge n'a pas pu s'ouvrir : {e}".splitlines()[0]
                           + " — le profil est peut-être déjà ouvert par une "
                             "autre fenêtre")
        if self._motif:
            for quoi in (navigateur, pw):
                _clore(quoi)
            self._prete.set()
            return
        self._prete.set()

        while True:
            travail, sortie = self._travaux.get()
            if travail is _SENTINELLE:
                break
            try:
                sortie.put((True, travail(self.page)))
            except Exception as e:                            # noqa: BLE001
                sortie.put((False, e))
        for quoi in (navigateur, pw):
            _clore(quoi)

    def sur(self, geste: Callable, delai: float = 30.0) -> Any:
        """Exécute `geste(page)` sur le fil de la console, délai borné."""
        if self._fil is None or not self._fil.is_alive():
            raise RuntimeError("la console n'est pas ouverte")
        sortie: "queue.Queue" = queue.Queue()
        self._travaux.put((geste, sortie))
        try:
            ok, valeur = sortie.get(timeout=delai)
        except queue.Empty:
            raise TimeoutError(f"la console n'a pas répondu en {delai:.0f} s")
        if not ok:
            raise valeur
        return valeur

    def fermer(self) -> None:
        if self._fil is None:
            return
        self._travaux.put((_SENTINELLE, None))
        self._fil.join(15)
        self._fil = None
        self.page = None

    @property
    def ouverte(self) -> bool:
        return self._fil is not None and self._fil.is_alive()

    # ------------------------------------------------------------------
    # Où en est la page
    # ------------------------------------------------------------------
    def etat(self) -> tuple[str, str]:
        """`(PRET | CONNEXION | AILLEURS, détail)`. Ne clique sur rien."""
        def geste(page):
            url = page.url or ""
            for sel in SAISIE:
                try:
                    if page.locator(sel).count():
                        return PRET, url
                except Exception:                             # noqa: BLE001
                    continue
            bas = url.lower()
            if any(h in bas for h in AUTH_HOTES) or any(
                    m in bas for m in ("login", "signin", "oauth")):
                return CONNEXION, url
            return AILLEURS, url
        try:
            return self.sur(geste, delai=20.0)
        except Exception as e:                                # noqa: BLE001
            return AILLEURS, f"la page ne répond pas : {e}"

    def attendre_pret(self, delai: float, coupe: threading.Event,
                      dire: Callable[[str], None] = lambda _m: None) -> bool:
        """Attend la zone de saisie — le temps que l'humain se connecte.

        La connexion M365 (mot de passe, double authentification) se fait À LA
        MAIN dans la fenêtre Edge : l'outil ne voit ni ne touche les
        identifiants. Le profil Edge retient ensuite la session.
        """
        fin = time.monotonic() + delai
        dit = ""
        while time.monotonic() < fin and not coupe.is_set():
            etat, detail = self.etat()
            if etat == PRET:
                return True
            message = ("connecte-toi à Microsoft 365 dans la fenêtre Edge "
                       "(mot de passe, double authentification)"
                       if etat == CONNEXION else
                       f"la console est sur {detail[:90]} — en attente de la "
                       "page de conversation")
            if message != dit:
                dit = message
                dire(message)
            coupe.wait(2.0)
        return False

    # ------------------------------------------------------------------
    # Les gestes
    # ------------------------------------------------------------------
    def conversation_temporaire(self, actif: bool = True) -> tuple[bool, str]:
        """Bascule « conversation temporaire ». Échoue BRUYAMMENT : croire une
        session éphémère alors qu'elle ne l'est pas est pire que le savoir."""
        def geste(page):
            for libelle in TEMPORAIRE:
                boutons = page.locator(f'[aria-label="{libelle}"]')
                if boutons.count() == 0:
                    continue
                el = boutons.first
                if _bascule(el) is actif:
                    return True, f"« {libelle} » déjà active"
                el.click()
                # Fluent applique l'état APRÈS son cycle de rendu.
                fin = time.time() + 3.0
                while time.time() < fin:
                    page.wait_for_timeout(150)
                    frais = page.locator(f'[aria-label="{libelle}"]')
                    if frais.count() and _bascule(frais.first) is actif:
                        return True, f"« {libelle} » activée"
                return False, f"« {libelle} » n'a pas changé d'état en 3 s"
            return False, ("aucun bouton de conversation temporaire trouvé "
                           f"sur {page.url}")
        try:
            return self.sur(geste)
        except Exception as e:                                # noqa: BLE001
            return False, f"conversation temporaire : {e}"

    def nouvelle_discussion(self) -> tuple[bool, str]:
        """Repart d'une conversation VIDE sans fermer le navigateur : on
        revient à l'accueil — l'adresse, elle, ne change pas de nom."""
        def geste(page):
            page.goto(self.accueil, wait_until="domcontentloaded",
                      timeout=60000)
            fin = time.time() + 30.0
            while time.time() < fin:
                try:
                    _saisie(page)
                    # Laisse l'application s'attacher à son champ : présent
                    # dans le DOM ne veut pas encore dire vivant.
                    page.wait_for_timeout(1200)
                    return True, "discussion neuve"
                except Exception:                             # noqa: BLE001
                    page.wait_for_timeout(250)
            return False, ("l'accueil s'est ouvert mais aucune zone de "
                           f"saisie n'est apparue en 30 s ({page.url})")
        try:
            return self.sur(geste, delai=120.0)
        except Exception as e:                                # noqa: BLE001
            return False, f"la discussion neuve a échoué : {e}"

    def lire(self) -> dict:
        return self.sur(lambda page: page.evaluate(
            JS_LIRE, [list(REPONSE), list(ARRET)]), delai=20.0)

    def interrompre(self) -> None:
        def geste(page):
            for sel in ARRET:
                try:
                    el = page.locator(sel).first
                    if el.count() and el.is_visible():
                        el.click(timeout=2000)
                        return
                except Exception:                             # noqa: BLE001
                    continue
        try:
            self.sur(geste, delai=5.0)
        except Exception:                                     # noqa: BLE001
            pass

    def envoyer(self, texte: str) -> tuple[bool, str]:
        """Écrit le message et l'envoie. Rend `(parti, motif)` — VÉRIFIÉ."""
        def geste(page):
            # Entrée ne soumet rien pendant une génération : on la laisse finir.
            fin = time.time() + GENERATION_DELAI_S
            while time.time() < fin:
                if not page.evaluate(JS_LIRE, [list(REPONSE),
                                               list(ARRET)])["en_cours"]:
                    break
                page.wait_for_timeout(200)

            def poser(frappe: Callable[[str], None]) -> tuple[bool, str]:
                champ = _saisie(page)
                champ.click()
                _vider(page, champ)
                frappe(texte)
                porte = _porte(page, texte)
                if not porte:
                    return False, ("la frappe n'a pas atterri dans la zone "
                                   "de saisie")
                _attendre_bouton(page)
                page.keyboard.press("Enter")
                if _parti(page):
                    return True, ""
                # Entrée n'a pas soumis : le bouton d'envoi, lui, ne dépend
                # pas du focus.
                try:
                    if page.evaluate(JS_CLIQUER_ENVOI) and _parti(page):
                        return True, ""
                except Exception:                             # noqa: BLE001
                    pass
                return False, ("le message est resté dans la zone de saisie "
                               f"({page.evaluate(JS_BOUTON_ENVOI)})")

            parti, motif = poser(page.keyboard.insert_text)
            if parti or len(texte) > RETAPE_MAX:
                return parti, motif
            logger.info("envoi rapide sans effet (%s) — frappe touche à "
                        "touche", motif)
            return poser(lambda t: _taper(page, t))
        try:
            return self.sur(geste, delai=GENERATION_DELAI_S + 120.0)
        except Exception as e:                                # noqa: BLE001
            return False, f"l'envoi a échoué : {e}"

    # ------------------------------------------------------------------
    # L'aller-retour complet
    # ------------------------------------------------------------------
    def echanger(self, texte: str, delai: float = 240.0,
                 coupe: Optional[threading.Event] = None) -> Echange:
        """Envoie `texte` et rend la réponse NEUVE, une fois finie d'écrire."""
        coupe = coupe or threading.Event()
        debut = time.monotonic()

        def fini(**kw) -> Echange:
            return Echange(duree_s=time.monotonic() - debut, **kw)

        try:
            avant = self._poser()
        except Exception as e:                                # noqa: BLE001
            return fini(motif=f"la console ne se lit plus : {e}")
        parti, motif = self.envoyer(texte)
        if not parti:
            return fini(motif=motif)

        fin = time.monotonic() + delai
        apparue = False
        dernier, depuis = None, time.monotonic()
        vu = avant
        while time.monotonic() < fin:
            if coupe.is_set():
                return fini(parti=True, motif="interrompu")
            try:
                vu = self.lire()
            except Exception as e:                            # noqa: BLE001
                return fini(parti=True, motif=f"la console a lâché : {e}")
            if not apparue:
                # Un bloc de PLUS, ou — si la page ne se compte pas — un
                # dernier bloc qui a CHANGÉ.
                apparue = (vu["n"] > avant["n"]
                           or bool(vu["texte"]) and vu["texte"] != avant["texte"])
                if not apparue:
                    time.sleep(PAS_S)
                    continue
                dernier, depuis = None, time.monotonic()
            if vu["texte"] != dernier or vu["en_cours"]:
                dernier, depuis = vu["texte"], time.monotonic()
            elif vu["texte"].strip() \
                    and time.monotonic() - depuis >= STABLE_S:
                return fini(ok=True, parti=True, texte=vu["texte"],
                            codes=list(vu["codes"]))
            time.sleep(PAS_S)

        if apparue and vu["texte"].strip():
            return fini(ok=True, parti=True, texte=vu["texte"],
                        codes=list(vu["codes"]),
                        motif=f"réponse encore en cours après {delai:.0f} s — "
                              "lue en l'état")
        etat, detail = self.etat()
        ou = ("la session Microsoft 365 a expiré (page de connexion)"
              if etat == CONNEXION else
              "quota Copilot atteint, ou conversation cassée"
              if etat == PRET else f"la console est sur {detail[:90]}")
        return fini(parti=True,
                    motif=f"aucune réponse en {delai:.0f} s — {ou}")

    def relire(self) -> Echange:
        """La dernière réponse, telle qu'elle est MAINTENANT (sans rien
        envoyer). Sert à rattraper une lecture faite trop tôt."""
        try:
            vu = self.lire()
        except Exception as e:                                # noqa: BLE001
            return Echange(motif=str(e))
        return Echange(ok=bool(vu["texte"].strip()), parti=True,
                       texte=vu["texte"], codes=list(vu["codes"]))

    def _poser(self) -> dict:
        """Laisse retomber ce qui s'écrit encore, et rend l'état de départ."""
        fin = time.monotonic() + GENERATION_DELAI_S
        vu = self.lire()
        while vu["en_cours"] and time.monotonic() < fin:
            time.sleep(PAS_S)
            vu = self.lire()
        return vu


# ----------------------------------------------------------------------
def _clore(quoi) -> None:
    if quoi is None:
        return
    try:
        (quoi.close if hasattr(quoi, "close") else quoi.stop)()
    except Exception:                                         # noqa: BLE001
        pass


def _bascule(el) -> Optional[bool]:
    for attr in ("aria-pressed", "aria-checked"):
        v = el.get_attribute(attr)
        if v is not None:
            return v.lower() == "true"
    return None


def _saisie(page):
    for sel in SAISIE:
        champ = page.locator(sel)
        if champ.count():
            return champ.last
    raise RuntimeError(f"aucune zone de saisie trouvée sur {page.url} — "
                       "connexion requise, ou sélecteurs à recalibrer")


def _vider(page, champ) -> None:
    """Par le clavier : un `fill("")` viderait le DOM sans que la page le sache."""
    try:
        champ.press("Control+a")
        page.keyboard.press("Delete")
    except Exception:                                         # noqa: BLE001
        pass


def _taper(page, texte: str) -> None:
    """La frappe touche à touche, ligne par ligne : tapé tel quel, un saut de
    ligne VAUT Entrée — le message partirait à sa première ligne."""
    for rang, ligne in enumerate(texte.split("\n")):
        if rang:
            page.keyboard.press("Shift+Enter")
        if ligne:
            page.keyboard.type(ligne)


def _norme(texte: str) -> str:
    return " ".join((texte or "").split())


def _porte(page, texte: str) -> bool:
    """Le texte est-il VRAIMENT dans le champ ? Seul un champ vide est un
    échec certain : un éditeur qui décore ce qu'il reçoit a le bénéfice du
    doute, et c'est le départ qui tranchera."""
    try:
        return bool(_norme(_saisie(page).inner_text()))
    except Exception:                                         # noqa: BLE001
        return True


def _attendre_bouton(page, delai: float = 5.0) -> None:
    """Le texte étant posé, laisse au bouton d'envoi le temps de s'activer.
    Un indice, jamais un verdict."""
    fin = time.time() + delai
    while time.time() < fin:
        try:
            if page.evaluate(JS_BOUTON_ENVOI) == "actif":
                return
        except Exception:                                     # noqa: BLE001
            return
        page.wait_for_timeout(50)


def _parti(page) -> bool:
    """La zone de saisie s'est-elle vidée ? C'est la preuve d'envoi."""
    fin = time.time() + DEPART_DELAI_S
    while time.time() < fin:
        try:
            if not _norme(_saisie(page).inner_text()):
                return True
        except Exception:                                     # noqa: BLE001
            pass
        page.wait_for_timeout(150)
    return False


__all__ = ["Console", "Echange", "ACCUEIL", "SAISIE", "REPONSE", "ARRET",
           "TEMPORAIRE", "PRET", "CONNEXION", "AILLEURS"]
