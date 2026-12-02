# Changelog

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
