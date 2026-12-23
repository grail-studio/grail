"""One heavy audio job at a time.

Each new track is decoded twice: once for the quality check right after
the download, once to hear its mood. Each job takes 100-300 MB for a
moment. Several downloads finishing together used to run them side by
side and took the Pi out of memory. Holding this lock makes them take
turns. They are short, so nobody waits long.
"""
import threading

HEAVY = threading.Lock()
