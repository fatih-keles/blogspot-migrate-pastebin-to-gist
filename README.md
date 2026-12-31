# Pastebin backup to GitHub Gists

This script copies each exported paste into its own **secret GitHub Gist** and builds a CSV of Blogger embed tags. The original backup, Pastebin account and blog stay unchanged. It uses the Python standard library and needs no Pastebin API credentials.

**Keep `data/` private.** It holds credentials, exports, CSVs, reviewed copies and backups. Git ignores the entire folder and `.venv/`. Only the files marked with `!` in `.gitignore` are included by default. Review new source files before adding them to that list. Never upload a ZIP of the whole working folder.

## Download your Pastebin backup

1. Sign in to Pastebin and open [Download all your pastes](https://pastebin.com/user/backup).
2. Run `mkdir -p -m 700 data` in the project directory. Save the ZIP in `data/` and extract it to a folder such as `data/pastebin_backup_20261229/`.
3. Review the files for passwords, tokens and other sensitive data before uploading. The export contains no visibility information. **Anyone who has a [secret Gist link](https://docs.github.com/en/get-started/writing-on-github/editing-and-sharing-content-with-gists/creating-gists) can read the Gist.** Embedding it in a public blog exposes the link.

The importer reads only the top-level `.txt` files. The eight-character Pastebin ID is case-sensitive and can start with a zero. New Gists use the title as the filename and description. Untitled pastes and titles containing their Pastebin ID use `snippet.txt`.

| Exported file | Pastebin ID | Gist filename |
| --- | --- | --- |
| `example.sh - Abcd1234.txt` | `Abcd1234` | `example.sh` |
| `01aBcDeF.txt` | `01aBcDeF` | `snippet.txt` |

## Preview and transfer

Run the commands from this project directory with Python 3.11 or newer. The default preview checks filenames, duplicate IDs and UTF-8 content locally. It needs no token and makes no network requests.

```bash
python3 migrate_pastebin.py --dry-run
```

If there is more than one backup, select the extracted directory explicitly. Repeat `--exclude-id` for each paste you want to leave out of this run. Use the same exclusions with `--apply`.

```bash
python3 migrate_pastebin.py --backup-dir data/pastebin_backup_20261229 --dry-run
```

To redact a credential without changing the backup, put a reviewed copy in `data/.gist-overrides/`. Give it the **exact exported filename**, including the ID and final `.txt`. Preview and upload show the entry numbers that use reviewed copies. Keep these copies with the backup. The importer does not automatically find or remove secrets.

For uploads, put `GITHUB_TOKEN=your_token_here` in `data/.env` or export `GITHUB_TOKEN` in the shell. The shell value takes precedence. The token needs [Gists write permission](https://docs.github.com/en/rest/gists/gists#create-a-gist) or the classic `gist` scope.

```bash
python3 migrate_pastebin.py --backup-dir data/pastebin_backup_20261229 --apply
```

Run only one upload at a time. Each successful response is checked for secret visibility, the filename and exact file content, including line endings. GitHub Gists do not inherit Pastebin expiration dates.

## Resume and use the mapping

Keep `data/pastebin_to_gist.csv` in place. It holds the Pastebin ID and URL, Gist filename and URL, Blogger embed tag, status and Gist visibility. Protect this file along with your backup and token. Deleting it removes the record used to avoid duplicates.

- `OK` means the Gist was verified. Rerunning skips that Pastebin ID even if the source changed.
- `FAILED` rows are retried on the next upload. Fix authentication errors or wait for rate limits to reset first.
- `PENDING` means the upload outcome is uncertain. Compare the reviewed content and filename with your recent Gists. If GitHub created the Gist, verify its contents and visibility, fill in the URL and embed tag and set the CSV status to `OK`. If it was never created, remove just that row and rerun.

For the Blogger migration, match the ID from each Pastebin embed to an `OK` row and use its `blogger_embed_tag`. The importer itself never edits Blogger.

## Update the audited OCI Daily posts

The second script, `migrate_blogger.py`, targets only the 31 published OCI Daily posts marked ready in `data/blogger_embed_audit.csv`. It uses the existing `data/pastebin_to_gist.csv` to replace 108 active Pastebin scripts. It leaves HTML comments, the VNC post with missing sources, other posts and drafts alone. **Publishing a Gist embed makes its link visible to visitors.**

On the DNS failover, QRadar, IIS/NFS and web deployment posts, floating screenshots can hide the code while leaving the Gist footer visible. The `CLEAR_FLOATS` list identifies the affected embeds by post path and position in the private audit, counting from 1. The migration wraps each of those scripts in `<div style="clear: both;">…</div>` so the code starts below the image. The public verifier checks the wrappers in the HTML. To check the layout, open the published post on desktop and in Blogger's mobile view (`?m=1`) and check the code above each footer.

Use the project virtual environment for the Google libraries and tests. For a fresh checkout, create it with `python3 -m venv .venv` before running these commands.

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest -v
python migrate_blogger.py --offline
```

The offline preview requires the private mapping, audit and original 38-post snapshot in `data/blogger_backups/public_before/posts.json`. It will continue to show the original changes even after the migration is complete.

### Set up Blogger API access

1. In [Google Cloud Console](https://console.cloud.google.com/), select or create a project. Under **APIs & Services → Library**, enable **Blogger API v3**.
2. Configure the OAuth consent screen. If the app is in **Testing**, add the Google account that manages OCI Daily under **Audience → Test users**.
3. Under **APIs & Services → Credentials**, create an **OAuth client ID** for a **Desktop app**. Run `mkdir -p -m 700 data data/oauth` and save the downloaded JSON as `data/oauth/client_secret.json`.
4. From the project directory, run `python blogger_auth.py --login` and leave the terminal open. Open the printed link on the same computer (use your Windows browser for WSL2). Sign in with the blog account and grant [Blogger read/write access](https://developers.google.com/blogger/docs/3.0/using) (`https://www.googleapis.com/auth/blogger`).
5. Run `python migrate_blogger.py` to verify access, back up the published posts and preview changes without publishing.

The script saves and refreshes `data/oauth/token.json` automatically. Keep both JSON files private in the Git-ignored `data/oauth/` directory. If access is revoked, repeat step 4.

### Apply and verify

```bash
python migrate_blogger.py --apply
python verify_blogger.py
```

The public verifier fetches the published feed without signing in. It compares the HTML, comments, titles, labels, URLs and publication dates against the original snapshot and the 108 approved changes. Subsequent edits or new posts can also cause differences. For an offline check, pass the path to a saved post-migration public feed as an argument.

The script saves a fresh `before.json` in a timestamped folder under `data/blogger_backups/` before writing. It checks each post again, [patches only its HTML content](https://developers.google.com/blogger/docs/3.0/reference/posts/patch), reads the result back and records the outcome in `progress.json`. It saves `after.json` after the batch and compares every original post with the expected result. The initial public feeds are in `data/blogger_backups/public_before/`.

Keep these backups private. If an update is interrupted, retain the original backup and run a live preview. A `PENDING` entry means that the update has yet to be verified. The preview detects completed replacements and stops on unexpected changes to the audited embeds. A rerun skips posts already containing all the expected Gist tags.
