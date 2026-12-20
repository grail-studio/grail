import unittest
from unittest import mock

import updates


class NewerTest(unittest.TestCase):
    def test_release_numbers(self):
        self.assertTrue(updates.newer("v0.1.3", "v0.1.2"))
        self.assertTrue(updates.newer("v0.2.0", "v0.1.9"))
        self.assertTrue(updates.newer("v1.0.0", "0.9.9"))
        self.assertFalse(updates.newer("v0.1.2", "v0.1.2"))
        self.assertFalse(updates.newer("v0.1.2", "v0.1.10"))

    def test_no_release_number(self):
        self.assertIsNone(updates.newer("v0.1.3", "dev"))
        self.assertIsNone(updates.newer("v0.1.3", "main-abc123"))
        self.assertIsNone(updates.newer("", "v0.1.2"))


class StatusTest(unittest.TestCase):
    def _status(self, version, latest, waiting=None, url="http://updater:8080", token="k"):
        rel = {"version": latest, "url": "u", "notes": "", "published": ""}
        with mock.patch.object(updates, "VERSION", version), \
             mock.patch.object(updates, "UPDATER_URL", url), \
             mock.patch.object(updates, "UPDATER_TOKEN", token), \
             mock.patch.object(updates, "latest_release", return_value=rel), \
             mock.patch.object(updates, "image_waiting", return_value=waiting), \
             mock.patch.object(updates.settings, "get_bool", return_value=False):
            return updates.status()

    def test_new_release(self):
        s = self._status("v0.1.2", "v0.1.3")
        self.assertTrue(s["available"])
        self.assertTrue(s["can_update"])

    def test_up_to_date(self):
        self.assertFalse(self._status("v0.1.3", "v0.1.3", waiting=True)["available"])

    def test_main_build_goes_by_the_image(self):
        self.assertTrue(self._status("main-abc", "v0.1.3", waiting=True)["available"])
        self.assertFalse(self._status("main-abc", "v0.1.3", waiting=False)["available"])

    def test_no_updater(self):
        s = self._status("v0.1.2", "v0.1.3", url="", token="")
        self.assertTrue(s["available"])
        self.assertFalse(s["can_update"])
        self.assertIn("docker compose pull", s["manual"])

    def test_image_from_before_versions(self):
        s = self._status("unknown", "v0.1.3", url="", token="")
        self.assertTrue(s["available"])
        self.assertIn("docker compose pull", s["manual"])

    def test_source_build_updates_from_git(self):
        s = self._status("dev", "v0.1.3")
        self.assertFalse(s["can_update"])
        self.assertIn("git pull", s["manual"])


if __name__ == "__main__":
    unittest.main()
