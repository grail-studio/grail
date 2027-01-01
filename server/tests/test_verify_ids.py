import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

from downloader import verify


class PreviewMatch(unittest.TestCase):
    def test_the_same_clip_lines_up_another_does_not(self):
        rnd = random.Random(7)
        song = [rnd.getrandbits(32) for _ in range(1500)]
        clip = [v ^ (1 << rnd.randrange(32)) if rnd.random() < 0.3 else v for v in song[600:840]]  # a bit noisy
        other = [rnd.getrandbits(32) for _ in range(240)]
        self.assertGreater(verify.similarity(clip, song), verify.SAME)
        self.assertLess(verify.similarity(other, song), verify.DIFFERENT)


class FreshIds(unittest.TestCase):
    def test_a_deleted_newest_id_is_never_given_again(self):
        import beets_library as bl
        db = Path(tempfile.mkdtemp()) / "lib.db"
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, path BLOB, title TEXT)")
        c.execute("CREATE TABLE item_attributes (id INTEGER PRIMARY KEY, entity_id INTEGER, key TEXT, value TEXT)")
        c.executemany("INSERT INTO items (path, title) VALUES (?, ?)", [(b"a", "A"), (b"b", "B")])
        c.commit()
        bl.note_ids(db)                                   # 2 is the highest
        c.execute("DELETE FROM items WHERE id = 2")
        c.execute("INSERT INTO items (path, title) VALUES (?, 'C')", (b"c",))
        new = c.execute("SELECT id FROM items WHERE title = 'C'").fetchone()[0]
        c.execute("INSERT INTO item_attributes (entity_id, key, value) VALUES (?, 'x', 'y')", (new,))
        c.commit()
        self.assertEqual(new, 2)                          # what SQLite does
        self.assertEqual(bl.fresh_ids([new], db), {2: 3})
        self.assertEqual(c.execute("SELECT id FROM items WHERE title = 'C'").fetchone()[0], 3)
        self.assertEqual(c.execute("SELECT entity_id FROM item_attributes").fetchone()[0], 3)
        self.assertEqual(bl.fresh_ids([4], db), {})       # a new id stays


if __name__ == "__main__":
    unittest.main()
