import unittest

from blogger_html import replace_embeds


KEY = "01aBcDeF"
SCRIPT = f'<script src="https://pastebin.com/embed_js/{KEY}"></script>'
GIST = '<script src="https://gist.github.com/example/abc123.js"></script>'
MAPPING = {KEY: GIST}


class BloggerHtmlTests(unittest.TestCase):
    def test_only_known_active_scripts_change(self):
        other = SCRIPT.replace(KEY, KEY.lower())
        prefix = "🌐 &amp; text\r\n<p data-html='&lt;script&gt;'>"
        content = prefix + SCRIPT + other + "\n" + SCRIPT + GIST + "</p>"
        expected = prefix + GIST + other + "\n" + GIST + GIST + "</p>"
        result = replace_embeds(content, MAPPING)
        self.assertEqual(result, (expected, [KEY, KEY], [KEY.lower()]))
        self.assertEqual(replace_embeds(expected, MAPPING), (expected, [], [KEY.lower()]))

    def test_comments_examples_and_inert_markup(self):
        content = (
            f"<!-- {SCRIPT} -->\n<textarea>{SCRIPT}</textarea>"
            f"<template>{SCRIPT}</template><noscript>{SCRIPT}</noscript>"
            f"<a href='https://pastebin.com/{KEY}'>link</a>"
            + SCRIPT.replace("<script ", "<script type='text/plain' ")
            + SCRIPT.replace("<", "&lt;")
            + SCRIPT.replace("pastebin.com", "pastebin.com.example.com")
        )
        self.assertEqual(replace_embeds(content, MAPPING), (content, [], []))

    def test_legacy_and_query_variants(self):
        for src in (
            f"http://www.pastebin.com/embed_js/{KEY}?theme=dark",
            f"//pastebin.com/embed_js.php?theme=dark&amp;i={KEY}",
        ):
            with self.subTest(src=src):
                content = f"<SCRIPT type='text/javascript' SRC = '{src}'> \n</SCRIPT >"
                self.assertEqual(replace_embeds(content, MAPPING), (GIST, [KEY], []))

    def test_unsupported_scripts_abort(self):
        for broken in (
            SCRIPT.replace(KEY, "short"),
            SCRIPT.replace("embed_js/", "raw/"),
            SCRIPT.replace("embed_js/" + KEY, f"embed_js.php?i={KEY}&amp;i={KEY}"),
            SCRIPT.replace("</script>", "inline</script>"),
            SCRIPT.replace("</script>", ""),
            SCRIPT.replace("<script ", "<script src='other' "),
        ):
            with self.subTest(script=broken), self.assertRaises(ValueError):
                replace_embeds(SCRIPT + broken, MAPPING)


if __name__ == "__main__":
    unittest.main()
