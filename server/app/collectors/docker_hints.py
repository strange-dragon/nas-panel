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
    if explicit and (labels.get("nas-panel.adapter") != product[0]
                     or str(labels.get("nas-panel.port")) != str(product[1])):
        return None
    family = {4: set(), 6: set()}
    found = False
    for p in row["Ports"]:
        if not isinstance(p, dict) or p.get("Type") != "tcp" or p.get("PrivatePort") != product[1]:
            continue
        host = p.get("PublicPort")
        if type(host) is not int or not 1 <= host <= 65535:
            continue
        found = True
        bind = p.get("IP")
        if bind in ("::", "0.0.0.0"):
            family[6 if bind == "::" else 4].add(host)
    if not found:
        return None
    def unique(ports):
        if explicit and labels.get("nas-panel.base_url"):
            return None  # The address is private. Ask the admin to enter it at review.
        return next(iter(ports)) if len(ports) == 1 else None
    return {"adapter": product[0], "ipv4": unique(family[4]), "ipv6": unique(family[6]),
            "hostname": unique(family[4] | family[6])}


def valid_hint(hint, ports):
    if hint is None:
        return True
    if not isinstance(hint, dict) or set(hint) != {"adapter", "ipv4", "ipv6", "hostname"}:
        return False
    adapter = hint["adapter"]
    if not isinstance(adapter, str) or adapter not in PORTS:
        return False
    matching = [p for p in ports if p["container_port"] == PORTS[adapter]]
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
