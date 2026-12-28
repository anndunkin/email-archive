"""What an item is: an email, or one of the other things Outlook keeps next to emails."""

LABELS = {"email": "email", "note": "sticky note", "chat": "chat", "journal": "journal entry"}
_CLASSES = (("IPM.STICKYNOTE.", "note"), ("IPM.ACTIVITY.", "journal"), ("IPM.NOTE.MICROSOFT.CONVERSATION.", "chat"),
            ("IPM.NOTE.MICROSOFT.IM.", "chat"), ("IPM.SKYPETEAMS.", "chat"), ("IPM.NOTE.MICROSOFT.CHAT.", "chat"))


def kind_of(message_class: str) -> str:
    cls = (message_class or "").upper() + "."
    return next((kind for start, kind in _CLASSES if cls.startswith(start)), "email")
