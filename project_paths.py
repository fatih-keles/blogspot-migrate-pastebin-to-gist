"""Private project data, independent of the caller's working directory."""

from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
OAUTH = DATA_DIR / "oauth"
BACKUPS = DATA_DIR / "blogger_backups"
