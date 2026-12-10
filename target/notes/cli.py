"""Command line interface for the notes app."""

from notes.service import NotesService
from notes.storage import JsonStorage


def build_service(storage_path: str = "notes.json") -> NotesService:
    return NotesService(JsonStorage(storage_path))


def run(backend):
    service = build_service(backend)

    def handle(args):
        if not args:
            service.list_notes()
            return
        command, *rest = args
        if command == "add":
            service.add_note(rest[0], " ".join(rest[1:]))
        elif command == "remove":
            service.remove_note(rest[0])

    return handle


def main(argv):
    backend = "notes.json"
    if "--backend" in argv:
        index = argv.index("--backend")
        backend = argv[index + 1]
        argv = argv[:index] + argv[index + 2:]
    run(backend)(argv)
    return 0
