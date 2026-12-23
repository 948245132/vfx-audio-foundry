"""Allow running via `python -m audio_foundry`."""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
