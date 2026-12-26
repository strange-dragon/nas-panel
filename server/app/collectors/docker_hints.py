"""Exact, local Docker image and published-port signatures. No I/O or third-party imports."""
import hashlib
import ipaddress
import json
import re

# Keys are canonical repository names, not substrings or user-supplied container names.
IMAGES = {
    "jellyfin/jellyfin": ("jellyfin", 8096),
    "linuxserver/jellyfin": ("jellyfin", 8096),
    "lscr.io/linuxserver/jellyfin": ("jellyfin", 8096),
    "linuxserver/qbittorrent": ("qbittorrent", 8080),
    "lscr.io/linuxserver/qbittorrent": ("qbittorrent", 8080),
    "ghcr.io/strange-dragon/webmusic": ("webmusic", 7654),
    # RPC port only; do not treat AriaNg (web) or BitTorrent as the API.
    "superng6/aria2": ("aria2", 6800),
    "ghcr.io/superng6/aria2": ("aria2", 6800),
    "p3terx/aria2-pro": ("aria2", 6800),
    "ghcr.io/strange-dragon/dockcg": ("dockcg", 5001),
    # Upstream Compose builds locally; verify its OCI source label below.
    "metax-backend": ("metax", 18080),
}
PORTS = dict(IMAGES.values())


def confirmation_id(project, service, name, base, hint):
    identity = json.dumps([project, service, name, hint["adapter"], base, hint], sort_keys=True)
    return "hint-" + hashlib.sha256(identity.encode()).hexdigest()[:32]


def infer_hint(row):
    """Return only an adapter enum and unambiguous wildcard host ports."""
    if not isinstance(row, dict) or row.get("State") != "running":
        return None
    labels = row.get("Labels") or {}
    if not isinstance(labels, dict):
        return None
    explicit = any(str(k).startswith("nas-panel.") for k in labels)
    if explicit and str(labels.get("nas-panel.enable", "")).lower() not in {"true", "1", "yes"}:
        return None
    image = row.get("Image")
    if not isinstance(image, str) or len(image) > 300:
        return None
    match = re.fullmatch(r"([a-z0-9./_-]+)(?::[\w.-]{1,128})?(?:@sha256:[0-9a-f]{64})?", image, re.ASCII)
    if not match:
        return None
    repo = match[1]
    if repo.startswith("docker.io/") and repo.count("/") == 2:
        repo = repo[len("docker.io/"):]
    if repo == "metax-backend" and labels.get("org.opencontainers.image.source") != "https://github.com/strange-dragon/metaX":
        return None
    product = IMAGES.get(repo)
    if not product or not isinstance(row.get("Ports"), list):
        return None
    # Read-only inventory may carry a validated enum and mapped ports only.
    # Do not copy arbitrary label data (in particular URLs) into the snapshot.
    extra = {}
    app_port = product[1]
    if explicit:
        declared = str(labels.get("nas-panel.port", ""))
        if (labels.get("nas-panel.adapter") != product[0] or not re.fullmatch(r"[1-9][0-9]{0,4}", declared)
                or not 1 <= int(declared) <= 65535):
            return None
        app_port = int(declared)
        if app_port != product[1]:
            extra["declared_port"] = app_port
        if "nas-panel.service-id" in labels:
            label = labels["nas-panel.service-id"]
            if isinstance(label, str) and re.fullmatch(r"[0-9a-fA-F]{32}", label.strip()):
                extra["service_id_digest"] = hashlib.sha256(label.strip().lower().encode()).hexdigest()
            else:
                extra["service_id_invalid"] = True
    family = {4: set(), 6: set()}
    found = False
    for p in row["Ports"]:
        if not isinstance(p, dict) or p.get("Type") != "tcp" or p.get("PrivatePort") != app_port:
            continue
        host = p.get("PublicPort")
        if type(host) is not int or not 1 <= host <= 65535:
            continue
        found = True
        bind = p.get("IP")
        if bind in ("::", "0.0.0.0"):
            family[6 if bind == "::" else 4].add(host)
    if not found:
        # qBittorrent's WebUI port is configurable. Image identity identifies
        # the product, not which of its TCP ports serves HTTP (e.g. 6881 is BT).
        if (not explicit and product[0] == "qbittorrent" and any(
                isinstance(p, dict) and p.get("Type") == "tcp" and
                all(type(p.get(k)) is int and 1 <= p[k] <= 65535 for k in ("PrivatePort", "PublicPort"))
                for p in row["Ports"])):
            return {"adapter": product[0], "ipv4": None, "ipv6": None, "hostname": None, "needs_address": True}
        return None
    def unique(ports):
        if explicit and labels.get("nas-panel.base_url"):
            return None  # The address is private. Ask the admin to enter it at review.
        return next(iter(ports)) if len(ports) == 1 else None
    return {**extra, "adapter": product[0], "ipv4": unique(family[4]), "ipv6": unique(family[6]),
            "hostname": unique(family[4] | family[6])}


def valid_hint(hint, ports, *, extended=False):
    if hint is None:
        return True
    base_keys = {"adapter", "ipv4", "ipv6", "hostname"}
    if not isinstance(hint, dict) or not base_keys <= hint.keys():
        return False
    extra = hint.keys() - base_keys
    if extra and (not extended or not extra <= {"needs_address", "service_id_digest", "service_id_invalid", "declared_port"}):
        return False
    adapter = hint["adapter"]
    if not isinstance(adapter, str) or adapter not in PORTS:
        return False
    if "needs_address" in extra:
        return (extra == {"needs_address"} and hint["needs_address"] is True and adapter == "qbittorrent"
                and bool(ports) and all(p["container_port"] != PORTS[adapter] for p in ports)
                and all(hint[k] is None for k in ("ipv4", "ipv6", "hostname")))
    if "service_id_invalid" in extra and (hint["service_id_invalid"] is not True or "service_id_digest" in extra):
        return False
    if "service_id_digest" in extra and (not isinstance(hint["service_id_digest"], str) or
                                           not re.fullmatch(r"[0-9a-f]{64}", hint["service_id_digest"])):
        return False
    app_port = hint.get("declared_port", PORTS[adapter])
    if type(app_port) is not int or not 1 <= app_port <= 65535:
        return False
    matching = [p for p in ports if p["container_port"] == app_port]
    wildcard_ports = {p["host_port"] for p in matching if p["binding"] == "any"}
    return bool(matching) and all(port is None or type(port) is int and port in wildcard_ports
                                  for port in (hint["ipv4"], hint["ipv6"], hint["hostname"]))


def address_port(hint, host):
    try:
        addr = ipaddress.ip_address(host.strip("[]"))
        addr = getattr(addr, "ipv4_mapped", None) or addr
    except ValueError:
        return hint["hostname"]
    return hint["ipv4" if addr.version == 4 else "ipv6"]


def resource_metrics(stats):
    """CPU is a delta across two actual Engine samples; zero is meaningful."""
    if not isinstance(stats, dict):
        return None, None
    cpu = mem = None
    try:
        current = stats.get("cpu_stats") or {}
        previous = stats.get("precpu_stats") or {}
        cur = current["cpu_usage"]["total_usage"]
        pre = previous["cpu_usage"]["total_usage"]
        sys_cur, sys_pre = current["system_cpu_usage"], previous["system_cpu_usage"]
        cores = current.get("online_cpus") or len(current["cpu_usage"].get("percpu_usage") or [])
        if all(type(n) is int for n in (cur,pre,sys_cur,sys_pre,cores)) and 0 <= pre <= cur and 0 < sys_pre < sys_cur and 1 <= cores <= 1024:
            value = (cur-pre)/(sys_cur-sys_pre)*cores*100
            if 0 <= value <= cores*100:
                cpu = round(value,1)
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        pass
    try:
        usage = (stats.get("memory_stats") or {}).get("usage")
        if type(usage) is int and 0 <= usage <= 2**53:
            mem = round(usage / 2**20)
    except (AttributeError, TypeError, OverflowError):
        pass
    return cpu, mem


def display_port(ports, hint):
    """An unambiguous *published TCP* port, preferring the identified application.

    Never confuse a qBit BT mapping with its actual WebUI or guess among
    conflicting bindings. Unknown containers may have one generic mapping.
    This is display metadata, not proof that the port is reachable or HTTP.
    """
    if not isinstance(ports,list):
        return None
    if isinstance(hint,dict) and hint.get("needs_address"):
        return None
    internal = hint.get("declared_port",PORTS.get(hint.get("adapter"))) if isinstance(hint,dict) else None
    candidates = {p["host_port"] for p in ports if isinstance(p,dict)
                  and p.get("protocol")=="tcp" and type(p.get("host_port")) is int
                  and 1<=p["host_port"]<=65535
                  and (internal is None or p.get("container_port")==internal)}
    return next(iter(candidates)) if len(candidates)==1 else None


def stats_batch(container_ids, window, limit=8):
    """Choose one stable bounded group of IDs per sampling window.

    Ordering from Engine changes as containers restart. Sort and deduplicate
    exact IDs first; with a stable eligible set, each consecutive group of
    ceil(n/limit) windows covers it once. No cursor file or daemon needed.
    """
    valid = sorted({cid for cid in container_ids
                    if isinstance(cid,str) and re.fullmatch(r"[a-f0-9]{64}",cid)})
    if not valid or type(window) is not int or type(limit) is not int or not 1<=limit<=8:
        return []
    groups=(len(valid)+limit-1)//limit
    start=(window % groups)*limit
    return valid[start:start+limit]
