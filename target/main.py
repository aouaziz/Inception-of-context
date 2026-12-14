"""Entry point for the notes demo app."""

import sys

from notes.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

