"""Test the Blogger credential cache without touching the real oauth folder."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import blogger_auth as auth


class BloggerAuthTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(auth, "OAUTH", self.folder))
        self.token_file = self.folder / "token.json"
        self.token_file.write_text("{}")
        self.load = self.enterContext(patch.object(auth.Credentials, "from_authorized_user_file"))
        self.creds = self.load.return_value
        self.creds.valid = True
        self.creds.has_scopes.return_value = True
        self.creds.token = "test-token"

    def test_existing_credentials_work_without_login(self):
        self.assertEqual(auth.access_token(), "test-token")
        self.load.assert_called_once_with(str(self.token_file))
        self.creds.has_scopes.assert_called_once_with([auth.SCOPE])
        self.creds.refresh.assert_not_called()
        self.assertEqual(self.token_file.read_text(), "{}")

    def test_expired_token_is_refreshed_and_saved(self):
        self.creds.valid = False
        self.creds.refresh_token = "refresh"
        self.creds.to_json.return_value = '{"token": "new"}'
        with patch.object(auth, "Request") as transport:
            auth.credentials()
        self.creds.refresh.assert_called_once_with(transport.return_value)
        self.assertEqual(self.token_file.read_text(), self.creds.to_json.return_value)
        self.assertEqual(self.token_file.stat().st_mode & 0o777, 0o600)

    def test_missing_scope_or_token_stops_without_browser(self):
        self.creds.has_scopes.return_value = False
        with self.assertRaises(ValueError):
            auth.access_token()
        self.token_file.unlink()
        with self.assertRaises(ValueError):
            auth.access_token()
        self.creds.refresh.assert_not_called()

    def test_explicit_login_leaves_browser_choice_to_user(self):
        (self.folder / "client.json").write_text('{"installed": {}}')
        with patch.object(auth.InstalledAppFlow, "from_client_secrets_file") as create:
            run = create.return_value.run_local_server
            run.return_value = Mock(to_json=Mock(return_value="{}"))
            auth.login()
            self.assertIs(run.call_args.kwargs["open_browser"], False)
