"""Copy an extracted Pastebin backup to secret GitHub Gists and save Blogger embeds."""

import argparse
import csv
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from project_paths import DATA_DIR

EXPORT_NAME = re.compile(r"(?:(.+) - )?([A-Za-z0-9]{8})\.txt")
GIST_URL = re.compile(r"https://gist\.github\.com/(?:[\w.-]+/)?[a-fA-F0-9]+")
COLUMNS = [
    "pastebin_url", "gist_url", "blogger_embed_tag", "status", "visibility",
    "paste_id", "filename",
]


class MigrationError(Exception):
    """A safe-to-display error without credentials or response bodies."""


def github_token():
    token = os.getenv("GITHUB_TOKEN")
    path = DATA_DIR / ".env"
    if not token and path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and key.strip() == "GITHUB_TOKEN":
                token = value.partition(" #")[0].strip().strip("\"'")
    if not token or any(char.isspace() for char in token):
        raise MigrationError("Set GITHUB_TOKEN in the environment or data/.env.")
    return token


@dataclass(frozen=True)
class Paste:
    key: str
    filename: str
    content: str

    @property
    def url(self):
        return f"https://pastebin.com/{self.key}"


def default_backup():
    folders = [p for p in DATA_DIR.glob("pastebin_backup_*") if p.is_dir()]
    if len(folders) != 1:
        raise MigrationError("Specify the extracted Pastebin folder with --backup-dir PATH.")
    return folders[0]


def read_backup(folder):
    """Validate the complete export before making the first GitHub request."""
    if not folder.is_dir() or folder.is_symlink():
        raise MigrationError(f"Expected an extracted backup directory at {folder}.")
    overrides = DATA_DIR / ".gist-overrides"
    if overrides.is_symlink() or (overrides.exists() and not overrides.is_dir()):
        raise MigrationError("Expected a local data/.gist-overrides directory.")
    paths = sorted(folder.glob("*.txt"))
    if overrides.exists():
        names = {path.name for path in paths}
        for replacement in overrides.iterdir():
            if replacement.name not in names or replacement.is_symlink() or not replacement.is_file():
                raise MigrationError("Check unmatched or invalid files in data/.gist-overrides/.")
    pastes = {}
    for index, path in enumerate(paths, 1):
        match = EXPORT_NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            raise MigrationError(f"Unexpected backup entry #{index}.")
        title, key = match.groups()
        if key in pastes:
            raise MigrationError(f"Duplicate Pastebin ID at backup entry #{index}.")
        filename = title or "snippet.txt"
        if key in filename or filename in (".", "..") or re.fullmatch(r"gistfile\d+(?:\..*)?", filename, re.I):
            filename = "snippet.txt"
        if re.search(r"[\\\x00-\x1f]", filename):
            raise MigrationError(f"Invalid filename at backup entry #{index}.")
        # A reviewed copy can omit credentials without changing the original export.
        source = overrides / path.name
        if source.exists():
            print(f"Using reviewed copy for entry #{index} from data/.gist-overrides/")
        else:
            source = path
        # read_text() would translate CRLF to LF.
        try:
            content = source.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MigrationError(f"Backup entry #{index} is not valid UTF-8.") from exc
        if not content.strip() or "\x00" in content:
            raise MigrationError(f"Backup entry #{index} is empty or contains binary data.")
        pastes[key] = Paste(key, filename, content)
    if not pastes:
        raise MigrationError(f"No exported .txt pastes in {folder}. Extract the ZIP first.")
    return list(pastes.values())


def create_gist(token, paste):
    payload = {
        "description": paste.filename,
        "public": False,
        "files": {paste.filename: {"content": paste.content}},
    }
    request = Request(
        "https://api.github.com/gists",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "Pastebin-to-Gist-Migrator/3",
        },
    )
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=30) as response:
        gist = json.load(response)
        if response.status != 201 or not isinstance(gist, dict):
            raise MigrationError("Unexpected GitHub response. Check the pending Gist.")
    url = gist.get("html_url")
    if not isinstance(url, str) or not GIST_URL.fullmatch(url) or gist.get("public") is not False:
        raise MigrationError("Could not confirm the secret Gist URL. Check the pending Gist.")
    files = gist.get("files")
    if not isinstance(files, dict) or set(files) != {paste.filename}:
        raise MigrationError("GitHub did not return the expected filename. Check the pending Gist.")
    uploaded = files[paste.filename]
    if not isinstance(uploaded, dict) or uploaded.get("content") != paste.content:
        raise MigrationError("GitHub did not return the expected content. Check the pending Gist.")
    return url


def read_mapping(path):
    rows = {}
    if not path.exists():
        return rows
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        # Retain mappings made by the old Pastebin API importer.
        if reader.fieldnames not in (COLUMNS, COLUMNS[:5], COLUMNS[:4]):
            raise MigrationError(f"Unexpected header in {path.name}. Check the mapping.")
        for row in reader:
            url = row["pastebin_url"]
            if not url or url in rows or None in row or None in row.values():
                raise MigrationError(f"Invalid or duplicate row in {path.name}.")
            key = url.rsplit("/", 1)[-1]
            if row.get("paste_id", key) != key or url != f"https://pastebin.com/{key}":
                raise MigrationError(f"Conflicting Pastebin ID in {path.name}.")
            if row["status"] == "OK" and not GIST_URL.fullmatch(row["gist_url"]):
                raise MigrationError(f"Invalid Gist URL in {path.name}.")
            row["paste_id"] = key
            rows[url] = row
    return rows


def save_mapping(path, rows):
    # NamedTemporaryFile is owner-only. Replace atomically to protect secret links
    # and preserve the last good checkpoint if interrupted mid-write.
    tmp = tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, encoding="utf-8", newline="", delete=False,
        prefix=".migration-",
    )
    try:
        with tmp:
            writer = csv.DictWriter(tmp, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows.values())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def copy_paste(paste, token, rows, path):
    # A timeout can occur after GitHub accepts a POST. Do not blindly retry it.
    row = rows[paste.url] = {
        "pastebin_url": paste.url, "paste_id": paste.key, "filename": paste.filename,
        "visibility": "secret", "status": "PENDING",
    }
    save_mapping(path, rows)
    try:
        url = create_gist(token, paste)
    except HTTPError as exc:
        if not 400 <= exc.code < 500 or exc.code == 408:
            raise
        row["status"] = f"FAILED: GitHub HTTP {exc.code}"
        save_mapping(path, rows)
        if exc.code != 422 or (exc.headers and exc.headers.get("Retry-After")):
            raise
        print(row["status"], file=sys.stderr)
        return False
    row.update(status="OK", gist_url=url, blogger_embed_tag=f'<script src="{url}.js"></script>')
    save_mapping(path, rows)
    return True


def migrate(pastes, apply, excluded):
    path = DATA_DIR / "pastebin_to_gist.csv"
    rows = read_mapping(path)
    unknown = excluded - {p.key for p in pastes}
    if unknown:
        raise MigrationError(f"Check {len(unknown)} unknown exclusion(s). IDs are case-sensitive.")
    todo = []
    pending = completed = 0
    for paste in pastes:
        status = rows.get(paste.url, {}).get("status")
        if status == "PENDING":
            pending += 1
        elif status == "OK":
            completed += 1
        elif paste.key not in excluded:
            todo.append(paste)
    print(f"Found {len(pastes)} pastes, {completed} already copied, {len(excluded)} excluded.")
    if pending:
        print(f"Check {pending} PENDING row(s) in {path.name} against GitHub.", file=sys.stderr)
    if not apply:
        print(f"Preview: {len(todo)} secret Gists would be created. No files uploaded.")
        return int(bool(pending))
    if not todo:
        return int(bool(pending))

    token = github_token()
    DATA_DIR.mkdir(mode=0o700, exist_ok=True)
    print("Anyone with a secret Gist URL can read it.")
    created = 0
    for index, paste in enumerate(todo, start=1):
        if index > 1:
            time.sleep(1.5)
        print(f"[{index}/{len(todo)}] Creating Gist", flush=True)
        if copy_paste(paste, token, rows, path):
            created += 1
    failed = len(todo) - created
    print(f"Created {created} secret Gists, {failed} failed, {pending} pending.")
    print("Mapping saved to data/pastebin_to_gist.csv")
    return int(bool(failed or pending))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--backup-dir", type=Path, help="Extracted Pastebin backup directory")
    parser.add_argument("--exclude-id", action="append", default=[], help="Omit a paste ID (repeatable)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate the backup offline (default)")
    mode.add_argument("--apply", action="store_true", help="Create secret Gists and write the mapping")
    args = parser.parse_args(argv)
    try:
        folder = args.backup_dir or default_backup()
        pastes = read_backup(folder)
        return migrate(pastes, args.apply, set(args.exclude_id))
    except HTTPError as exc:
        print(f"GitHub HTTP {exc.code}. Check credentials, permissions or rate limits.", file=sys.stderr)
    except TimeoutError:
        print("Request timed out. Check the CSV for PENDING uploads before retrying.", file=sys.stderr)
    except ValueError:
        print("Invalid request or response data. Check the configuration and CSV.", file=sys.stderr)
    except (MigrationError, OSError, HTTPException, csv.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Interrupted. Completed transfers are saved.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
