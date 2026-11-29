"""Rendered UI only: accessible names, visible text and native media elements.

No React internals, source inspection, localStorage writes or API-backed clicks.
Missing/ambiguous controls fail rather than replacing a user action with HTTP.
"""

import re
import time
from urllib.parse import urlsplit

from tests.e2e import diagnostics
from tests.e2e.runtime import require


def pattern(value):
    return re.compile(value, re.IGNORECASE)


class UI:
    def __init__(self, page, base):
        self.page, self.base = page, base
        page.set_default_timeout(15_000)
        page.set_default_navigation_timeout(30_000)
        self.assets = set()
        page.on("response", self.asset)

    def asset(self, response):
        path = urlsplit(response.url).path
        if (
            path.startswith("/assets/")
            and path.endswith(".js")
            and response.status == 200
        ):
            self.assets.add(path)

    def one(self, candidates, description, *, timeout=15):
        deadline = time.monotonic() + timeout
        while True:
            for candidate in candidates:
                visible = candidate.filter(visible=True)
                if visible.count() == 1:
                    return visible
            require(
                time.monotonic() < deadline,
                "UI missing or ambiguous accessible control",
            )
            self.page.wait_for_timeout(50)

    @diagnostics.traced(action="locate", expected_role="button-or-link")
    def button(self, names, *, scope=None):
        scope = self.page if scope is None else scope
        return self.one(
            [
                scope.get_by_role("button", name=pattern(names)),
                scope.get_by_role("link", name=pattern(names)),
            ],
            names,
        )

    @diagnostics.traced(action="locate", expected_role="textbox")
    def field(self, names, *, scope=None, password=False):
        scope = self.page if scope is None else scope
        candidates = [
            scope.get_by_role("textbox", name=pattern(names)),
            scope.get_by_label(pattern(names)),
            scope.get_by_placeholder(pattern(names)),
        ]
        if password:
            candidates += [scope.locator('input[type="password"]')]
        return self.one(candidates, names)

    def perform(self, action, role, function, *args, **kwargs):
        with diagnostics.operation(action=action, expected_role=role):
            return function(*args, **kwargs)

    def click(self, locator):
        return self.perform("click", "button-or-link", locator.click)

    def fill(self, locator, text):
        return self.perform("fill", "textbox", locator.fill, text)

    def enabled(self, locator, role):
        from playwright.sync_api import expect

        self.perform(
            "wait-enabled", role, expect(locator).to_be_enabled, timeout=30_000
        )
        return locator

    def control(self, role, name, *, scope=None):
        scope = self.page if scope is None else scope
        with diagnostics.operation(action="locate", expected_role=role):
            return self.one([scope.get_by_role(role, name=name, exact=True)], role)

    @diagnostics.traced(action="assert-visible", expected_role="text-or-textarea")
    def visible_text(self, text, *, scope=None):
        scope = self.page if scope is None else scope
        locator = scope.get_by_text(text, exact=True)
        deadline = time.monotonic() + 15
        while not any(locator.nth(i).is_visible() for i in range(locator.count())):
            editors = scope.locator("textarea")
            if any(
                editors.nth(i).is_visible() and editors.nth(i).input_value() == text
                for i in range(editors.count())
            ):
                return
            require(
                time.monotonic() < deadline,
                "Persisted server text is not visible in the UI",
            )
            self.page.wait_for_timeout(75)

    @diagnostics.traced(
        phase="journal", step="open", action="navigate", expected_role="document"
    )
    def open(self):
        self.page.goto(self.base + "/calls", wait_until="networkidle")
        require(
            bool(self.assets),
            "Real frontend/dist JS must load through the production server",
        )

    @diagnostics.traced(
        phase="session", step="auto-bootstrap", action="navigate", expected_role="document"
    )
    def open_workspace(self):
        # Observe the UI's own bootstrap from before navigation. Never POST on
        # its behalf or seed a cookie/storage state to bypass the login step.
        with (
            diagnostics.operation(action="wait-response", expected_role="none"),
            self.page.expect_response(
                lambda r: (
                    r.url == self.base + "/api/calls/workspace"
                    and r.request.method == "POST"
                )
            ) as response,
        ):
            self.open()
        require(
            response.value.status == 200,
            "UI must automatically bootstrap a local private session",
        )
        require(
            response.value.json().get("unlocked") is True,
            "Automatic workspace bootstrap must return unlocked access",
        )

    @diagnostics.traced(
        phase="upload",
        step="assign-and-upload",
        action="upload",
        expected_role="file-input",
    )
    def upload(self, path, operator_id, operator_name):
        self.click(self.control("button", "Добавить запись"))
        modal = self.perform(
            "locate",
            "dialog",
            self.one,
            [self.page.get_by_role("dialog")],
            "upload dialog",
        )
        self.fill(
            self.control("textbox", "ID оператора · необязательно", scope=modal),
            operator_id,
        )
        self.fill(
            self.control("textbox", pattern(r"^Имя оператора(?: \(|$)"), scope=modal),
            operator_name,
        )
        inputs = modal.locator('input[type="file"]')
        require(
            inputs.count() == 1,
            "UI must expose one unambiguous native audio file input",
        )
        requests = []

        def observe(request):
            if urlsplit(request.url).path == "/api/calls" and request.method == "POST":
                requests.append(request)

        self.page.on("request", observe)
        try:
            self.perform("select-file", "file-input", inputs.set_input_files, str(path))
            submit = self.enabled(
                self.control("button", "Сохранить и открыть запись", scope=modal),
                "button",
            )
            require(not requests, "Selecting a file must not submit the upload")
            with (
                diagnostics.operation(action="wait-response", expected_role="none"),
                self.page.expect_response(
                    lambda r: (
                        urlsplit(r.url).path == "/api/calls"
                        and r.request.method == "POST"
                    ),
                    timeout=30_000,
                ) as response,
            ):
                self.click(submit)
        finally:
            self.page.remove_listener("request", observe)
        reply = response.value
        require(
            len(requests) == 1, "Explicit upload submission must issue exactly one POST"
        )
        require(reply.status == 201, "UI raw upload must return 201")
        require(
            reply.request.headers.get("x-operator-id") == operator_id,
            "UI must send stable operator ID on the actual raw upload",
        )
        require(
            reply.request.post_data_buffer == path.read_bytes(),
            "UI upload must preserve MP3 bytes",
        )
        # The UI consumes the POST body; Chromium may evict it from its inspector
        # cache. Observe actual navigation and GET the descriptor, never re-upload.
        self.perform(
            "wait-navigation",
            "document",
            self.page.wait_for_url,
            re.compile(r"^" + re.escape(self.base) + r"/calls/[A-Za-z0-9-]+$"),
        )
        recording_id = urlsplit(self.page.url).path.rsplit("/", 1)[-1]
        descriptor = self.perform(
            "http-get",
            "none",
            self.page.context.request.get,
            self.base + f"/api/calls/{recording_id}",
            timeout=10_000,
            max_redirects=0,
        )
        require(descriptor.status == 200, "UI-created recording must be readable")
        record = descriptor.json()
        require(record["id"] == recording_id, "Descriptor must match UI navigation")
        return record

    @diagnostics.traced(
        phase="folders",
        step="visit-recording",
        action="navigate",
        expected_role="button-or-link",
    )
    def visit_by_folder(self, name, title, recording_id):
        self.page.goto(self.base + "/calls", wait_until="networkidle")
        self.click(self.control("button", "По операторам"))
        with diagnostics.operation(action="locate", expected_role="summary"):
            summary = self.one(
                [self.page.locator("summary").filter(has_text=name)], "owner folder"
            )
        folder = summary.locator("xpath=ancestor::details[1]")
        require(folder.count() == 1, "Folder summary must control its own details")
        if folder.get_attribute("open") is None:
            self.click(summary)
        link = self.control("link", pattern(re.escape(title)), scope=folder)
        self.click(link)
        self.perform(
            "wait-navigation",
            "document",
            self.page.wait_for_url,
            re.compile(r"/calls/" + re.escape(recording_id) + r"(?:[?#].*)?$"),
        )

    def drawer_candidates(self):
        return [
            self.page.get_by_role(
                role,
                name=pattern(r"^Чат по звонку(?: · серверная история)?$"),
            )
            for role in ("dialog", "complementary")
        ]

    @diagnostics.traced(
        phase="chat", step="open-drawer", action="click", expected_role="button"
    )
    def open_chat(self):
        candidates = self.drawer_candidates()
        if not any(candidate.filter(visible=True).count() for candidate in candidates):
            self.click(self.control("button", "Чат по звонку"))
        return self.one(candidates, "call chat drawer")

    @diagnostics.traced(
        phase="chat", step="close-drawer", action="click", expected_role="button"
    )
    def close_chat(self):
        from playwright.sync_api import expect

        candidates = self.drawer_candidates()
        if not any(candidate.filter(visible=True).count() for candidate in candidates):
            return
        drawer = self.one(candidates, "call chat drawer")
        self.click(
            self.control(
                "button",
                pattern(r"^закрыть(?: чат| окно| диалог)?$|^свернуть чат$"),
                scope=drawer,
            )
        )
        self.perform("wait-hidden", "dialog", expect(drawer).not_to_be_visible)

    def chat_history(self, state):
        drawer = self.open_chat()
        for message in state["messages"]:
            self.visible_text(message["text"], scope=drawer)

    @diagnostics.traced(
        phase="chat", step="persist-message", action="submit", expected_role="textbox"
    )
    def chat(self, recording_id, text):
        drawer = self.open_chat()
        field = self.field(r"сообщение|спрос|запрос|напишите|чат", scope=drawer)
        self.fill(field, text)
        with (
            diagnostics.operation(action="wait-response", expected_role="none"),
            self.page.expect_response(
                lambda r: (
                    urlsplit(r.url).path == f"/api/calls/{recording_id}/workspace/chat"
                    and r.request.method == "POST"
                )
            ) as response,
        ):
            self.click(
                self.control(
                    "button",
                    pattern(
                        r"^отправить(?: в рабочее пространство)?$|^send$|^задать вопрос$"
                    ),
                    scope=drawer,
                )
            )
        require(
            response.value.status == 200, "UI chat must persist through workspace HTTP"
        )
        state = response.value.json()
        require(
            any(m["role"] == "user" and m["text"] == text for m in state["messages"]),
            "Chat request was not persisted",
        )
        return state

    @diagnostics.traced(
        phase="review",
        step="save-decision",
        action="click",
        expected_role="button-or-link",
    )
    def review(self, recording_id, finding, decision, replacement=None):
        diagnostics.mark(
            step={
                "accept": "accept-finding",
                "edit": "edit-finding",
                "reject": "reject-finding",
            }[decision]
        )
        self.close_chat()
        card = self.finding_card(finding)
        names = {
            "accept": r"^(принять|подтвердить)$",
            "edit": r"^(изменить|редактировать|исправить)(?: рекомендацию)?$",
            "reject": r"^снять$",
        }
        with (
            diagnostics.operation(action="wait-response", expected_role="none"),
            self.page.expect_response(
                lambda r: (
                    urlsplit(r.url).path
                    == f"/api/calls/{recording_id}/workspace/decision"
                    and r.request.method == "POST"
                )
            ) as response,
        ):
            self.click(self.control("button", pattern(names[decision]), scope=card))
            if decision == "edit":
                self.fill(
                    self.field(r"рекомендац", scope=card),
                    replacement,
                )
                self.click(
                    self.control(
                        "button",
                        pattern(
                            r"^(сохранить(?: рекомендацию(?: на сервере)?)?|применить(?: изменения)?|подтвердить изменения)$"
                        ),
                        scope=card,
                    )
                )
        require(
            response.value.status == 200,
            "UI review decision must be saved by the server",
        )
        state = response.value.json()
        require(
            any(
                d["findingId"] == finding["id"]
                and d["decision"] == decision
                and d["resultVersion"] == state["result"]["version"]
                for d in state["decisions"]
            ),
            "UI decision did not persist against current immutable result version",
        )
        if decision == "edit":
            require(
                any(
                    d["findingId"] == finding["id"] and d["text"] == replacement
                    for d in state["decisions"]
                ),
                "Edited recommendation must persist exactly",
            )
        return state

    @diagnostics.traced(
        phase="review",
        step="find-cited-finding",
        action="locate",
        expected_role="listitem",
    )
    def finding_card(self, finding):
        text = self.page.get_by_text(finding["text"], exact=True).filter(visible=True)
        controls = self.page.get_by_role(
            "button",
            name=pattern(
                r"^(принять|подтвердить|снять|изменить(?: рекомендацию)?|редактировать(?: рекомендацию)?)$"
            ),
        )
        return self.one(
            [self.page.get_by_role("listitem").filter(has=text).filter(has=controls)],
            "finding listitem",
        )

    def audio(self):
        audio = self.page.locator("audio")
        require(audio.count() == 1, "Call screen must contain a real HTML audio player")
        return audio

    @diagnostics.traced(action="locate", expected_role="slider")
    def seek_slider(self):
        return self.one(
            [
                self.page.get_by_role(
                    "slider",
                    name=pattern(r"перемот|позиц|время|прогресс|playback|seek"),
                ),
                self.page.get_by_role("slider"),
            ],
            "playback slider",
        )

    def pause_player(self):
        if not self.audio().evaluate("a => a.paused"):
            self.click(
                self.control(
                    "button",
                    pattern(r"^(пауза|приостановить(?: воспроизведение)?|pause)$"),
                )
            )
        self.perform(
            "wait-paused",
            "audio",
            self.page.wait_for_function,
            "() => document.querySelector('audio').paused",
            timeout=10_000,
        )

    @diagnostics.traced(
        phase="review",
        step="show-citation-evidence",
        action="click",
        expected_role="button",
    )
    def show_evidence(self, finding, segments):
        from playwright.sync_api import expect

        self.close_chat()
        card = self.finding_card(finding)
        self.click(
            self.control("button", pattern(r"^Показать основания \(\d+\)$"), scope=card)
        )
        transcript = self.control("region", "Исходные реплики")
        highlighted = transcript.locator(".evidence-focused").filter(visible=True)
        self.perform(
            "assert-highlighted",
            "text-or-textarea",
            expect(highlighted).to_have_count,
            len(finding["segmentIds"]),
        )
        for segment_id in finding["segmentIds"]:
            segment = next(s for s in segments if s["id"] == segment_id)
            self.visible_text(segment["text"], scope=transcript)
            text = self.page.get_by_text(segment["text"], exact=True).filter(
                visible=True
            )
            row = self.one([highlighted.filter(has=text)], "highlighted citation row")
            buttons = row.get_by_role("button").filter(visible=True)
            if segment["startMs"] is None:
                require(
                    buttons.count() == 0,
                    "Unknown-time citation must have no seek button",
                )
                continue
            seek = self.one([buttons], "timed citation seek button")
            self.pause_player()
            duration = self.audio().evaluate("a => a.duration")
            target = segment["startMs"] / 1000
            require(
                0 <= target < duration,
                "Cited seek must be inside actual audio duration",
            )
            tolerance = min(0.5, max(0.015, duration * 0.03))
            observed = {"target": target, "tolerance": tolerance}
            slider = self.enabled(self.seek_slider(), "slider")
            self.perform(
                "seek-away",
                "slider",
                slider.press,
                "End" if target < duration / 2 else "Home",
            )
            self.perform(
                "wait-away",
                "audio",
                self.page.wait_for_function,
                "p => Math.abs(document.querySelector('audio').currentTime - p.target) > p.tolerance * 2",
                arg=observed,
                timeout=10_000,
            )
            self.click(seek)
            self.perform(
                "wait-cited-seek",
                "audio",
                self.page.wait_for_function,
                "p => Math.abs(document.querySelector('audio').currentTime - p.target) < p.tolerance",
                arg=observed,
                timeout=10_000,
            )
            self.pause_player()

    @diagnostics.traced(
        phase="playback", step="decode-play-seek", action="media", expected_role="audio"
    )
    def playable(self):
        self.close_chat()
        audio = self.audio()
        self.pause_player()
        self.click(
            self.control(
                "button",
                pattern(
                    r"^(воспроизвести(?: запись| аудио| звонок)?|слушать(?: запись)?|продолжить воспроизведение|play)$"
                ),
            )
        )
        self.perform(
            "wait-playing",
            "audio",
            self.page.wait_for_function,
            "() => { const a = document.querySelector('audio'); return !a.paused && a.currentTime > 0 && Number.isFinite(a.duration) && a.duration > 0; }",
            timeout=10_000,
        )
        self.pause_player()
        duration = audio.evaluate("a => a.duration")
        slider = self.enabled(self.seek_slider(), "slider")
        self.perform("seek-start", "slider", slider.press, "Home")
        self.perform(
            "wait-start",
            "audio",
            self.page.wait_for_function,
            "() => document.querySelector('audio').currentTime < 0.05",
            timeout=10_000,
        )
        box = slider.bounding_box()
        if box is None:
            raise AssertionError("Seek slider must have a visible hit target")
        require(
            box["width"] > 0 and box["height"] > 0,
            "Seek slider must have a visible hit target",
        )
        self.perform(
            "seek-midpoint",
            "slider",
            slider.click,
            position={"x": box["width"] / 2, "y": box["height"] / 2},
        )
        self.perform(
            "wait-seeked",
            "audio",
            self.page.wait_for_function,
            "d => { const a = document.querySelector('audio'); return !a.seeking && a.currentTime > 0 && a.currentTime < a.duration && Math.abs(a.currentTime - d / 2) < Math.max(d * 0.15, Math.min(0.25, d * 0.4)); }",
            arg=duration,
            timeout=10_000,
        )

    @diagnostics.traced(
        phase="media", step="decode-fixture", action="wait-ready", expected_role="audio"
    )
    def decode_fixture(self, source):
        # Prerequisite only, not a substitute for the production player controls.
        self.page.set_content('<audio preload="auto" src="' + source + '"></audio>')
        self.perform(
            "wait-ready",
            "audio",
            self.page.wait_for_function,
            "() => { const a = document.querySelector('audio'); return a && a.readyState >= 2 && Number.isFinite(a.duration) && a.duration > 0; }",
            timeout=20_000,
        )
