"""Every text the apps and the server show has its translation (see i18n.py)."""

import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import i18n  # noqa: E402
import i18n_keys  # noqa: E402


class Translations(unittest.TestCase):
    def test_every_language_has_every_text(self):
        used = i18n_keys.used()
        for lang in i18n.codes():
            if lang == i18n.DEFAULT:
                continue
            missing = sorted(k for k in used if k not in i18n.catalog(lang))
            self.assertEqual(missing, [], f"{lang}.json lacks these (python i18n_keys.py {lang})")

    def test_placeholders_match(self):
        for lang in i18n.codes():
            for key, value in i18n.catalog(lang).items():
                want = set(re.findall(r"\{\d+\}", key))
                for v in (value.values() if isinstance(value, dict) else [value]):
                    self.assertEqual(set(re.findall(r"\{\d+\}", v)), want, f"{lang}: {key!r} -> {v!r}")

    def test_files_parse(self):
        for name in os.listdir(i18n.DIR):
            with open(os.path.join(i18n.DIR, name), encoding="utf-8") as f:
                json.load(f)

    def test_forms_follow_the_number(self):
        self.assertEqual(i18n.translate("{0} tracks", 1, lang="uk"), "1 трек")
        self.assertEqual(i18n.translate("{0} tracks", 3, lang="uk"), "3 треки")
        self.assertEqual(i18n.translate("{0} tracks", 12, lang="uk"), "12 треків")
        self.assertEqual(i18n.translate("{0} tracks", 1, lang="en"), "1 track")
        self.assertEqual(i18n.translate("{0} tracks", 2, lang="en"), "2 tracks")

    def test_language_picked(self):
        self.assertEqual(i18n.pick("uk-UA,uk;q=0.9"), "uk")
        self.assertEqual(i18n.pick("de-DE,de"), "en")
        self.assertEqual(i18n.pick("de", chosen="uk"), "uk")

    def test_texts_made_elsewhere(self):
        self.assertEqual(i18n.tr_any("Because you listen to Low", lang="uk"), "Бо ви слухаєте Low")
        self.assertEqual(i18n.tr_any("Some track title", lang="uk"), "Some track title")


if __name__ == "__main__":
    unittest.main()
