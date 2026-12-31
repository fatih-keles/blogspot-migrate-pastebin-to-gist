"""Use the Google credentials shared with data/oauth/test_blogger.py."""

import argparse
import json
import os
import sys
import tempfile

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from project_paths import OAUTH

SCOPE = "https://www.googleapis.com/auth/blogger"


def save_credentials(creds):
    with tempfile.NamedTemporaryFile("w", dir=OAUTH, delete=False) as stream:
        stream.write(creds.to_json())
    os.replace(stream.name, OAUTH / "token.json")


def credentials():
    path = OAUTH / "token.json"
    if not path.is_file() or path.is_symlink():
        raise ValueError("Run .venv/bin/python blogger_auth.py --login to authorize Blogger.")
    creds = Credentials.from_authorized_user_file(str(path))
    if not creds.has_scopes([SCOPE]):
        raise ValueError("The saved token lacks Blogger access. Run blogger_auth.py --login.")
    if not creds.valid:
        if not creds.refresh_token:
            raise ValueError("Token expired. Run blogger_auth.py --login.")
        try:
            creds.refresh(Request())
        except GoogleAuthError:
            raise ValueError("Could not refresh Blogger access. Check Google login and connectivity.") from None
        save_credentials(creds)
    return creds


def access_token():
    return credentials().token


def login():
    clients = [p for p in OAUTH.glob("*.json") if p.name != "token.json" and not p.is_symlink()
               and "installed" in json.loads(p.read_text(encoding="utf-8"))]
    if len(clients) != 1:
        raise ValueError("Expected one Google desktop OAuth client JSON in data/oauth/.")
    flow = InstalledAppFlow.from_client_secrets_file(
        str(clients[0]), [SCOPE], autogenerate_code_verifier=True
    )
    creds = flow.run_local_server(port=0, open_browser=False, prompt="consent", timeout_seconds=600)
    save_credentials(creds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--login", action="store_true", help="Print a new sign-in link for manual login")
    args = parser.parse_args()
    try:
        if args.login:
            login()
        credentials()
        print("Saved credentials are valid for the Blogger scope.")
    except (OSError, ValueError, GoogleAuthError) as error:
        sys.exit(f"Unable to load Blogger credentials ({type(error).__name__}).")
