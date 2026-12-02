# Changelog

## 0.1.0 - 2026-12-02
First release.
- Import messages from .pst files (Unicode and ANSI via libpff), including attachments, with duplicate detection by Message-ID or content hash, within and across files.
- Attachments saved in one folder with original names (collisions get " (2)").
- Searchable index (SQLite FTS5) kept locally; message and attachment files stored in any configurable location, including a NAS or UNC path.
- File management: browse, rename, move, delete (with confirmation), verify (checksums), repair (rebuild index from stored files).
- Address collection without duplicates from headers and message bodies; mailing addresses found in bodies; export to CSV, JSON and vCard in the Address Book app's schema.
- Writing-reference export of the user's own messages with quoted text removed.
- Web UI; Windows installer build (PyInstaller + Inno Setup); Docker image for NAS hosting with token authentication.
