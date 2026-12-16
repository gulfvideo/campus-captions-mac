"""The settings surfaces: one place per setting, one way to save, and nothing
lost when they were reorganized.

Read the way a reviewer would - the markup and the page script, no browser -
plus a round trip through the relay for the two choices that used to be
forgotten at every restart.
"""

from __future__ import annotations

import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from relay import config as config_module  # noqa: E402
from relay import server  # noqa: E402

try:  # TestClient needs httpx, which the app itself does not
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover
    TestClient = None

VIEWER = Path(__file__).resolve().parents[1] / "viewer"
SETTINGS = (VIEWER / "settings.html").read_text(encoding="utf-8")
STATUS = (VIEWER / "status.html").read_text(encoding="utf-8")
TUNE = (VIEWER / "tune.html").read_text(encoding="utf-8")

TABS = ["captions", "audience", "outputs", "system"]

# Every control an operator could change on the Settings page before it was
# reorganized, by the tab it now lives under. A setting that goes missing
# from here was dropped, not moved.
SETTINGS_BY_TAB = {
    "captions": ["keyterms-new", "keyterms-cat", "blocklist-new", "blocklist-cat",
                 "blocklist-reveal", "profanity-on", "btn-keyterms", "engine-select",
                 "btn-whisper-download", "wh-compute", "wh-interim", "wh-silence",
                 "apple-locale"],
    "audience": ["event-disclaimer", "event-logo-alt", "event-image", "event-logo",
                 "lang-grid", "slides-enabled", "slides-where", "slides-host",
                 "slides-port", "slides-screen"],
    "outputs": ["ndi-enabled", "ndi-key", "ndi-fps",
                "ndi-size", "ndi-width", "ndi-height", "btn-ndi-update",
                "youtube-enabled", "youtube-url"],
    "system": ["window-app", "window-browser", "relay-port", "tunnel-enabled",
               "tunnel-hostname", "tunnel-token", "btn-update-check"],
}
SWITCHES = ["profanity-on", "slides-enabled", "ndi-enabled",
            "youtube-enabled", "tunnel-enabled"]


def ids(html: str) -> list[str]:
    return re.findall(r'\bid="([A-Za-z0-9_-]+)"', html)


def script_of(html: str) -> str:
    return "\n".join(re.findall(r"<script>(.*?)</script>", html, re.DOTALL))


def markup_of(html: str) -> str:
    return re.sub(r"<(script|style)>.*?</\1>", "", html, flags=re.DOTALL)


def tabpanel(name: str) -> str:
    start = SETTINGS.index(f'id="tabpanel-{name}"')
    later = [SETTINGS.find(f'id="tabpanel-{t}"', start + 1) for t in TABS]
    later = [i for i in later if i > start]
    return SETTINGS[start:min(later) if later else SETTINGS.index("</fieldset>")]


def unlabelled(html: str) -> list[str]:
    """Form controls with no accessible name: no <label for>, no aria-label,
    no aria-labelledby, and not wrapped in a <label>."""
    body = markup_of(html)
    labelled = set(re.findall(r'<label[^>]*\bfor="([^"]+)"', body))
    wrapped = set()
    for block in re.findall(r"<label\b[^>]*>(.*?)</label>", body, re.DOTALL):
        wrapped.update(re.findall(r'\bid="([^"]+)"', block))
    out = []
    for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", body):
        ident = re.search(r'\bid="([^"]+)"', tag)
        if "aria-label" in tag or 'type="hidden"' in tag:
            continue
        if ident and (ident.group(1) in labelled or ident.group(1) in wrapped):
            continue
        out.append(tag[:70])
    return out


class StructureTests(unittest.TestCase):
    def test_every_dollar_lookup_resolves(self):
        present = set(ids(SETTINGS))
        asked = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", script_of(SETTINGS)))
        self.assertEqual(sorted(asked - present), [])

    def test_no_id_is_used_twice(self):
        seen = ids(SETTINGS)
        self.assertEqual(sorted({i for i in seen if seen.count(i) > 1}), [])

    def test_the_tabs_and_their_panels_line_up(self):
        self.assertEqual(re.findall(r'data-tab="([a-z]+)"', SETTINGS), TABS)
        for name in TABS:
            self.assertIn(f'id="tabpanel-{name}"', SETTINGS)
            self.assertIn(f'aria-controls="tabpanel-{name}"', SETTINGS)

    def test_every_setting_is_still_there_under_its_tab(self):
        for tab, wanted in SETTINGS_BY_TAB.items():
            have = set(ids(tabpanel(tab)))
            self.assertEqual(sorted(set(wanted) - have), [], tab)

    def test_a_setting_has_one_writer(self):
        # One function per endpoint that saves fields, so a setting cannot be
        # written from two panels that then disagree about it.
        js = script_of(SETTINGS)
        for path in ("/api/relay", "/api/translation", "/api/backend-options",
                     "/api/event"):
            self.assertEqual(js.count("postJSON('" + path + "'"), 1, path)

    def test_old_links_still_land_somewhere(self):
        # #event was the Branding tab; it is part of Audience now.
        self.assertIn("event: 'audience'", script_of(SETTINGS))
        for page in (STATUS, TUNE, SETTINGS):
            for tab in re.findall(r'href="(?:/settings)?#([a-z]+)"', markup_of(page)):
                self.assertIn(tab, TABS)


class DesignSystemTests(unittest.TestCase):
    """One way to save, said the same way everywhere."""

    def drafts(self) -> dict[str, str]:
        js = script_of(SETTINGS)
        return {name: body for name, body in
                re.findall(r"draft\('([a-z]+)', \{(.*?)\n    \}\);", js, re.DOTALL)}

    def test_every_panel_with_fields_has_the_same_action_row(self):
        drafts = self.drafts()
        self.assertEqual(sorted(drafts), ["event", "ndi", "port", "slides",
                                          "translation", "tuning", "tunnel", "youtube"])
        present = set(ids(SETTINGS))
        for name, body in drafts.items():
            button = re.search(r"button: '([a-z-]+)'", body)
            save = button.group(1) if button else f"btn-{name}-save"
            for wanted in (save, f"btn-{name}-discard", f"{name}-effect"):
                self.assertIn(wanted, present, name)
            # The line beside Save says when the change takes effect.
            self.assertRegex(body, r"effect: '[A-Z]", name)

    def test_a_switch_is_never_also_a_draft_field(self):
        # A switch acts at once; a field waits for Save. One control cannot
        # be both, or nobody can tell whether flipping it did anything.
        for name, body in self.drafts().items():
            for switch in SWITCHES:
                self.assertNotIn("'" + switch + "'", body, name)
        js = script_of(SETTINGS)
        for switch in SWITCHES:
            self.assertIn("wireSwitch('" + switch + "'", js)
            self.assertIn("showSwitch('" + switch + "'", js)

    def test_no_enable_disable_button_pairs_are_left(self):
        for gone in ("btn-youtube-enable", "btn-tunnel-enable",
                     "btn-profanity-enable", "btn-ndi-toggle"):
            self.assertNotIn(gone, SETTINGS)

    def test_offline_disables_everything_at_once(self):
        js = script_of(SETTINGS)
        self.assertIn("$('all-settings').disabled = true", js)
        self.assertIn("$('all-settings').disabled = false", js)
        inside = SETTINGS[SETTINGS.index('id="all-settings"'):SETTINGS.index("</fieldset>")]
        for name in TABS:
            self.assertIn(f'id="tabpanel-{name}"', inside)

    def test_ndi_fields_stay_a_draft_and_the_attribution_stays_visible(self):
        js = script_of(SETTINGS)
        update = js[js.index("function updateNdi"):js.index("  function render(s) {")]
        self.assertNotIn("enabled", update)          # Update output never switches it
        self.assertIn('id="btn-ndi-update" type="button">Update output<', SETTINGS)
        legal = re.search(r'<div class="([^"]*)" id="ndi-legal">(.*?)</div>', SETTINGS, re.DOTALL)
        self.assertNotIn("help", legal.group(1))     # not behind the "?" toggle
        self.assertIn('href="https://ndi.video"', legal.group(2))
        self.assertIn("NDI&reg; is a registered trademark of Vizrt NDI AB", legal.group(2))


class AccessibilityTests(unittest.TestCase):
    def test_every_control_has_a_real_label(self):
        for name, page in (("settings", SETTINGS), ("status", STATUS), ("tune", TUNE)):
            self.assertEqual(unlabelled(page), [], name)

    def test_built_controls_are_labelled_too(self):
        self.assertIn("slider.setAttribute('aria-label', s.label)", TUNE)
        self.assertIn("label.appendChild(box)", script_of(SETTINGS))   # language ticks

    def test_panels_have_real_headings(self):
        panels = re.findall(r'<section class="panel" id="([a-z-]+)">(.*?)</section>',
                            SETTINGS, re.DOTALL)
        self.assertGreaterEqual(len(panels), 14)
        for name, body in panels:
            self.assertEqual(len(re.findall(r"<h2\b", body)), 1, name)
        self.assertEqual(SETTINGS.count("<h1"), 1)
        for tag in re.findall(r'<(\w+) class="subhead"', SETTINGS):
            self.assertEqual(tag, "h3")

    def test_toasts_are_announced(self):
        for name, page in (("settings", SETTINGS), ("status", STATUS), ("tune", TUNE)):
            self.assertRegex(page, r'<div id="toast" role="status"', name)

    def test_the_window_choice_is_a_named_radio_group(self):
        self.assertIn('role="radiogroup" aria-labelledby="window-head"', SETTINGS)


class StatusPageTests(unittest.TestCase):
    def test_microphone_and_engine_are_reachable_while_live(self):
        # One checklist, moved between the two console screens - never two
        # copies of the microphone picker to disagree.
        self.assertEqual(STATUS.count('id="audio-device"'), 1)
        self.assertEqual(STATUS.count('id="backend-select"'), 1)
        live = STATUS[STATUS.index('id="view-live"'):STATUS.index('id="pane-event"')]
        self.assertIn('id="checklist-live"', live)
        js = script_of(STATUS)
        self.assertIn("placeChecklist(open);", js)
        self.assertIn("placeChecklist(false);", js)

    def test_both_pages_call_the_engine_the_same_thing(self):
        # "Caption engine" on the console, in Settings and in the wizard.
        for name in ("status.html", "settings.html", "setup.html"):
            page = (VIEWER / name).read_text(encoding="utf-8")
            self.assertNotRegex(page, r"(?i)transcription backend", name)


@unittest.skipIf(TestClient is None, "httpx not installed")
class RememberedTests(unittest.TestCase):
    """The profanity switch and the engine choice used to change the running
    capture client only, and came back as the file had them at next launch."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(config_module, "save_env_var", lambda k, v: None)
        patch.start()
        self.addCleanup(patch.stop)
        self.path = Path(tmp.name) / "event.toml"
        # An older file: nothing in it the new page had to migrate.
        self.path.write_text('[relay]\nport = 8000\n\n[capture]\nbackend = "auto"\n'
                             'device = "Desk feed"   # the board send\n\n'
                             '[keywords]\nprofanity_filter = true\n', encoding="utf-8")
        cfg = config_module.RelayConfig(source_token="s", operator_token="op", remote_token="rk")
        cfg.config_path = self.path
        self.client = TestClient(server.create_app(cfg), base_url="http://127.0.0.1:8000",
                                 headers={"Authorization": "Bearer op"})

    def saved(self) -> dict:
        return tomllib.loads(self.path.read_text(encoding="utf-8"))

    def control(self, **body):
        r = self.client.post("/api/control", json=body)
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_profanity_switch_survives_a_restart(self):
        self.control(action="set_profanity_filter", enabled=False)
        self.assertIs(self.saved()["keywords"]["profanity_filter"], False)
        self.control(action="set_profanity_filter", enabled=True)
        self.assertIs(self.saved()["keywords"]["profanity_filter"], True)

    def test_a_real_engine_is_remembered_and_practice_mode_is_not(self):
        self.control(action="select_backend", backend="whisper")
        self.assertEqual(self.saved()["capture"]["backend"], "whisper")
        self.control(action="select_backend", backend="mock")
        self.assertEqual(self.saved()["capture"]["backend"], "whisper")

    def test_the_capture_client_starts_with_what_was_saved(self):
        # The read side: what the next launch's capture client loads.
        from capture import config as capture_config
        self.control(action="select_backend", backend="whisper")
        self.control(action="set_profanity_filter", enabled=False)
        with mock.patch.dict("os.environ"), \
                mock.patch.object(capture_config, "load_env_file", lambda: None), \
                mock.patch.object(capture_config, "setup_logging", lambda name: None):
            import os
            os.environ.pop("CAPTIONS_BACKEND", None)
            loaded = capture_config.load(self.path)
        self.assertEqual(loaded.backend, "whisper")
        self.assertIs(loaded.backend_config["mask_profanity"], False)

    def test_the_phone_remote_cannot_change_what_is_remembered(self):
        for body in ({"action": "select_backend", "backend": "whisper"},
                     {"action": "set_profanity_filter", "enabled": False}):
            r = self.client.post("/api/control", json=body,
                                 headers={"Authorization": "Bearer rk"})
            self.assertIn(r.status_code, (401, 403), r.text)
        self.assertEqual(self.saved()["capture"]["backend"], "auto")
        self.assertIs(self.saved()["keywords"]["profanity_filter"], True)

    def test_the_wall_look_is_saved_pushed_and_handed_to_a_new_wall(self):
        app = self.client.app
        with self.client.websocket_connect("/ws/viewer?role=wall") as wall:
            self.assertEqual(wall.receive_json()["look"], "")
            # A whole old address works; only its look survives.
            r = self.client.post("/api/wall-look", json={
                "look": "http://x/wall?size=9&key=k&relay=evil&text=hi&color=ffd700"})
            self.assertEqual(r.json()["look"], "size=9&color=ffd700")
            pushed = wall.receive_json()
            self.assertEqual((pushed["type"], pushed["look"]), ("look", "size=9&color=ffd700"))
        self.assertEqual(self.saved()["wall"]["look"], "size=9&color=ffd700")
        with self.client.websocket_connect("/ws/viewer?role=wall") as wall:
            self.assertEqual(wall.receive_json()["look"], "size=9&color=ffd700")
        # An address from when walls had output keys still connects.
        with self.client.websocket_connect("/ws/viewer?role=wall&key=old") as wall:
            self.assertEqual(wall.receive_json()["type"], "hello")
        self.assertEqual(config_module.load(self.path).wall_look, "size=9&color=ffd700")
        self.assertEqual(self.client.post("/api/wall-look", json={"look": 5}).status_code, 400)
        for mangled in ("http://[x/wall?size=7", "size=\ud800"):
            self.assertEqual(config_module.clean_wall_look(mangled), "", mangled)
        self.assertEqual(app.state.hub.wall_look, "size=9&color=ffd700")

    def test_removed_sections_in_an_old_file_are_ignored_not_an_error(self):
        self.path.write_text(self.path.read_text(encoding="utf-8")
                             + '\n[propresenter]\nhost = "10.0.0.5"\nstart_enabled = true\n'
                             + '\n[overlay]\nkeys = ["obs:abc123"]\n', encoding="utf-8")
        config_module.load(self.path)
        with self.client.websocket_connect("/ws/viewer?role=wall") as wall:
            self.assertEqual(wall.receive_json()["type"], "hello")

    def test_saving_one_thing_leaves_the_rest_of_the_file_alone(self):
        self.control(action="select_backend", backend="apple_speech")
        saved = self.saved()
        self.assertEqual(saved["capture"]["device"], "Desk feed")
        self.assertEqual(saved["relay"]["port"], 8000)
        self.assertIn("# the board send", self.path.read_text(encoding="utf-8"))

    def test_a_switch_can_be_flipped_without_resending_the_fields(self):
        # The page's on/off switches post {"enabled": ...} alone.
        r = self.client.post("/api/slide-settings", json={"enabled": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIs(self.saved()["slides"]["enabled"], True)
        self.assertEqual(r.json()["host"], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
