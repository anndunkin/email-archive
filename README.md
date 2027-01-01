# Email Archive

Searchable archive for old email held in Outlook `.pst`, `.ost` and `.msg` files. Python (FastAPI + SQLite FTS5) with a browser UI. Runs as a Windows desktop app or as a Docker service on a NAS. No PHP.

**Current release: v1.5.2**

## How it stores data
- Search index (`index.db`) and settings live locally (`%APPDATA%\EmailArchive`) for speed.
- Each message is saved twice: a readable HTML page showing the email as written (`messages/<year>/<month>/<date time> - <subject> - <id>.html`, opens in any browser; scripts and remote images are removed) and a technical record used for rebuilding the index (`_data/<year>/<id>.json`). Attachments live in `attachments/<original name>` and are linked from the page; a missing extension is added from the file content. An email attached to another email is saved the same way, with links between the two.
- Each contact is saved as a vCard (`contacts/<name> - <id>.vcf`, opens in Outlook and most address books) and as a complete record (`_data/contacts/<id>.json`).
- Upgrading from 0.6.x or earlier: the search index is replaced (the old one is kept as `index.db.before-0.7`). Import your PST files again to get the original formatting, then use Files > Remove old-format message files.
- Reading: the Search tab shows the message in a sandboxed frame. Attachments have Open (uses the Windows default program; programs, scripts, HTML and macro documents are refused) and Save as.
- Network folders: every path box has a Network... button, an in-app folder browser that accepts `\\nas\share` paths.
- Ingest shows progress: file check, message count, then messages processed, new/duplicate/attachment counts, current folder and time left. Files are saved to the NAS in groups, several at a time. Stop import ends it after the current group; importing the same file again continues it without duplicates.
- The files are the source of truth: Repair rebuilds the whole index from them.

## Features
- An offline Outlook mailbox (`.ost` file) is imported like a `.pst` file. Close Outlook first if it still uses the file. Shared folders in it, such as other people's calendars and team sites, are left out.
- Single emails saved as `.msg` files can be imported one at a time or as a whole folder with its subfolders, which counts as one import and keeps the folder names. An email that is already in the archive is recognized, also when it has no message ID. One without any date gets the date of its file, marked "approximate". Non-delivery reports and mailbox-full notices among these files are left out.
- Import by path (best for large files on a NAS) or upload. Messages already archived are skipped, even across different PST files and when they have no message ID, as with most sent emails.
- Emails attached to other emails are saved in full, at any depth, and can be searched. One that is also filed on its own is stored once.
- News feeds are never imported. Settings holds a list of Outlook folders to leave out (RSS Feeds, MSNBC News, System Access, Dell Calendar and four folders in which Outlook keeps empty records of its own, to start with) and a button that removes what is already in the archive from them, after confirmation.
- Damaged items keep whatever can be read, and are listed for each file on the Import tab.
- Categories for emails, sticky notes, chats and journal entries. Pasted pictures and documents are saved as normal files next to the original object, signed emails are readable, voice notes are saved as WAV, and links to files kept online are listed.
- When another copy of an email has something the saved one lacks (a file, an attached email, a link, more text), it is added to the saved email.
- After upgrading from before 1.3.0, use Update archive once to apply the above to what is already saved.
- Files imported before 1.2.0 show "import again". Importing them once more adds contact details and attached emails; emails are not duplicated.
- Outlook's own synchronization logs, its "Modification Resolution" notices and phone mailbox logs are never imported.
- Emails deleted from the archive on purpose are remembered, so importing a file again does not bring them back. Settings shows how many there are and can allow them again.
- Calendar entries and tasks are skipped, unless something is attached to them. One without a date is kept only for a file that is not in the archive yet. Meeting invitations and task requests received as email are kept. To remove those imported before 1.0.0, see `tools/remove_calendar_and_tasks.py`.
- Attachments are saved with their original names in one folder; name clashes with different content become `name (2).ext`.
- Ingested-file list and pre-check: every PST is recorded by content hash (SHA-256), so a renamed or copied file is recognized. Check a file or whole folder before giving it to the archive; ingesting a known file is skipped unless you choose to import it again.
- RTF bodies (including RTF with embedded HTML) are converted to text; the original RTF is kept in the message record.
- Search by text, sender, date range, attachments, or part of an attachment name. Results list each email's attachments by name; click a name to open it.
- Files tab: browse the store, see the attachment names under each saved email, filter by file or attachment name, click a file to open it, rename, move, delete (confirmation required), verify checksums, repair the index.
- Address book tab, contacts: full details of every Outlook contact and contact group. The same person found in several files becomes one contact that keeps every different value. Entries of Outlook's autocomplete list with only a name and an address are left out. People are matched by email address (unless their first names differ), or by full name plus a shared phone, address or company. Search by any detail, find someone's emails, delete (confirmation required), export to CSV/JSON in the Address Book app's fields or vCard; details without a field go into the notes.
- Address book tab, addresses seen in email: every email address from headers and bodies, plus US mailing addresses found in bodies, deduplicated. Export CSV/JSON using the field names of the [Address Book app](https://github.com/anndunkin/address-book) (no mapping needed) or vCard 3.0.
- Writing reference: download the text of messages sent from your addresses (set them in Settings), quoted replies removed.

## Run
```
pip install -r requirements.txt
python packaging/libpff/build.py wheels      # needs a C compiler
pip install --force-reinstall --no-index --find-links wheels libpff-python
python -m emailarchive            # http://127.0.0.1:8765
```
The two library steps add attached emails and complete contact details. Without them the app still runs, but attached emails are only listed by name and custom contact fields (including email addresses) are missing.

NAS / Docker: `EMAILARCHIVE_TOKEN=<long random value> EMAILARCHIVE_ALLOWED_HOSTS=<names or addresses you open it with, separated by commas> docker compose up -d` (edit the volume paths in `docker-compose.yml`). The server refuses to listen on a network address without a token. Put it behind HTTPS (reverse proxy) if reachable beyond your LAN.

## Backup
The Backup tab copies the archive files, the search index and the settings to `Email Archive Backup` on a drive you choose.
- Use an NTFS or exFAT drive. FAT32 is refused because it cannot hold a large index. NTFS needs less room, as the archive has many small files.
- Turn on BitLocker for the drive in Windows first. The app warns when it is off, and never changes encryption itself. Keep the recovery key away from the drive.
- Each file is copied, read back and compared with its original by SHA-256. `backup.db` on the drive lists every file with its checksum.
- Later backups copy only new and changed files. Deleted files stay in `files`, earlier versions of changed files go to `older versions`, until Clean up. Deleted emails are no longer in the index, so open them from `files\messages`.
- If a folder on the NAS cannot be listed, the backup stops; nothing is taken for deleted.
- Check backup reads the whole drive again. Disconnect and reconnect the drive first, so that Windows reads from the drive and not from memory.
- Open this backup works on any computer with the app and does not write to the drive.
- To restore: copy the folders inside `files` to the new archive folder, set it in Settings, close the app and copy `index.db` to `%APPDATA%\EmailArchive` (or use Repair index instead).

## Security
Binds to localhost by default; answers only to its own address (DNS rebinding) and refuses requests started by other web pages; bearer-token auth for network use; mutating requests need a custom header (CSRF); strict CSP, no inline script; all store paths validated against traversal; parameterized SQL and sanitized FTS queries; CSV formula-injection neutralized; destructive actions need confirmation. CI runs tests, `bandit` and `pip-audit`.

## Home and away NAS access (v1.4.3)
The archive files are in one NAS folder, set in Settings: a folder, drive or `\\nas\share` path. A `\\nas\share` path is
more dependable than a drive letter. At startup the app connects to it by itself, and asks how to connect only if it
cannot be reached. Until a folder is chosen it asks for one, and it never uses this computer's own disk without your say-so.

### Away from home with Tailscale (recommended)
Install [Tailscale](https://tailscale.com) on the computer and on the NAS and sign in to the same account on both. The same
NAS folder then works anywhere, and nothing in Settings has to change. When the connection drops during an import, the app
keeps trying to save each file for about four minutes. If the import still stops, import the same file again: it
continues, and nothing is saved twice.

### UGREENlink (backup)
Enter your UGREENlink address (for example `https://ug.link/yourid`), the NAS username and the folder on the NAS. The
password and one-time code are asked each session and never stored. This uses UGREEN's unofficial web file-manager API
through the relay. It is slower, can break with a firmware update, and needs an account allowed to use the UGOS web UI.

## Desktop window
The Windows app opens in its own native window with file and folder pickers. Run `emailarchive --browser` to
use a browser tab instead (this is also the automatic fallback if the window cannot be created).

## Install on Windows
Download `EmailArchiveSetup-<version>.exe` from the Releases page and run it (no administrator rights needed).
Uninstalling keeps your index and settings.

## Known limits (v1.5.2)
- A backup is made from the NAS folder, not through UGREENlink. There is no one-click restore; the steps are under Backup.
- Mailing-address detection is US-format only. Addresses in bodies are exported as separate entries, not attached to a person.
- Password-protected PSTs, multi-location storage, EML/MBOX export and moving the whole archive root are not included yet.
- RTF formatting is converted to text, not rendered.
- PSTs imported with 0.1.0 have no recorded hash; re-import them once (no duplicate messages result) so they can be recognized.

## Development
Releases and the Docker image use Python 3.14. Python 3.13 no longer gets Windows builds, so its security fixes would not reach the installer.
`constraints.txt` fixes the version of every package in the builds. To update: `uv pip compile --universal --python-version 3.14 --upgrade --no-emit-package pip requirements-dev.txt packaging/requirements-build.txt -o constraints.txt`.
```
pip install -r requirements-dev.txt
python -m pytest -q
```
Test PSTs are public fixtures (see `tests/fixtures/NOTICE.md`).

## License
MIT. PST files are read with [libpff](https://github.com/libyal/libpff) by Joachim Metz (LGPL-3.0-or-later). The Windows installer contains a modified build; the changes are in `packaging/libpff/build.py`, which rebuilds it from the original source.
