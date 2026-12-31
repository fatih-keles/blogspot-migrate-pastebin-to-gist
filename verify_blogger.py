"""Verify the OCI Daily migration against a public Blogger feed, without OAuth."""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from blogger_html import replace_embeds
from migrate_blogger import BACKUPS, BLOG_ID, HOST, post_embeds, post_path, targets
from migrate_pastebin import MigrationError

FEED = f"https://{HOST}/feeds/posts/default?alt=json&max-results=500"
VNC_PATH = "/2025/12/vcn-console-connection-from-windows-to.html"


def posts(data):
    feed = json.loads(data)["feed"]
    if feed["id"]["$t"] != f"tag:blogger.com,1999:blog-{BLOG_ID}":
        raise ValueError("Wrong blog in feed.")
    entries = feed["entry"]
    index = {entry["id"]["$t"]: entry for entry in entries}
    if len(index) != len(entries) or len(entries) != int(feed["openSearch$totalResults"]["$t"]):
        raise ValueError("Duplicate posts or incomplete public feed.")
    return index


def metadata(entry):
    url, = (link["href"] for link in entry["link"] if link["rel"] == "alternate")
    labels = sorted(label["term"] for label in entry.get("category", []))
    return url, entry["title"]["$t"], labels


def publication_change(before, after, edited):
    """Distinguish Blogger's loss of subsecond precision from a new posting time."""
    old = datetime.fromisoformat(before)
    new = datetime.fromisoformat(after)
    if old == new:
        return 0
    if edited and old.replace(microsecond=0) == new:
        return old.microsecond
    raise ValueError("Publication time changed.")


def verify(data):
    old = posts((BACKUPS / "public_before" / "posts.json").read_bytes())
    live = posts(data)
    if len(old) != 38 or old.keys() != live.keys():
        raise ValueError(f"Published post IDs differ. Original {len(old)}, current {len(live)}.")
    mapping, audit = targets()
    changed = applied = remaining = commented = 0
    vnc_unchanged = False
    issues = []
    precision_loss = []
    for pid, before in old.items():
        after = live[pid]
        path = post_path(metadata(before)[0])
        original = before["content"]["$t"]
        current = after["content"]["$t"]
        approved = audit.get(path, [])
        expected = original
        if approved:
            expected, keys, missing = replace_embeds(original, post_embeds(path, mapping, approved))
            if keys != approved or missing:
                raise ValueError("Audited IDs do not match the original public feed.")
        if current != expected:
            issues.append((pid, "HTML"))
        if metadata(before) != metadata(after):
            issues.append((pid, "URL, title or labels"))
        try:
            loss = publication_change(before["published"]["$t"], after["published"]["$t"],
                                      bool(approved) and current == expected)
            if loss:
                precision_loss.append(loss)
        except ValueError:
            issues.append((pid, "publication date or time"))
        comments = re.findall(r"<!--.*?-->", current, re.S)
        if comments != re.findall(r"<!--.*?-->", original, re.S):
            issues.append((pid, "HTML comments"))
        # Reader comment counts and modification timestamps can change independently.
        commented += sum(comment.count("pastebin.com/embed_js/") for comment in comments)
        active = replace_embeds(current, {})[2]
        remaining += len(active)
        if path == VNC_PATH:
            vnc_unchanged = original == current and len(active) == 7
        changed += current != original
        applied += sum(current.count(mapping[key]) == 1 for key in approved)
    print(f"Public posts {len(live)}, changed {changed}, unchanged {len(live) - changed}.")
    print(f"Audited Gists {applied}, active Pastebin {remaining}, commented Pastebin {commented}.")
    if precision_loss:
        print(f"Publication timestamps truncated to whole seconds on {len(precision_loss)} edited "
              f"posts ({min(precision_loss)/1000:g} to {max(precision_loss)/1000:g} ms).")
    print(f"VNC unchanged {vnc_unchanged}. Unexpected differences {len(issues)}.")
    for pid, reason in issues:
        print(f"Post {pid.rsplit('-', 1)[-1]} differs in {reason}.")
    return not issues and vnc_unchanged and (changed, applied, remaining, commented) == (31, 108, 7, 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", type=Path, nargs="?", help="Saved JSON public feed for offline checks")
    args = parser.parse_args()
    if args.feed:
        data = args.feed.read_bytes()
    else:
        req = Request(FEED, headers={"Cache-Control": "no-cache", "User-Agent": "OCI-Daily-Check/1"})
        with urlopen(req, timeout=45) as response:
            data = response.read()
    return 0 if verify(data) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, MigrationError) as exc:
        sys.exit(f"Verification stopped. {exc}")
