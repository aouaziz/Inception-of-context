"""Business logic for the notes app."""

import asyncio
import hashlib


def _slugify(title: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in title.lower()).strip("-")


class NotesService:
    """All note operations go through this class."""

    def __init__(self, storage):
        self.storage = storage
        self.cache = {}

    def add_note(self, title, body):
        key = _slugify(title)
        note = {"title": title, "body": body}
        self.storage.write(key, note)
        self.cache[key] = note
        return key

    def remove_note(self, title):
        key = _slugify(title)
        self.storage.delete(key)
        self.cache.pop(key, None)

    def list_notes(self):
        notes = self.storage.read_all()
        for note in sorted(notes, key=lambda n: n["title"]):
            print(f"[{note['title']}] {note['body']}")
        return notes

    def search(self, term):
        term = term.lower()
        return [n for n in self.storage.read_all() if term in n["title"].lower() or term in n["body"].lower()]

    async def export_async(self, fmt="plain"):
        """Simulate an async export of all notes."""
        await asyncio.sleep(0)
        notes = self.storage.read_all()
        if fmt == "plain":
            return "\n".join(f"{n['title']}: {n['body']}" for n in notes)
        return notes


def digest_note(note):
    """Small helper showing a nested function."""

    def render(prefix):
        return f"{prefix}{note['title']}"

    payload = render("# ")
    return hashlib.sha256(payload.encode()).hexdigest()
