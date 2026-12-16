"""NDI output: settings validation, the URL the helper is allowed to load,
and that switching it on without the NDI runtime starts nothing."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from relay import ndi  # noqa: E402


class NdiTests(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(ndi.clean({}), ndi.DEFAULTS)
        self.assertEqual(ndi.clean({"fps": 60, "junk": 1})["fps"], "60")
        for bad in ({"key": "blue"}, {"fps": "24"}, {"width": 8}, {"height": 1080.5},
                    {"width": True}, {"enabled": "yes"}, {"url": "x" * 2001}):
            with self.assertRaises(ValueError, msg=bad):
                ndi.clean(bad)

    def test_wall_url_keeps_only_the_look(self):
        url = ndi.wall_url(8123, "https://evil.example/wall?size=7&key=theirs&relay=x&debug=1&bar=%23112233", "mine")
        self.assertEqual(url, "http://127.0.0.1:8123/wall?size=7&bar=%23112233&key=mine")
        self.assertEqual(ndi.wall_url(8000, "", "k"), "http://127.0.0.1:8000/wall?key=k")
        self.assertEqual(ndi.wall_url(8000, "size=9", "k"), "http://127.0.0.1:8000/wall?size=9&key=k")

    def test_no_runtime_starts_nothing(self):
        out = ndi.NdiOutput({"enabled": True, "width": "broken"}, 8000)
        self.assertFalse(out.settings["enabled"])      # bad file -> defaults
        with mock.patch.object(ndi, "find_library", return_value=None), \
                mock.patch("asyncio.create_subprocess_exec") as spawn:
            asyncio.run(out.apply(ndi.clean({"enabled": True})))
        spawn.assert_not_called()
        self.assertFalse(out.running)
        self.assertFalse(out.settings["enabled"])
        self.assertEqual(out.error, ndi.NOT_INSTALLED)


if __name__ == "__main__":
    unittest.main()
