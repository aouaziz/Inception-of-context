"""Tests for NotesService."""

import unittest

from notes.service import NotesService, _slugify
from notes.storage import JsonStorage


class InMemoryStorage:
    def __init__(self):
        self.data = {}

    def read_all(self):
        return list(self.data.values())

    def read(self, key):
        return self.data.get(key)

    def write(self, key, note):
        self.data[key] = note

    def delete(self, key):
        self.data.pop(key, None)


class TestNotesService(unittest.TestCase):
    def setUp(self):
        self.service = NotesService(InMemoryStorage())

    def test_add_and_list(self):
        self.service.add_note("Hello", "world")
        notes = self.service.list_notes()
        self.assertEqual(len(notes), 1)

    def test_remove(self):
        self.service.add_note("Hello", "world")
        self.service.remove_note("Hello")
        self.assertEqual(self.service.list_notes(), [])

    def test_search(self):
        self.service.add_note("Greeting", "hello there")
        self.service.add_note("Other", "nothing")
        self.assertEqual(len(self.service.search("hello")), 1)

    def test_slugify(self):
        self.assertEqual(_slugify("Hello World!"), "hello-world")


if __name__ == "__main__":
    unittest.main()
