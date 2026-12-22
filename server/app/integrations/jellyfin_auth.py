"""One modern auth channel; no token in URLs or duplicate legacy headers."""
from urllib.parse import quote


def media_headers(token: str) -> dict[str, str]:
    # Jellyfin URL-decodes quoted values, and fills in device metadata from its
    # token record. Do not rename the user's original device or change its version.
    return {"Authorization": f'MediaBrowser Client="NAS Panel", Token="{quote(token, safe="")}"'}
