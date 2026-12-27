# Email Archive

Searchable archive for old email held in `.pst` files. Python (FastAPI + SQLite FTS5) with a browser UI. Runs as a Windows desktop app or as a Docker service on a NAS. No PHP.

**Current release: v1.1.1**

## How it stores data
- Search index (`index.db`) and settings live locally (`%APPDATA%\EmailArchive`) for speed.
- Each message is saved twice: a readable HTML page showing the email as written (`messages/<year>/<month>/<date time> - <subject> - <id>.html`, opens in any browser; scripts and remote images are removed) and a technical record used for rebuilding the index (`_data/<year>/<id>.json`). Attachments live in `attachments/<original name>` and are linked from the page; a missing extension is added from the file content. Attached emails cannot be extracted and are listed instead.
- Upgrading from 0.6.x or earlier: the search index is replaced (the old one is kept as `index.db.before-0.7`). Import your PST files again to get the original formatting, then use Files > Remove old-format message files.
- Reading: the Search tab shows the message in a sandboxed frame. Attachments have Open (uses the Windows default program; programs, scripts, HTML and macro documents are refused) and Save as.
- Network folders: every path box has a Network... button, an in-app folder browser that accepts `\\nas\share` paths.
- Ingest shows progress: file check, message count, then messages processed, new/duplicate/attachment counts, current folder and time left. Files are saved to the NAS in groups, several at a time. Stop import ends it after the current group; importing the same file again continues it without duplicates.
- The files are the source of truth: Repair rebuilds the whole index from them.

## Features
- Import by path (best for large files on a NAS) or upload. Messages already archived are skipped, even across different PST files.
- Calendar entries and tasks are skipped, unless something is attached to them. Meeting invitations and task requests received as email are kept. To remove those imported before 1.0.0, see `tools/remove_calendar_and_tasks.py`.
- Attachments are saved with their original names in one folder; name clashes with different content become `name (2).ext`.
- Ingested-file list and pre-check: every PST is recorded by content hash (SHA-256), so a renamed or copied file is recognized. Check a file or whole folder before giving it to the archive; ingesting a known file is skipped unless you choose to import it again.
- RTF bodies (including RTF with embedded HTML) are converted to text; the original RTF is kept in the message record.
- Search by text, sender, date range, attachments, or part of an attachment name. Results list each email's attachments by name; click a name to open it.
- Files tab: browse the store, see the attachment names under each saved email, filter by file or attachment name, click a file to open it, rename, move, delete (confirmation required), verify checksums, repair the index.
- Address book tab: every email address from headers and bodies, plus US mailing addresses found in bodies, deduplicated. Export CSV/JSON using the field names of the [Address Book app](https://github.com/anndunkin/address-book) (no mapping needed) or vCard 3.0.
- Writing reference: download the text of messages sent from your addresses (set them in Settings), quoted replies removed.

## Run
```
pip install -r requirements.txt
python -m emailarchive            # http://127.0.0.1:8765
```
NAS / Docker: `EMAILARCHIVE_TOKEN=<long random value> docker compose up -d` (edit the volume paths in `docker-compose.yml`). The server refuses to listen on a network address without a token. Put it behind HTTPS (reverse proxy) if reachable beyond your LAN.

## Security
Binds to localhost by default; bearer-token auth for network use; mutating requests need a custom header (CSRF); strict CSP, no inline script; all store paths validated against traversal; parameterized SQL and sanitized FTS queries; CSV formula-injection neutralized; destructive actions need confirmation. CI runs tests, `bandit` and `pip-audit`.

## Home and away NAS access (v1.1.1)
Settings hold two locations. Home is a folder, drive or SMB path. Away is your UGREENlink address
(for example `https://ug.link/yourid`), the NAS username, and the folder on the NAS. At startup the app
connects to the home location by itself, and asks how to connect only if it cannot be reached. Until a home location is
chosen it asks for one, and it never uses this computer's own disk without your say-so. A `\\nas\share` path is more
dependable than a drive letter. Away mode asks for your password and one-time code each session and never
stores them. If the chosen location is unreachable, the app warns and asks again.

Away mode uses UGREEN's unofficial web file-manager API through the relay. It is slower, can break with a firmware
update, and needs an account allowed to use the UGOS web UI. WebDAV, below, is the sturdier route.

### WebDAV over your VPN (recommended)
In UGOS: Control Panel, File Service, WebDAV, enable HTTPS (port 5006). Create an account that can reach only the
archive folder. Connect your VPN, then enter `https://<nas address>:5006/`, the username and the folder in Settings.
The password is asked each session. If the NAS uses a self-signed certificate, tick the matching box (certificate
checking is then off, so use it only on your own VPN). The UGREENlink method is deprecated and will be removed.

## Desktop window
The Windows app opens in its own native window with file and folder pickers. Run `emailarchive --browser` to
use a browser tab instead (this is also the automatic fallback if the window cannot be created).

## Install on Windows
Download `EmailArchiveSetup-<version>.exe` from the Releases page and run it (no administrator rights needed).
Uninstalling keeps your index and settings.

## Known limits (v1.1.1)
- Mailing-address detection is US-format only. Addresses in bodies are exported as separate entries, not attached to a person.
- Password-protected PSTs, multi-location storage, EML/MBOX export and moving the whole archive root are not included yet.
- RTF formatting is converted to text, not rendered.
- PSTs imported with 0.1.0 have no recorded hash; re-import them once (no duplicate messages result) so they can be recognized.

## Development
```
pip install -r requirements-dev.txt
python -m pytest -q
```
Test PSTs are public fixtures (see `tests/fixtures/NOTICE.md`).

## License
MIT
