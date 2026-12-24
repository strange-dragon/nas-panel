"""A scoped grant has one native credential; legacy grants keep their original privileges."""
TOKEN_KEYS = ("native_token", "native_library_token", "native_local_favorite_token", "native_plugin_token", "native_scoped_token")
PRIVATE_KEYS = (*TOKEN_KEYS, "native_scopes")
SCOPE_NAMES = {"transport", "library", "favorite", "plugin"}


def scopes(value):
    if not isinstance(value, str) or len(value) > 48:
        return frozenset()
    parts = value.split(",")
    if len(set(parts)) != len(parts) or any(part not in SCOPE_NAMES for part in parts):
        return frozenset()
    if "favorite" in parts and "library" not in parts:
        return frozenset()
    return frozenset(parts)


def access(values):
    """Resolve one encrypted slot once; never combine native credentials or principals."""
    keys = [k for k in TOKEN_KEYS if k in values]
    if len(keys) != 1:
        return None, frozenset()
    key = keys[0]
    if key == "native_scoped_token":
        grants = scopes(values.get("native_scopes"))
        if not grants:
            return None, frozenset()
    else:
        if "native_scopes" in values:
            return None, frozenset()
        grants = {"native_token": (), "native_library_token": ("library",),
                  "native_local_favorite_token": ("library","favorite"),
                  "native_plugin_token": ("plugin",)}[key]
    return values[key], frozenset(grants)
