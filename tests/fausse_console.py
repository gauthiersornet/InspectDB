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
"""Une FAUSSE console Copilot, servie en local, pour exercer `console.py`
dans un vrai Edge sans compte Microsoft 365.

La page imite ce que `console.py` regarde de la vraie — et rien d'autre :

  • la zone de saisie : un SPAN contenteditable `#m365-chat-editor-target-element`,
    qui part sur Entrée et se vide ;
  • le bouton d'envoi (`aria-label="Envoyer"`), inactif tant que le champ est vide ;
  • le bouton d'arrêt (`.fai-SendButton__stopBackground`) tant que ça écrit ;
  • les réponses : des blocs `[data-testid="markdown-reply"]`, écrits PEU À PEU,
    avec leurs blocs de code en `<pre><code>` ;
  • la bascule « Conversation temporaire », qui change d'état avec un temps de
    retard, comme Fluent.

Ce que la fausse console répond se décide côté Python (`repondre`), ce qui
permet d'y brancher le scénario de `inspectdb.simulation`.

Ce banc prouve la MÉCANIQUE (fil Playwright, envoi vérifié, attente de la
réponse neuve, lecture des blocs de code). Il ne prouve pas que les sélecteurs
sont encore ceux de la vraie page.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

PAGE = r"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><title>Fausse console</title>
<style>
 body { font-family: sans-serif; max-width: 60em; margin: 1em auto; }
 #m365-chat-editor-target-element { display: block; min-height: 2.5em;
   border: 1px solid #888; padding: .4em; white-space: pre-wrap; }
 [data-testid="markdown-reply"] { background: #eef; margin: .5em 0; padding: .4em; }
 [data-testid="chat-message-user"] { background: #efe; margin: .5em 0;
   padding: .4em; white-space: pre-wrap; max-height: 6em; overflow: auto; }
 pre { background: #222; color: #ddd; padding: .4em; white-space: pre-wrap; }
</style></head>
<body>
<button id="temp" aria-label="Conversation temporaire" aria-pressed="false">Temporaire</button>
<div id="fil"></div>
<span id="m365-chat-editor-target-element" role="textbox" contenteditable="true"></span>
<span id="boutons"><button id="envoi" aria-label="Envoyer" disabled>Envoyer</button></span>
<script>
const champ = document.getElementById('m365-chat-editor-target-element');
const fil = document.getElementById('fil');
const envoi = document.getElementById('envoi');
const boutons = document.getElementById('boutons');
const temp = document.getElementById('temp');
// ?sourd : Entrée ne soumet rien, seul le bouton d'envoi marche.
const sourd = new URLSearchParams(location.search).has('sourd');
let occupe = false;
const pause = ms => new Promise(r => setTimeout(r, ms));
function maj() { envoi.disabled = occupe || !champ.innerText.trim(); }
champ.addEventListener('input', maj);
champ.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    if (!sourd) partir();
  }
});
envoi.addEventListener('click', partir);
temp.addEventListener('click', () => setTimeout(() => temp.setAttribute(
  'aria-pressed', temp.getAttribute('aria-pressed') === 'true' ? 'false' : 'true'), 300));

async function partir() {
  const texte = champ.innerText;
  if (!texte.trim() || occupe) return;
  champ.innerHTML = '';
  occupe = true; maj();
  const moi = document.createElement('div');
  moi.dataset.testid = 'chat-message-user';
  moi.textContent = texte;
  fil.append(moi);
  const arret = document.createElement('button');
  arret.setAttribute('aria-label', 'Arrêter la génération');
  arret.innerHTML = '<span class="fai-SendButton__stopBackground">■</span>';
  boutons.append(arret);
  const fin = () => { arret.remove(); occupe = false; maj(); };
  let r;
  try {
    r = await (await fetch('/dire', {method: 'POST',
      body: JSON.stringify({texte, temporaire: temp.getAttribute('aria-pressed')})})).json();
  } catch (e) { fin(); return; }
  if (r.silence) { await pause(300); fin(); return; }   // le quota : rien ne vient
  await pause(r.latence || 0);
  const bloc = document.createElement('div');
  bloc.dataset.testid = 'markdown-reply';
  fil.append(bloc);
  const p = document.createElement('p');
  bloc.append(p);
  for (const mot of r.phrase.split(' ')) {
    p.textContent += (p.textContent ? ' ' : '') + mot;
    await pause(15);
  }
  for (const c of r.codes) {
    await pause(200);
    const pre = document.createElement('pre');
    const code = document.createElement('code');
    pre.append(code); bloc.append(pre);
    for (let i = 0; i < c.length; i += 60) {
      code.textContent = c.slice(0, i + 60);
      await pause(10);
    }
  }
  await pause(150);
  fin();
}
</script></body></html>
"""


class FausseConsole:
    """Le serveur. `repondre(texte)` rend `(phrase, [codes])`, ou `None` pour
    se taire (un quota, vu de la page)."""

    def __init__(self, repondre: Optional[Callable] = None, latence_ms: int = 0):
        self.repondre = repondre or (lambda texte: ("reçu", []))
        self.latence_ms = latence_ms
        self.recus: list[str] = []
        self.temporaire: list[str] = []
        self.pages = 0
        moi = self

        class Guichet(BaseHTTPRequestHandler):
            def log_message(self, *_a):                       # silence
                pass

            def _rendre(self, corps: bytes, genre: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", genre + "; charset=utf-8")
                self.send_header("Content-Length", str(len(corps)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(corps)

            def do_GET(self):                                 # noqa: N802
                if self.path.startswith("/chat"):
                    moi.pages += 1
                    self._rendre(PAGE.encode("utf-8"), "text/html")
                else:
                    self.send_error(404)

            def do_POST(self):                                # noqa: N802
                brut = self.rfile.read(int(self.headers.get(
                    "Content-Length") or 0))
                recu = json.loads(brut.decode("utf-8"))
                moi.recus.append(recu["texte"])
                moi.temporaire.append(recu.get("temporaire"))
                rendu = moi.repondre(recu["texte"])
                if rendu is None:
                    charge = {"silence": True}
                else:
                    charge = {"phrase": rendu[0], "codes": list(rendu[1]),
                              "latence": moi.latence_ms}
                self._rendre(json.dumps(charge).encode("utf-8"),
                             "application/json")

        self._serveur = ThreadingHTTPServer(("127.0.0.1", 0), Guichet)
        self._fil = threading.Thread(target=self._serveur.serve_forever,
                                     daemon=True, name="fausse-console")
        self._fil.start()

    @property
    def adresse(self) -> str:
        return f"http://127.0.0.1:{self._serveur.server_address[1]}/chat/"

    def fermer(self) -> None:
        self._serveur.shutdown()
        self._serveur.server_close()
