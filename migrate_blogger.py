"""Replace the audited Pastebin embeds on published OCI Daily posts."""

import argparse
import csv
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from blogger_auth import access_token
from blogger_html import replace_embeds
from migrate_pastebin import MigrationError, read_mapping
from project_paths import BACKUPS, DATA_DIR

BLOG_ID = "2068050016344513281"
HOST = "oci-daily.blogspot.com"
ROOT = f"https://www.googleapis.com/blogger/v3/blogs/{BLOG_ID}"
STABLE_FIELDS = ("id", "url", "title", "published", "labels", "location", "status")
# Floating screenshots leave these Gists little or no room on desktop or mobile.
# Use one-based positions in each post's private audit to avoid publishing paste IDs.
CLEAR_FLOATS = {
    "/2024/03/back-to-basics-securing-web-deployments.html": (1, 6),
    "/2026/01/deploy-qradar-console-siem-on-oci-using.html": (1, 2),
    "/2026/01/dns-failover-on-oci-using-dns-steering.html": (2, 3, 4),
    "/2026/01/iis-nfs-and-drive-letter-trap-using-oci.html": (4,),
}


def post_embeds(path, mapping, approved):
    """Keep the Gist script intact and position it below a preceding float."""
    tags = mapping.copy()
    for position in CLEAR_FLOATS.get(path, ()):
        if not 1 <= position <= len(approved):
            raise ValueError(f"Missing audited embed on {path}.")
        key = approved[position - 1]
        tags[key] = f'<div style="clear: both;">{mapping[key]}</div>'
    return tags


def post_path(url):
    parts = urlsplit(url)
    if parts.hostname != HOST or parts.scheme not in ("https", "http"):
        raise ValueError("Unexpected blog URL.")
    return parts.path


def targets():
    mapping = {}
    for row in read_mapping(DATA_DIR / "pastebin_to_gist.csv").values():
        if row["status"] != "OK":
            continue
        tag = f'<script src="{row["gist_url"]}.js"></script>'
        if tag != row["blogger_embed_tag"]:
            raise ValueError("Unexpected Gist script in CSV.")
        mapping[row["paste_id"]] = tag
    expected = defaultdict(list)
    with (DATA_DIR / "blogger_embed_audit.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row["status"] == "Ready":
                expected[post_path(row["post_url"])].append(row["pastebin_id"])
    if len(expected) != 31 or sum(map(len, expected.values())) != 108:
        raise ValueError("Audit differs from the approved 31 posts and 108 embeds.")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("Duplicate Gist mapping.")
    return mapping, expected


def plan(posts, mapping, expected):
    """Only audited posts with a complete match are eligible for editing."""
    changes, done, seen = [], 0, set()
    for post in posts:
        path = post_path(post["url"])
        if path not in expected:
            continue
        if path in seen or post.get("status", "LIVE") != "LIVE" or not str(post["id"]).isdigit():
            raise ValueError(f"Duplicate or non-live post at {path}")
        seen.add(path)
        content = post["content"]
        approved = expected[path]
        tags = post_embeds(path, mapping, approved)
        updated, keys, missing = replace_embeds(content, tags)
        if not keys and not missing and all(content.count(tags[k]) == 1 for k in approved):
            done += 1
            continue
        if missing or keys != approved or any(mapping[k] in content for k in approved):
            raise ValueError(f"The active embeds on {path} differ from the audit.")
        if replace_embeds(updated, mapping) != (updated, [], []):
            raise ValueError(f"Unexpected remaining embeds on {path}")
        changes.append((post, updated, keys))
    if seen != set(expected):
        raise ValueError(f"Missing {len(set(expected)-seen)} audited posts in Blogger.")
    return changes, done


def public_posts(source):
    feed = json.loads(source.read_text(encoding="utf-8"))["feed"]
    if feed["id"]["$t"] != f"tag:blogger.com,1999:blog-{BLOG_ID}":
        raise ValueError("Unexpected blog in public backup.")
    posts = []
    for entry in feed.get("entry", []):
        posts.append({
            "id": entry["id"]["$t"].rsplit(".post-", 1)[1],
            "url": next(link["href"] for link in entry["link"] if link["rel"] == "alternate"),
            "title": entry["title"]["$t"], "content": entry["content"]["$t"],
            "published": entry["published"]["$t"], "updated": entry["updated"]["$t"],
        })
    if len(posts) != int(feed["openSearch$totalResults"]["$t"]):
        raise ValueError("Incomplete public backup.")
    return posts


def save_json(path, data):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


class Blogger:
    def __init__(self, token):
        self.token = token

    def request(self, path="", *, query=None, content=None, etag=None):
        url = ROOT + path
        if query:
            url += "?" + urlencode(query)
        req = Request(url, headers={"Accept": "application/json", "User-Agent": "OCI-Daily-Migration/1"})
        req.add_unredirected_header("Authorization", "Bearer " + self.token)
        if content is not None:
            req.method = "PATCH"
            req.add_header("Content-Type", "application/json; charset=utf-8")
            req.data = json.dumps({"content": content}).encode()
            if etag:
                req.add_header("If-Match", etag)
        with urlopen(req, timeout=45) as r:
            obj = json.load(r)
            if r.headers.get("ETag"):
                obj.setdefault("etag", r.headers["ETag"])
            return obj

    def snapshot(self):
        blog = self.request()
        if str(blog["id"]) != BLOG_ID or post_path(blog["url"]) != "/":
            raise ValueError("Blogger returned a different blog.")
        posts, tokens = [], set()
        query = {"fetchBodies": "true", "status": "live", "view": "ADMIN", "maxResults": 100}
        while True:
            data = self.request("/posts", query=query)
            posts.extend(data.get("items", []))
            token = data.get("nextPageToken")
            if not token:
                break
            if token in tokens:
                raise ValueError("Blogger repeated a page token.")
            tokens.add(token)
            query["pageToken"] = token
        if len({p["id"] for p in posts}) != len(posts) or any("content" not in p for p in posts):
            raise ValueError("Invalid or incomplete post listing.")
        return {"blog": blog, "posts": posts}

    def get(self, post_id):
        return self.request(f"/posts/{post_id}", query={"view": "ADMIN"})


def verify(post, after, expected_html):
    for field in STABLE_FIELDS:
        if post.get(field) != after.get(field):
            raise ValueError(f"Post {post['id']} has a changed {field} field.")
    if after["content"] != expected_html:
        raise ValueError(f"Post {post['id']} HTML differs from the expected version.")


def apply_changes(api, changes, folder):
    journal = []
    for number, (post, new_html, keys) in enumerate(changes, 1):
        pid = post["id"]
        live = api.get(pid)
        verify(post, live, post["content"])
        if live.get("updated") != post.get("updated"):
            raise ValueError(f"Post {pid} changed after backup.")
        print(f"[{number}/{len(changes)}] {pid}  {len(keys)} embeds", flush=True)
        journal.append({"id": pid, "url": post["url"], "paste_ids": keys, "status": "PENDING"})
        save_json(folder / "progress.json", journal)
        api.request(f"/posts/{pid}", content=new_html, etag=live.get("etag"))
        after = api.get(pid)
        verify(live, after, new_html)
        journal[-1]["status"] = "VERIFIED"
        save_json(folder / "progress.json", journal)
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="Check the original public feed locally")
    mode.add_argument("--apply", action="store_true", help="Back up and edit the audited posts")
    args = parser.parse_args()
    mapping, expected = targets()
    if args.offline:
        posts = public_posts(BACKUPS / "public_before" / "posts.json")
    else:
        api = Blogger(access_token())
        snapshot = api.snapshot()
        posts = snapshot["posts"]
        originals = public_posts(BACKUPS / "public_before" / "posts.json")
        if not {p["id"] for p in originals}.issubset({str(p["id"]) for p in posts}):
            raise ValueError("Live Blogger listing does not contain all original published posts.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        folder = Path(tempfile.mkdtemp(prefix=stamp+"-", dir=BACKUPS))
        save_json(folder / "before.json", snapshot)
        print(f"Full published post backup saved to {folder}", flush=True)
    changes, done = plan(posts, mapping, expected)
    print(f"{len(posts)} published, {len(changes)} posts to update, "
          f"{sum(len(keys) for _, _, keys in changes)} embeds, {done} already done.", flush=True)
    if args.apply and changes:
        apply_changes(api, changes, folder)
        final = api.snapshot()
        save_json(folder / "after.json", final)
        remaining, count = plan(final["posts"], mapping, expected)
        if remaining or count != len(expected):
            raise ValueError("Final check found missing replacements.")
        final_by_id = {post["id"]: post for post in final["posts"]}
        changed = {p["id"]: content for p, content, _ in changes}
        for p in posts:
            verify(p, final_by_id[p["id"]], changed.get(p["id"], p["content"]))
        print(f"Verified {count} migrated posts and {len(posts)-len(changed)} unchanged posts.")


if __name__ == "__main__":
    try:
        main()
    except HTTPError as error:
        print(f"Blogger HTTP {error.code} for {urlsplit(error.url).path}. Stopped.", file=sys.stderr)
        sys.exit(1)
    except (OSError, HTTPException, ValueError, KeyError, MigrationError, csv.Error) as error:
        sys.exit(f"Stopped: {error}")
