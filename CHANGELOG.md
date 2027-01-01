# Changelog

## 1.5.2

### Security
- The app answers only to its own address (127.0.0.1 or localhost). Before, a web page opened while the app was running could have used DNS rebinding to read the archive.
- Requests started by other web pages are refused. One could have made the folder picker open a network location of its choice.
- On a server (Docker/NAS), set `EMAILARCHIVE_ALLOWED_HOSTS` to the names or addresses you open it with. Others are refused.

### Changed
- Every build uses the package versions listed in `constraints.txt`. The test workflow can only read the repository.

## 1.5.1

### Fixed
- A drive entered right after opening the Backup tab stays in the box. A late answer with the saved drive could replace it, or empty the box.

## 1.5.0

### Added
- Backup tab: copies all archive files, the search index and the settings to a drive. Every copy is compared with its original. Later backups copy only what is new or changed, and a backup that was stopped or interrupted continues where it was.
- Files that were deleted or changed in the archive stay in the backup until you use Clean up, which asks first and looks up every file in the archive once more.
- Check backup reads everything on the drive again and finds damaged or missing files. The next backup replaces them.
- Open a backup searches and reads the copy directly from the drive, without the NAS. Nothing in it can be changed.
- A warning when BitLocker is off on the backup drive, or when the app cannot tell.
- A backup also reports archive files that are missing or are not what was imported.

### Fixed
- When the connection to the NAS is lost while something is being deleted, the deletion stops and the search index keeps the item. Windows reports a lost connection much like a missing file, and the app took it for one.

### Changed
- Deleting many files from a NAS takes fewer requests.
- Files cannot be renamed, moved or deleted, and imports cannot start, while a backup is running.

## 1.4.3

### Fixed
- Settings are kept after Save. With a large archive, an answer requested before Save could arrive afterwards and put the old values back into the boxes; saving again then stored them. Settings are now read on their own, at once, and text that is being entered is never replaced.
- One wrong value no longer prevents the others from being saved. The reason is shown next to the box, and what was entered stays there.

### Changed
- Away from home the NAS folder works as it does at home when Tailscale is connected, and this is now the recommended way. UGREENlink stays as a backup, and also accepts the address shown in the browser after signing in, such as `https://yourid.us3.ug.link/`.
- When the connection to the NAS drops during an import, the app keeps trying to save each file for about four minutes before the import stops.
- Folders in which Outlook keeps empty records of its own ("GroupsMetadata", "MeContact", "Freebusy Data" and "MSNConStream") are added once to the list of folders to leave out.

### Removed
- WebDAV access.

## 1.4.2

### Fixed
- Names and addresses of recipients in Outlook files from before 2003 are read correctly. They were saved as unreadable characters. Import such a file again to correct the emails that are already in the archive; nothing is saved twice.

## 1.4.1

### Changed
- An email without a message ID, such as most sent emails, is recognized when another file has the same one: same subject, sender and time, and nearly the same text. When the time has no seconds, the first words and the recipients must be the same as well, so that a reply and a forward sent within a minute are both kept. Chats, and emails within one file, count as the same only when their text is identical. Anything the new copy has in addition is added to the saved email.
- Shared folders of an offline mailbox (`.ost`), such as other people's calendars and team sites, are not imported.
- A calendar entry without a date is imported only when it has a file that is not in the archive yet. It gets the date it was created, shown as approximate.
- People in Outlook's autocomplete list (the "Recipient Cache" folder) become contacts only when there is more than a name and an address.
- "Dell Calendar" is added once to the list of folders to leave out. The list is in Settings.

## 1.4.0

### Added
- Import of Outlook `.msg` files: a single file, or a folder with everything in its subfolders as one import. Folder names are kept. Formatting, attachments, attached emails and pasted objects are saved as they are from a `.pst` file.
- Import of offline Outlook mailboxes (`.ost` files), in the same way as `.pst` files.
- An email in a `.msg` file that is already in the archive is recognized by its message ID, or by its subject, time, sender and text when it has none.
- An email without any date gets the date of its file, shown as approximate.
- Non-delivery reports and mailbox-full notices among `.msg` files are left out, and counted.

### Fixed
- Signed emails for which Outlook shows only the first 255 characters are saved with their full text.

## 1.3.1

### Added
- Emails that were deleted from the archive on purpose are remembered: importing a file again does not bring them back. Settings shows how many there are and has a button to allow them again.

### Changed
- Outlook's synchronization logs, its "Modification Resolution" notices and phone (ActiveSync) mailbox logs are never imported.

### Fixed
- Some airlines and shops use one message ID for all their emails. Emails with the same ID and subject that were sent more than a day apart and say something else are now saved separately instead of as one. Import the file again to add the missing ones.
- Mail header text that some senders leave behind the subject no longer makes a second copy of an email.
- The formatting of emails whose page header was never closed is kept.
- An email is not replaced by another copy that only spells out the addresses behind its links, or by one that lacks web addresses the saved one has.
- The Settings page fits small screens when the path of the search index is long.

## 1.3.0

### Added
- Sticky notes, chats and journal entries have their own categories: choose what to show on the Search tab.
- Pictures and documents that were pasted into an email as embedded objects are saved as normal files, next to the original object.
- The text and files of digitally signed emails are shown and can be searched. The signed original is kept. Encrypted emails say that they are encrypted.
- Sound of Outlook voice notes is saved as a WAV file.
- Files that an email linked to on OneDrive or SharePoint are listed with their link. Earlier versions reported them as damaged attachments.
- Update archive: a one-time button that adds categories, pictures and signed text to what is already saved. It can be stopped and continued.

### Changed
- When another copy of a saved email has files, attached emails, links or text that the saved one lacks, they are added to it. Files imported by an earlier version can be imported again for this without choosing "import again".
- Meetings of a series have the same message ID in Outlook. They are now told apart by their subject, so each one is saved with its own agenda and files.
- Failed, stopped and interrupted imports disappear from the list once the same file has been imported completely.
- Outlook free/busy data is never imported, and the System Access folder is on the list of folders to leave out.
- An import waits when the index is in use instead of failing, and opening the app no longer writes to the index.

## 1.2.1

### Security
- The Windows app and the Docker image now include Python 3.14 instead of 3.13. Python 3.13 no longer gets Windows builds, so its latest security fixes could not reach the app.
- Upgrading removes the library files of the earlier version, so the old Python is not left behind. Your index, settings and archive are not touched.

### Build
- The Windows build checks the packages it includes for known vulnerabilities, and tests an upgrade from 1.2.0 with saved emails and contacts. The Docker image is built on every change.
- Updated the GitHub Actions and pinned them to exact versions.
- Test installers built by GitHub are uploaded only on manual runs, kept for 1 day at most, and deleted when a newer one replaces them or a release is published. Release downloads are unchanged.

## 1.2.0

### Added
- Address book with full contact details from Outlook: every phone number, email, address, company, birthday, note, category and photo, and contact groups with their members. The same person found in several files becomes one contact that keeps every different value. Contacts are saved in the archive as vCards and can be searched, read, deleted and exported (CSV, vCard, JSON).
- Emails attached to other emails are saved in full, with their own attachments, and can be searched. Links lead from each email to the ones attached to it and back.
- Outlook folders to leave out of every import (Settings). RSS Feeds and MSNBC News are on the list from the start. A button removes what is already in the archive from these folders.
- Damaged items: the readable parts are saved, and each file's list of damaged items is shown on the Import tab.

### Changed
- Contacts are no longer listed among the emails. RSS items are never imported.
- Files imported by an earlier version are marked "import again": importing them once more adds contact details and attached emails without duplicating anything.
- The app uses a build of libpff with small additions, see `packaging/libpff/build.py`.

## 1.1.1

### Fixed
- On Windows, saving several files at once into a new folder could stop an import with "Path escapes the archive store". This was found by the build tests, so 1.1.0 has no installer.

## 1.1.0

### Added
- Import saves files to the NAS in groups, up to 8 at a time, without using space on this computer. A group is added to the index only when all its files are saved. WebDAV and UGREENlink locations still save one file at a time.
- Stop import button. Importing the same file again continues where it stopped.

### Changed
- The time left is based on emails actually being saved, so going past emails already in the archive no longer distorts it.
- A brief network problem no longer ends an import: each file is tried three times.
- An import that was cut off is listed as "interrupted" instead of "running" after the next start.

## 1.0.1

### Fixed
- Importing became very slow once the archive held tens of thousands of emails: the whole search table was read for every new email. It no longer is.
- Attachments that share a name (such as image001.png) are compared using the index instead of being read back from the NAS one by one.

## 1.0.0

### Changed
- Import also skips tasks that have no attachment. Tasks with an attachment, and task requests received as email, are still imported.
- `tools/remove_calendar_entries.py` is now `tools/remove_calendar_and_tasks.py` and removes both.

## 0.9.0

### Changed
- Import skips calendar entries that have no attachment, and shows how many were skipped. Entries with an attachment, and meeting invitations received as email, are still imported.
- Changed dates of a recurring meeting are no longer listed as "attached emails" of a calendar entry.

### Added
- `tools/remove_calendar_entries.py` removes calendar entries imported by earlier versions, using the original .pst to tell which ones have attachments. It only reports unless run with `--apply`.

## 0.8.0

### Added
- Search results and the Files tab list the attachments of each email by name. Click a name to open it. No re-import is needed.
- Search: find emails by part of an attachment name. The Files tab filter also matches attachment names.
- An email, calendar entry or task with no text now says so in the reader instead of showing a blank page.

### Changed
- Opening a saved email from the Files tab is faster: file paths are now indexed. The first start after the upgrade can take a little longer while this is set up.

## 0.7.2

### Fixed
- Files tab: opening a large folder on a NAS took minutes, because each file was looked up separately. The folder is now read in one pass.
- Files tab: clicking a file did nothing. Attachments now open in their Windows program; saved emails and technical records show the email.
- Files tab: the way back up scrolled out of view. An Up button and a clickable path now stay on screen and work while a folder loads.
- Reader: attachment names looked clickable but were plain text, and the Open buttons sat below the message. The attachments are now listed above the message, and clicking a name opens it.

### Added
- Files tab: filter by name. Long folders show 200 files at a time.
- Copies made to open attachments are cleared each time the app starts.

## 0.7.1

### Fixed
- The app did not connect to the archive location at startup: a script error stopped the check silently. It now connects to the home location (such as a NAS share) when it opens, and asks only when that fails.
- Saving a new archive location in Settings now takes effect at once. Before, files kept going to the old location.
- The notice about re-importing after the 0.7.0 index reset never appeared, for the same reason.

### Changed
- Archive files are no longer put on this computer's own disk by default. The app asks for a location first.
- The archive location cannot be changed while an import is running.
- The desktop window no longer offers "Upload and import", which copied the whole .pst to this computer first. Use Browse, which reads it in place.

## 0.7.0

### Added
- The original HTML formatting of each email is kept (sanitised: scripts, frames, forms and remote images removed; inline images embedded) and shown in the reader in a sandboxed frame. The saved readable copy is now an HTML page instead of text.
- Attachments in the reader have Open (default Windows program) and Save as. Programs, scripts, HTML and macro documents are refused by Open.
- Network... button beside every path box: an in-app folder and .pst browser that accepts network paths.
- Files > Remove old-format message files (deletes only files whose message exists in the new format; asks first).

### Changed
- The search index from 0.6.x and earlier is replaced on first start (kept as a backup file). Import the PST files again.
- Removed the 0.6.0 "make older files readable" step; older records contain no original HTML.
- Repair prefers the newest layout when the same message exists twice.

### Fixed
- Browse NAS folders (UGREENlink) now shows a clear message when you are not signed in instead of silently doing nothing.

## 0.6.0

### Added
- Ingest progress: a progress bar with file-check, counting and import steps, messages done of total, new/duplicate/attachment counts, current folder and time remaining. The page responds the moment Ingest is clicked.
- Readable message files: each email is saved as a text file named by date and subject.
- "Make older archive files readable" converts archives made by earlier versions.

### Changed
- Technical message records moved from `messages/` to `_data/`. Verify checks the readable files too; Repair reads both layouts.
- Attachments without a file extension get one based on their content.
- Attached emails are listed in the message file rather than saved as unopenable files.

## 0.5.4

### Changed
- CI now opens the real window and confirms the Browse functions reach the page. `EMAILARCHIVE_DEBUG_PORT` (off by default, used only by that test) opens the window's local debugging port.

## 0.5.3

### Fixed
- The Browse buttons did nothing. The file-dialog helper exposed the window object to the page, which blocked its functions. Only the two pickers are exposed now, and a failed dialog shows a message instead of failing silently.

## 0.5.2

### Fixed
- Installing or uninstalling while Email Archive was open failed with "DeleteFile failed; code 5. Access is denied". The installer and uninstaller now close the app first. CI now tests upgrading and uninstalling with the app open.

## 0.5.1

### Fixed
- Server start test failed on Windows because it dropped required system variables. Test only; no change to the app.

## 0.5.0

### Added
- Native desktop window. The app now opens in its own window (no browser or address bar) using the system Edge WebView2 control. Same screens and features as before.
- Browse buttons that open the normal Windows file and folder dialogs for the PST path, the file check and the archive location.
- `--browser` starts in the browser instead; `--no-browser` runs the server only. If a native window cannot be created, the app falls back to the browser and records the reason in `error.log` in the settings folder.
- CI now confirms a real window opens (title and window handle) after install.

### Notes
- Needs the Microsoft Edge WebView2 runtime, which is built into Windows 11 and current Windows 10.

## 0.4.0

### Added
- WebDAV storage over HTTPS for use on your VPN. It is a standard protocol the NAS documents, so it replaces the unofficial UGREENlink method. Set the address, username and folder in Settings; the password is asked each session and never saved. Files upload under a temporary name and are moved into place.
- Option for a NAS with a self-signed certificate (certificate checking is then off; use only on your own VPN).
- Tested against a real WebDAV server implementation (WsgiDAV), including wrong password, overwrite, move, delete, verify and a full import.

### Planned
- Remove the UGREENlink method once WebDAV is confirmed on the real NAS.

## 0.3.2

### Fixed
- Windows entry point used a relative import, so the installed app could not start. The 0.3.1 fix did not include the change. Verified by the installer smoke test in CI.

## 0.3.1

### Fixed
- The installed Windows app failed to start (relative import in the frozen entry point). Found by the new installer smoke test; every earlier installer build was affected.
- A crash in the windowed build now writes `error.log` in the settings folder.

## 0.3.0

### Added
- Windows installer (Inno Setup, per-user, no admin needed). CI builds it, then silently installs, launches, repairs over the install and uninstalls it, checking that your data is kept.
- Two archive locations: home (a folder, drive or SMB path) and away (your NAS through its UGREENlink address). On startup the app asks whether you are on your home network. If the chosen location cannot be reached it warns and asks again. "Search only" works without any file location.
- Away mode signs in to UGOS with the username stored in settings plus a password and one-time code asked every session. Neither is ever written to disk.
- Message reading and search come from the local index, so they work while the NAS is unreachable.
- Browse of NAS shared folders to choose the archive folder.

### Changed
- Storage now sits behind a backend layer (local folder or UGOS web API). Verify refreshes folder listings so it never trusts a cache.
- Windowed build no longer crashes without a console, and a second launch just opens the running instance.

### Caveats
- Away mode uses UGREEN's undocumented web file-manager API (same one the browser UI uses). A firmware update can break it. It needs an account that can sign in to the UGOS web UI (currently NASADMIN, an administrator). It was tested against a mock built from community documentation, not a real NAS.
- Through the relay, big imports and verifies are slow. Deletes go to the NAS recycle bin. Sessions last about 25 minutes; a keepalive runs and the app asks you to sign in again if the NAS says the session ended.

## 0.2.0 - 2026-12-02
- RTF support: messages whose only body is RTF (including RTF with encapsulated HTML) are converted to searchable text; the original RTF is kept in the stored message record. Parser is dependency-free, nesting- and size-bounded.
- Ingested-file tracking: every import is recorded with name, path, size, SHA-256, date, and message counts. Files are identified by content, so renamed or copied PSTs are recognized and skipped (override with "Import again"). New "Files already ingested" list on the Import tab.
- Pre-check: enter a file or folder of PSTs to see which are already ingested before handing them over.
- Failed imports are recorded as failed and do not block a retry.
- Index upgrades from 0.1.0 automatically. Files imported with 0.1.0 appear in the list but have no hash, so they cannot be matched by content; re-import them once with "Import again" (messages are not duplicated) to record their hash.

## 0.1.0 - 2026-12-02
First release.
- Import messages from .pst files (Unicode and ANSI via libpff), including attachments, with duplicate detection by Message-ID or content hash, within and across files.
- Attachments saved in one folder with original names (collisions get " (2)").
- Searchable index (SQLite FTS5) kept locally; message and attachment files stored in any configurable location, including a NAS or UNC path.
- File management: browse, rename, move, delete (with confirmation), verify (checksums), repair (rebuild index from stored files).
- Address collection without duplicates from headers and message bodies; mailing addresses found in bodies; export to CSV, JSON and vCard in the Address Book app's schema.
- Writing-reference export of the user's own messages with quoted text removed.
- Web UI; Windows installer build (PyInstaller + Inno Setup); Docker image for NAS hosting with token authentication.
