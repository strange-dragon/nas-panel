"""Experimental opt-in composition for reviewed per-instance browser bridges.

Off by default. It has no proxy apply/reload side effects. Production deployment
requires the existing secure proxy and native flow to pass acceptance first.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from types import MappingProxyType
from collections.abc import Mapping

from .. import config
from .bridge_lease import ActiveLease, login_revision

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Activation:
    secret: str = field(repr=False)
    networks: tuple[str, ...]
    services: Mapping[str, int]
    qbit_versions: Mapping[str,str] = field(default_factory=lambda: MappingProxyType({}))
    lease: ActiveLease | None = None


def read_activation(env: Mapping[str, str]) -> Activation | None:
    if env.get("NASP_BRIDGE_ENABLED") != "1":
        return None
    try:
        import ipaddress
        secret = env.get("NASP_BRIDGE_GATEWAY_SECRET", "")
        if len(secret) < 32 or len(secret) > 256 or not secret.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in secret):
            raise ValueError
        networks = tuple(x.strip() for x in env.get("NASP_BRIDGE_TRUSTED_PEERS", "").split(",") if x.strip())
        # Exact peer identities, not an entire shared LAN.
        if not networks or len(networks) > 8 or any(ipaddress.ip_network(n, strict=True).prefixlen != ipaddress.ip_network(n).max_prefixlen for n in networks):
            raise ValueError
        if not config.PANEL_PUBLIC_ORIGIN.startswith("https://") or not config.SESSION_COOKIE_SECURE:
            raise ValueError
        if "NASP_BRIDGE_ACTIVE_DEPLOYMENT" in env:
            # Mutually exclusive. A broken or absent file never enables static grants.
            if "NASP_BRIDGE_REVIEWED_REVISIONS" in env or "NASP_BRIDGE_QBIT_VERSIONS" in env:
                raise ValueError
            legacy=env.get("NASP_BRIDGE_ACTIVE_LEGACY_V1")
            if legacy not in (None,"1"):
                raise ValueError
            return Activation(secret, networks, MappingProxyType({}),
                              lease=ActiveLease(env["NASP_BRIDGE_ACTIVE_DEPLOYMENT"],schema=1 if legacy else 2))
        if "NASP_BRIDGE_ACTIVE_LEGACY_V1" in env:
            raise ValueError
        raw = env.get("NASP_BRIDGE_REVIEWED_REVISIONS", "")
        if len(raw) > 8192:
            raise ValueError
        def unique(pairs):
            result={}
            for key,value in pairs:
                if key in result: raise ValueError
                result[key]=value
            return result
        services = json.loads(raw,object_pairs_hook=unique)
        if (not isinstance(services, dict) or not 1<=len(services)<=128
                or any(not isinstance(k,str) or len(k)!=32 or any(c not in "0123456789abcdef" for c in k)
                       or type(v) is not int or not 0<v<2**53 for k,v in services.items())):
            raise ValueError
        from .browser_session import qbit_stable_version
        versions_raw=env.get("NASP_BRIDGE_QBIT_VERSIONS","{}")
        if len(versions_raw)>8192:
            raise ValueError
        versions=json.loads(versions_raw,object_pairs_hook=unique)
        if not isinstance(versions,dict) or any(k not in services or not qbit_stable_version(v) for k,v in versions.items()):
            raise ValueError
        return Activation(secret,networks,MappingProxyType(services),MappingProxyType(versions))
    except (ValueError,TypeError,OverflowError):
        log.warning("Browser bridge disabled: invalid opt-in configuration")
        return None


ACTIVE = read_activation(os.environ)


def active_status(service: dict) -> str:
    """Deployment observation only; never an approval or a write path."""
    return ACTIVE.lease.inspect(service)[0] if ACTIVE and ACTIVE.lease else "unknown"


def launch_path(service: dict, user: dict) -> str | None:
    if ACTIVE is None or not user.get("id"):
        return None
    from . import store
    if not store.can_access(service,user):
        return None
    if ACTIVE.lease is not None:
        grant=ACTIVE.lease.inspect(service)[1]
        if grant is None or not grant.permits(user):
            return None
    elif not login_revision(service) or ACTIVE.services.get(service.get("id")) != login_revision(service):
        return None
    if service.get("adapter_id")=="qbittorrent" and (user.get("role")!="admin" or
            (ACTIVE.lease is None and service.get("id") not in ACTIVE.qbit_versions)):
        return None
    if service.get("adapter_id") not in {"webmusic","qbittorrent"}:
        return None
    from .bridge_proxy_plan import build_preview
    from .browser_session import BrowserSessionError
    try:
        build_preview(service,config.PANEL_PUBLIC_ORIGIN,authelia_backend="identity",broker_backend="bridge",app_backend="application")
    except BrowserSessionError:
        return None
    return "/bridge-launch/"+service["id"]


def install_router(app, activation: Activation | None = ACTIVE) -> bool:
    if activation is None:
        return False
    from .bridge_http import create_private_bridge_router
    from .bridge_coordinator import BridgeCoordinator
    from .bridge_gateway import BridgeGateway
    gateway=BridgeGateway(coordinator=BridgeCoordinator(qbit_versions=dict(activation.qbit_versions), lease=activation.lease))
    app.include_router(create_private_bridge_router(
        secret=activation.secret,trusted_networks=list(activation.networks),enabled_services=None if activation.lease else dict(activation.services),gateway=gateway))
    return True
