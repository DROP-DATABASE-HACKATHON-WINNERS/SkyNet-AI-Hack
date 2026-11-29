"""Public accessibility-contract fixture; NEVER used by the full-program gate.

Only the fixture's own UI event handlers write media properties, just as a player
does. The browser driver exercises buttons/sliders and observes currentTime only.
"""

import atexit
import json
import socket
import threading
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

with socket.socket() as _reservation:
    _reservation.bind(("127.0.0.1", 0))
    _port = _reservation.getsockname()[1]
ORIGIN = f"http://127.0.0.1:{_port}"
FINDING = {
    "id": "fixture-finding",
    "text": "Fixture finding with citations",
    "recommendation": "Fixture recommendation",
    "segmentIds": ["timed", "untimed"],
}
SEGMENTS = [
    {"id": "timed", "speaker": "operator", "text": "Timed evidence", "startMs": 100},
    {
        "id": "untimed",
        "speaker": "unknown",
        "text": "Unknown evidence",
        "startMs": None,
    },
]

HTML = """<!doctype html><meta charset="utf-8"><title>D13 test fixture only</title>
<style>
body {font:16px sans-serif; max-width:900px; margin:20px}
[hidden] {display:none!important} input[type=range] {width:320px}
[role=dialog] {position:fixed;inset:5%;background:white;border:2px solid black;padding:20px;z-index:5}
.evidence-focused {background:#fff3b0;outline:2px solid #b07800}
</style>
<div hidden>
 <button>Добавить запись</button><button>Чат по звонку</button>
 <div role="dialog"><label>ID оператора · необязательно<input></label><label>Имя оператора<input></label><button>Сохранить и открыть запись</button></div>
 <details><summary>Fixture operator</summary><a href="/calls/fixture-call">Fixture recording</a></details>
 <ul><li><p>Fixture finding with citations</p><button>Изменить рекомендацию</button><button>Снять</button></li></ul>
</div>
<div role="status">Добавить запись Сохранить и открыть запись Чат по звонку Fixture operator Снять</div>
<button id="add">Добавить запись</button>
<div id="upload" role="dialog" aria-label="Добавить запись" hidden>
 <label>ID оператора · необязательно<input id="operator-id"></label>
 <label>Имя оператора (до 120 символов)<input id="operator-name"></label>
 <input id="file" type="file" accept="audio/mpeg">
 <button id="submit" disabled>Сохранить и открыть запись</button>
</div>
<button id="by-operator">По операторам</button>
<div id="folders" hidden><details id="folder"><summary>Fixture operator <span>1 запись</span></summary><div id="links"></div></details></div>
<button id="chat-open">Чат по звонку</button>
<div id="chat" role="dialog" aria-label="Чат по звонку · серверная история" hidden>
 <button id="chat-close">Закрыть чат</button><div id="history"></div>
 <label>Сообщение<input id="message"></label><button id="send">Отправить в рабочее пространство</button>
</div>
<audio id="audio" src="__SOURCE__" preload="auto"></audio>
<button id="play">Воспроизвести</button>
<input id="seek" type="range" min="0" max="100" step="any" value="0" aria-label="Позиция воспроизведения" disabled>
<p>Fixture finding with citations</p>
<label>Обновлённая рекомендация оператору<input></label><button id="outside-save">Сохранить</button>
<section role="region" aria-label="Исходные реплики"><ol>
 <li id="timed"><span>Timed evidence</span><button id="cited-seek">К фрагменту</button></li>
 <li id="unknown"><span>Unknown evidence</span></li>
</ol></section>
<ul><li id="finding"><p>Fixture finding with citations</p>
 <button id="basis">Показать основания (2)</button>
 <button id="accept">Принять</button><button id="edit">Изменить рекомендацию</button><button id="reject">Снять</button>
 <div id="editor" hidden><label>Обновлённая рекомендация оператору<input id="replacement"></label><button id="save">Сохранить рекомендацию на сервере</button></div>
</li></ul>
<script>
const el = id => document.getElementById(id);
const audio = el('audio'), slider = el('seek');
window.fixture = {submits:0, wrongSave:0, selections:0};
el('add').onclick = () => { el('upload').hidden = false; };
el('file').onchange = () => {
 window.fixture.selections++;
 setTimeout(() => { el('submit').disabled = false; }, 250);
};
el('submit').onclick = async () => {
 window.fixture.submits++;
 const body = await el('file').files[0].arrayBuffer();
 const reply = await fetch('/api/calls', {method:'POST', body, headers:{
 'Content-Type':'audio/mpeg', 'X-Operator-Id':el('operator-id').value,
 'X-Operator-Name':encodeURIComponent(el('operator-name').value)}});
 if (reply.ok) {
  const record = await reply.json();
  window.location.assign('/calls/' + record.id);
 }
};
el('by-operator').onclick = () => { el('folders').hidden = false; };
el('folder').ontoggle = () => {
 if (el('folder').open) setTimeout(() => {
  el('links').innerHTML = '<a href="/calls/fixture-call">Fixture recording</a>';
 }, 200);
};
const renderHistory = state => {
 el('history').replaceChildren();
 for (const message of state.messages) {
  const p = document.createElement('p'); p.textContent = message.text; el('history').append(p);
 }
};
el('chat-open').onclick = async () => {
 el('chat').hidden = false;
 renderHistory(await (await fetch('/api/calls/fixture-call/workspace')).json());
};
el('chat-close').onclick = () => { el('chat').hidden = true; };
el('send').onclick = async () => {
 const reply = await fetch('/api/calls/fixture-call/workspace/chat', {
 method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text:el('message').value})});
 renderHistory(await reply.json()); el('message').value = '';
};
audio.onloadedmetadata = () => { slider.disabled = false; };
if (audio.readyState >= 1) slider.disabled = false;
audio.ontimeupdate = () => { slider.value = audio.currentTime / audio.duration * 100; };
audio.onpause = () => { el('play').textContent = 'Воспроизвести'; };
audio.onplay = () => { el('play').textContent = 'Пауза'; };
el('play').onclick = () => audio.paused ? audio.play() : audio.pause();
slider.oninput = () => { audio.currentTime = Number(slider.value) / 100 * audio.duration; };
el('basis').onclick = () => {
 for (const row of document.querySelectorAll('.evidence-focused')) row.classList.remove('evidence-focused');
 el('timed').classList.add('evidence-focused');
 el('unknown').classList.add('evidence-focused');
};
el('cited-seek').onclick = () => { __CITED_SEEK__ };
__UNKNOWN_BUTTON__
el('outside-save').onclick = () => { window.fixture.wrongSave++; };
el('edit').onclick = () => { el('editor').hidden = false; };
const decide = async (decision, text = null) => {
 await fetch('/api/calls/fixture-call/workspace/decision', {method:'POST',
 headers:{'Content-Type':'application/json'}, body:JSON.stringify({findingId:'fixture-finding', decision, text})});
};
el('accept').onclick = () => decide('accept');
el('reject').onclick = () => decide('reject');
el('save').onclick = () => decide('edit', el('replacement').value);
</script>"""


class AccessibilityFixture:
    def __init__(self, context, source):
        self.source = source
        self.state = {
            "revision": 0,
            "actions": [],
            "messages": [],
            "decisions": [],
            "result": {
                "version": 1,
                "segments": deepcopy(SEGMENTS),
                "findings": [deepcopy(FINDING)],
            },
        }
        self.posts = 0

        # APIRequestContext is intentionally not intercepted by browser routes.
        # Serve its descriptor GET over owned loopback HTTP, not a request double.
        class Descriptor(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/api/calls/fixture-call":
                    self.send_error(404)
                    return
                body = json.dumps(
                    {"id": "fixture-call", "title": "Fixture recording"}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", _port), Descriptor)
        self.closed = False
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True
        )
        self.thread.start()
        context.on("close", lambda _: self.close())
        atexit.register(self.close)
        context.route(ORIGIN + "/**", self.handle)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            raise AssertionError("Fixture HTTP server did not stop")

    def handle(self, route):
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.path == "/api/calls" and request.method == "POST":
            self.posts += 1
            route.fulfill(
                status=201, json={"id": "fixture-call", "title": "Fixture recording"}
            )
        elif parsed.path == "/api/calls/fixture-call" and request.method == "GET":
            route.fulfill(json={"id": "fixture-call", "title": "Fixture recording"})
        elif parsed.path.endswith("/workspace/chat"):
            self.state["revision"] += 1
            self.state["messages"] += [
                {"role": "user", "text": request.post_data_json["text"]},
                {"role": "assistant", "text": "Какой этап повторить?"},
            ]
            route.fulfill(json=self.state)
        elif parsed.path.endswith("/workspace/decision"):
            self.state["revision"] += 1
            self.state["decisions"] = [{**request.post_data_json, "resultVersion": 1}]
            route.fulfill(json=self.state)
        elif parsed.path.endswith("/workspace"):
            route.fulfill(json=self.state)
        else:
            html = HTML.replace("__SOURCE__", self.source)
            html = html.replace(
                "__CITED_SEEK__",
                "" if parsed.query == "broken-seek" else "audio.currentTime = 0.1;",
            )
            html = html.replace(
                "__UNKNOWN_BUTTON__",
                "el('unknown').append(document.createElement('button'));"
                if parsed.query == "unknown-seek"
                else "",
            )
            route.fulfill(content_type="text/html", body=html)
