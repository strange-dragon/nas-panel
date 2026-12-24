"""Allowlisted controls for webMusic's native authority v2 (not MCP)."""
TRANSPORT = {"play", "pause", "prev", "next", "setVolume", "seekTo"}
PARAM = {"playQueueAt": "index", "setShuffle": "enabled", "setVolume": "volumePercent", "seekTo": "positionMs"}
MAX_MS = 2**31 - 1


def uint(x, maximum):
    return type(x) is int and 0 <= x <= maximum


def projection(raw, state):
    snap = raw["session"]["snapshot"]
    current = snap["tracks"][state.current]
    playing, volume = snap.get("playing"), snap.get("volumePercent")
    position, duration = snap.get("positionMs"), current.get("duration")
    # Unknown/short snapshots must not present fabricated status or controls.
    if type(playing) is not bool:
        return {}
    out = {"desiredPlaying": playing}
    if uint(volume, 100):
        out["volumePercent"] = volume
    if uint(duration, MAX_MS) and duration and uint(position, duration):
        out.update(positionMs=position, durationMs=duration)
    return out


def available(action, payload, view):
    if not view:
        return False
    if action == "seekTo":
        return "durationMs" in view and uint(payload["positionMs"], view["durationMs"])
    if action == "setVolume":
        return "volumePercent" in view
    return action in TRANSPORT


def confirms(action, payload, state, after, before_raw, raw):
    snap = raw["session"]["snapshot"]
    old = before_raw["session"]["snapshot"]["tracks"]
    # Next/prev are interpreted by the upstream reducer: end/restart/repeat/station
    # outcomes remain upstream decisions. Accept only an identity from the old
    # queue at a valid neighbour (including next wrapping to zero).
    permitted = {state.current}
    if action == "next":
        permitted.update({0 if state.current == state.count-1 else state.current+1})
    elif action == "prev" and state.current:
        permitted.add(state.current-1)
    if after.current not in permitted:
        return False
    item = old[after.current]
    if not isinstance(item,dict) or [item.get("source"),item.get("id")] != after.current_id:
        return False
    if action in {"play","pause"}:
        return snap.get("playing") is (action == "play")
    key = PARAM.get(action)
    if key:
        return uint(snap.get(key), MAX_MS) and snap[key] == payload[key]
    return True
