"""Errors that are safe - and useful - to show a chat member verbatim.

This used to live inside ``helpers/catalog.py``. The music catalogue was
removed when playback moved to a single downloader API, but the exception is
still the contract between every helper and the plugins that render its text,
so it lives on its own with no dependencies.
"""


class MusicError(Exception):
    """An actionable music-provider failure safe to show in chat."""


class DownloadError(MusicError):
    """A transient download failure that can be retried."""
