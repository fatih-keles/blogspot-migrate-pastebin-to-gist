"""Offline checks for the Pastebin backup importer and its Blogger mapping."""

import csv
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import migrate_pastebin as migration


class BackupMigrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.data = self.root / "data"
        self.data.mkdir(mode=0o700)
        self.enterContext(patch.object(migration, "DATA_DIR", self.data))
        self.enterContext(patch.object(migration.time, "sleep"))
        self.http = self.enterContext(patch.object(migration, "urlopen", side_effect=self.post))
        self.env = self.data / ".env"
        self.env.write_text("GITHUB_TOKEN=github\n")
        self.backup = self.data / "pastebin_backup_20261229"
        self.backup.mkdir()
        self.source = "  echo ✓\r\n\r\n"
        (self.backup / "title.sh - Abcd1234.txt").write_bytes(self.source.encode())
        (self.backup / "pastebin_backup_20261229.zip").write_bytes(b"ignored")
        self.mapping = self.data / "pastebin_to_gist.csv"
        self.uploads = {}

    def post(self, request, timeout):
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://api.github.com/gists")
        self.assertEqual(request.get_header("Authorization"), "Bearer github")
        gist = json.loads(request.data)
        self.assertIs(gist["public"], False)
        self.assertTrue(gist["description"])
        self.assertEqual(len(gist["files"]), 1)
        filename = next(iter(gist["files"]))
        gist["html_url"] = f"https://gist.github.com/test/abc{len(self.uploads)}"
        self.uploads[filename] = gist
        response = io.BytesIO(json.dumps(gist).encode())
        response.status = 201
        return response

    def invoke(self, *args):
        self.log = io.StringIO()
        with redirect_stdout(self.log), redirect_stderr(self.log):
            return migration.main(list(args))

    def rows(self):
        with self.mapping.open(newline="", encoding="utf-8") as stream:
            return {row["paste_id"]: row for row in csv.DictReader(stream)}

    def test_preview_needs_no_token_and_does_not_upload(self):
        self.env.write_text("")
        for args in ((), ("--dry-run",)):
            self.assertEqual(self.invoke(*args), 0)
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.http.assert_not_called()
        self.assertFalse(self.mapping.exists())

    def test_secret_gists_preserve_names_content_and_mapping(self):
        (self.backup / "01aBcDeF.txt").write_bytes(b"untitled\n")
        self.assertEqual(self.invoke("--apply"), 0)
        self.assertEqual(self.mapping.stat().st_mode & 0o777, 0o600)
        expected = {
            "Abcd1234": ("title.sh", self.source),
            "01aBcDeF": ("snippet.txt", "untitled\n"),
        }
        rows = self.rows()
        self.assertEqual(rows.keys(), expected.keys())
        for key, (name, content) in expected.items():
            gist = self.uploads[name]
            self.assertEqual(gist["description"], name)
            self.assertNotIn(key, json.dumps(gist))
            self.assertNotIn(key, self.log.getvalue())
            self.assertEqual(gist["files"][name]["content"], content)
            row = rows[key]
            self.assertEqual(row["filename"], name)
            self.assertEqual(row["pastebin_url"], f"https://pastebin.com/{key}")
            self.assertEqual(row["gist_url"], gist["html_url"])
            self.assertEqual(
                row["blogger_embed_tag"], f'<script src="{gist["html_url"]}.js"></script>'
            )
            self.assertEqual(row["visibility"], "secret")
            self.assertEqual(row["status"], "OK")
        self.assertEqual(self.invoke("--apply"), 0)
        self.assertEqual(self.http.call_count, 2)

    def test_explicit_backup_directory(self):
        other = self.root / "extracted"
        other.mkdir()
        (other / "Custom01.txt").write_text("another paste")
        self.assertEqual(self.invoke("--backup-dir", str(other), "--apply"), 0)
        self.assertEqual(list(self.rows()), ["Custom01"])
        self.assertFalse((self.root / self.mapping.name).exists())

    def test_reviewed_copy_keeps_original_untouched(self):
        self.env.write_text("# export GITHUB_TOKEN=old\nexport GITHUB_TOKEN='github'\n")
        override = self.data / ".gist-overrides"
        override.mkdir()
        name = "title.sh - Abcd1234.txt"
        (override / name).write_bytes(b"reviewed\r\n")
        self.assertEqual(self.invoke("--apply"), 0)
        self.assertIn("reviewed copy", self.log.getvalue())
        self.assertNotIn("Abcd1234", self.log.getvalue())
        self.assertNotIn("title.sh", self.log.getvalue())
        self.assertEqual(self.uploads["title.sh"]["files"]["title.sh"]["content"], "reviewed\r\n")
        self.assertEqual((self.backup / name).read_bytes(), self.source.encode())

    def test_exclusions_are_exact_and_case_sensitive(self):
        (self.backup / "Second02.txt").write_bytes(b"held back\n")
        self.assertNotEqual(self.invoke("--apply", "--exclude-id", "second02"), 0)
        self.http.assert_not_called()
        self.assertEqual(self.invoke("--apply", "--exclude-id", "Second02"), 0)
        self.assertEqual(list(self.rows()), ["Abcd1234"])
        self.assertEqual(list(self.uploads), ["title.sh"])

    def test_mistyped_override_stops_before_upload(self):
        overrides = self.data / ".gist-overrides"
        overrides.mkdir()
        (overrides / "tittle.sh - Abcd1234.txt").write_text("redacted")
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.http.assert_not_called()

    def test_invalid_and_linked_files_fail_before_upload(self):
        path = self.backup / "zzzzzzzz.txt"
        for contents in (b" \n", b"\xff", b"abc\x00"):
            path.write_bytes(contents)
            self.assertNotEqual(self.invoke("--apply"), 0)
        path.unlink()
        path.symlink_to(self.env)
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.http.assert_not_called()

    def test_mismatched_response_leaves_pending_checkpoint(self):
        def changed_content(request, timeout):
            response = self.post(request, timeout)
            data = json.loads(response.getvalue())
            data["files"]["title.sh"]["content"] = "wrong"
            changed = io.BytesIO(json.dumps(data).encode())
            changed.status = 201
            return changed

        self.http.side_effect = changed_content
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.assertEqual(self.rows()["Abcd1234"]["status"], "PENDING")
        self.assertFalse(self.rows()["Abcd1234"]["blogger_embed_tag"])

    def test_malformed_filename_rejected_before_post(self):
        (self.backup / "wrong - 123.txt").write_text("invalid")
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.http.assert_not_called()

    def test_duplicate_id_rejected_before_post(self):
        (self.backup / "Abcd1234.txt").write_text("duplicate")
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.http.assert_not_called()

    def test_rejected_upload_does_not_block_next_paste_and_can_retry(self):
        (self.backup / "Second02.txt").write_text("another paste")

        def reject_first(request, timeout):
            if self.http.call_count == 1:
                raise HTTPError(request.full_url, 422, "Validation failed", {}, None)
            return self.post(request, timeout)

        self.http.side_effect = reject_first
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.assertEqual(len(self.uploads), 1)
        self.assertIn("422", self.mapping.read_text())
        self.assertEqual(self.invoke("--apply"), 0)
        self.assertEqual(len(self.uploads), 2)
        self.assertEqual(self.http.call_count, 3)

    def test_lost_response_is_never_blindly_retried(self):
        self.http.side_effect = TimeoutError()
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.assertEqual(self.rows()["Abcd1234"]["status"], "PENDING")
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.http.assert_called_once()

    def test_rate_limit_stops_batch_and_can_resume(self):
        (self.backup / "Second02.txt").write_text("another paste")
        self.http.side_effect = HTTPError(
            "https://api.github.com/gists", 429, "Rate limited", {"Retry-After": "60"}, None
        )
        self.assertNotEqual(self.invoke("--apply"), 0)
        self.http.assert_called_once()
        self.http.side_effect = self.post
        self.assertEqual(self.invoke("--apply"), 0)
        self.assertEqual(len(self.uploads), 2)


if __name__ == "__main__":
    unittest.main()
