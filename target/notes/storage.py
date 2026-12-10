"""JSON file storage backend."""

import json
import os


class JsonStorage:
    """Reads and writes notes as a single JSON file."""

    def __init__(self, path):
        self.path = path

    def _load(self):
        if not os.path.exists(self.path):
            return {}
        with open(self.path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def _save(self, data):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)

    def read_all(self):
        return list(self._load().values())

    def read(self, key):
        return self._load().get(key)

    def write(self, key, note):
        data = self._load()
        data[key] = note
        self._save(data)

    def delete(self, key):
        data = self._load()
        data.pop(key, None)
        self._save(data)
