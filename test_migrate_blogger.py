"""Offline checks of the Blogger migration using synthetic HTML and API responses."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

import migrate_blogger as blog


KEY = "Abcd1234"
PASTE = f'<script src="https://pastebin.com/embed_js/{KEY}"></script>'
GIST = '<script src="https://gist.github.com/demo/abc123.js"></script>'
MAPPING = {KEY: GIST}
AUDIT = {"/post.html": [KEY]}


def post(**fields):
    return {
        "id": "42", "url": f"https://{blog.HOST}/post.html", "status": "LIVE",
        "title": "Demo", "published": "original", "updated": "v1",
        "labels": ["Demo"], "content": PASTE, **fields,
    }


class BloggerTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(blog.time, "sleep"))
        self.urlopen = self.enterContext(patch.object(blog, "urlopen"))

    def test_plan_is_idempotent_and_skips_unaudited_posts(self):
        original = post()
        other = post(id="77", url=f"https://{blog.HOST}/other.html")
        changes, done = blog.plan([original, other], MAPPING, AUDIT)
        self.assertEqual((changes, done), ([(original, GIST, [KEY])], 0))
        self.assertEqual(blog.plan([post(content=GIST), other], MAPPING, AUDIT), ([], 1))

    def test_clear_floats_only_on_selected_embeds_and_post(self):
        with patch.object(blog, "CLEAR_FLOATS", {"/post.html": (1,)}):
            wrapped = f'<div style="clear: both;">{GIST}</div>'
            markup = '<img style="float:left">' + PASTE
            changes, _ = blog.plan([post(content=markup)], MAPPING, AUDIT)
            expected = markup.replace(PASTE, wrapped)
            self.assertEqual(changes[0][1], expected)
            self.assertEqual(blog.plan([post(content=expected)], MAPPING, AUDIT), ([], 1))
            self.assertEqual(blog.post_embeds("/other.html", MAPPING, [KEY])[KEY], GIST)
            self.assertEqual(MAPPING[KEY], GIST)

    def test_layout_uses_post_order_and_rejects_missing_positions(self):
        other = GIST.replace("abc123", "def456")
        tags = {KEY: GIST, "Second02": other}
        with patch.object(blog, "CLEAR_FLOATS", {"/post.html": (2,)}):
            result = blog.post_embeds("/post.html", tags, ["Second02", KEY])
            self.assertEqual(result["Second02"], other)
            self.assertEqual(result[KEY], f'<div style="clear: both;">{GIST}</div>')
            with self.assertRaises(ValueError):
                blog.post_embeds("/post.html", tags, [KEY])

    def test_incomplete_or_changed_audit_blocks_all_writes(self):
        partial = post(content=PASTE + PASTE.replace(KEY, "Missing1"))
        for posts in ([], [partial], [post(content=GIST + PASTE)],
                      [post(status="DRAFT")], [post(), post()]):
            with self.subTest(posts=posts), self.assertRaises(ValueError):
                blog.plan(posts, MAPPING, AUDIT)

    def test_verify_detects_metadata_and_content_changes(self):
        blog.verify(post(), post(updated="v2", content=GIST), GIST)
        for altered in (post(), post(content=GIST, labels=[]), post(content=GIST, title="Other")):
            with self.subTest(after=altered), self.assertRaises(ValueError):
                blog.verify(post(), altered, GIST)

    def test_patch_sends_only_content_and_uses_current_etag(self):
        response = io.BytesIO(b'{"id":"42"}')
        response.headers = {"ETag": '"new"'}
        self.urlopen.return_value = response
        result = blog.Blogger("dummy").request("/posts/42", content=GIST, etag='"old"')
        req = self.urlopen.call_args.args[0]
        self.assertEqual(req.full_url, blog.ROOT + "/posts/42")
        self.assertEqual(req.get_method(), "PATCH")
        self.assertEqual(req.get_header("If-match"), '"old"')
        self.assertEqual(json.loads(req.data), {"content": GIST})
        self.assertEqual(result["etag"], '"new"')

    def test_stale_post_prevents_patch(self):
        api = Mock()
        api.get.return_value = post(updated="v2")
        with self.assertRaises(ValueError):
            blog.apply_changes(api, [(post(), GIST, [KEY])], self.folder)
        api.request.assert_not_called()
        self.assertFalse((self.folder / "progress.json").exists())

    def test_unsuccessful_readback_leaves_pending_checkpoint(self):
        api = Mock()
        api.get.return_value = post()
        api.request.return_value = post(content=GIST)
        with self.assertRaises(ValueError):
            blog.apply_changes(api, [(post(), GIST, [KEY])], self.folder)
        self.assertEqual(api.get.call_count, 2)
        journal = json.loads((self.folder / "progress.json").read_text())
        self.assertEqual(journal[0]["status"], "PENDING")

    def test_apply_backs_up_before_patch_then_reads_back_and_verifies(self):
        before = {"posts": [post()]}
        after = {"posts": [post(content=GIST, updated="v2")]}
        api = Mock()
        api.snapshot.side_effect = [before, after]
        api.get.side_effect = [post(etag='"fresh"'), after["posts"][0]]

        def checkpoint(*args, **kwargs):
            folder, = self.folder.iterdir()
            self.assertEqual(json.loads((folder / "before.json").read_text()), before)
            journal = json.loads((folder / "progress.json").read_text())
            self.assertEqual(journal[0]["status"], "PENDING")

        api.request.side_effect = checkpoint
        with (
            patch.object(blog, "BACKUPS", self.folder),
            patch.object(blog, "targets", return_value=(MAPPING, AUDIT)),
            patch.object(blog, "public_posts", return_value=before["posts"]),
            patch.object(blog, "access_token", return_value="dummy"),
            patch.object(blog, "Blogger", return_value=api),
            patch.object(blog.sys, "argv", ["migrate_blogger.py", "--apply"]),
        ):
            blog.main()
        api.request.assert_called_once_with("/posts/42", content=GIST, etag='"fresh"')
        self.assertEqual(api.method_calls, [
            call.snapshot(), call.get("42"), call.request("/posts/42", content=GIST, etag='"fresh"'),
            call.get("42"), call.snapshot(),
        ])
        folder, = self.folder.iterdir()
        journal = json.loads((folder / "progress.json").read_text())
        self.assertEqual(journal[0]["status"], "VERIFIED")
        self.assertEqual(json.loads((folder / "after.json").read_text()), after)


if __name__ == "__main__":
    unittest.main()
