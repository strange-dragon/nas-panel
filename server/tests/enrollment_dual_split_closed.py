"""Review-only split fences for the exact existing dual policy.

No runtime issuer, control commands, migration, users, token, file write or CLI.
The old policy remains the sole accepted input; the returned *candidate*
profile is deliberately rejected by every installed artifact/lease driver.
Even if every example map value is open, managed paths hit an unconditional
review-only fence. Do not install this config as a production release.
"""
from app import enrollment_dual as dual, enrollment_host as h, enrollment_runtime as rt

PROFILE="dual_split_review_closed_v1"


def _replace_once(raw,needle,addition):
    h.check(raw.count(needle)==1,"split_renderer_contract_changed")
    return raw.replace(needle,needle+addition,1)


def _gate(name,key):
    # Literal keys only, derived from already reviewed exact two app IDs.
    # Missing/invalid map entries always fail closed.
    return f"    acl {name} str({key}),map({rt.MAP},closed) -m str open\n"


def _deny(marker,reason,condition):
    return (f"    http-request return status 503 hdr Cache-Control no-store hdr X-Nasp-Generation {marker}"
            f" hdr X-Nasp-Split-Review {reason} if {condition}\n")


def _public_fences(p,marker):
    dual.validate(p)
    text=_gate("nasp_split_shared","split_shared")
    text+=_deny(marker,"shared_closed","nasp_managed !nasp_split_shared")
    text+=_deny(marker,"shared_closed","nasp_panel nasp_bridge !nasp_split_shared")
    for i,c in enumerate(p["candidates"]):
        sid=h.match(c["service_id"],h.HEX);host=h.origin(c["public_url"])
        target=f"nasp_split_app_{i}";local=target+"_open";launch=target+"_panel_path"
        text+=f"    acl {target} hdr(host) -i {host} {host}:443\n"
        text+=f"    acl {launch} path -m str /bridge-launch/{sid} /api/browser-bridge/status/{sid}\n"
        text+=_gate(local,"split_app_"+sid)
        text+=_deny(marker,"app_closed",f"{target} !{local}")
        text+=_deny(marker,"app_closed",f"nasp_panel {launch} !{local}")
    # Generic broker POST paths carry their target in a body, not the exact
    # path; they cannot derive authorization from these host/path gates.
    # This candidate never lets any bridge path or public app through.
    text+=_deny(marker,"review_only","nasp_managed")
    text+=_deny(marker,"review_only","nasp_panel nasp_bridge")
    return text


def _private_fences(marker):
    # A private relay can be separately reviewed even when a public app
    # is retired. Its own gate is not inferred from public release state.
    return (_gate("nasp_split_private_shared","split_shared")+
            _gate("nasp_split_private_open","split_native")+
            _deny(marker,"shared_closed","!nasp_split_private_shared")+
            _deny(marker,"private_closed","!nasp_split_private_open")+
            "    http-request return status 503 hdr Cache-Control no-store hdr X-Nasp-Generation "+marker+
            " hdr X-Nasp-Split-Review review_only\n")


def render(plan,p,idp_base,*,runtime_inputs):
    original=dual.render_closed(plan,p,idp_base,runtime_inputs=runtime_inputs)
    source=h.digest([PROFILE,original["source_sha256"]])
    private=h.native_transport(p["candidates"][0]) is not None
    keys=["release","split_shared",*["split_app_"+c["service_id"] for c in p["candidates"]]]
    if private:keys.append("split_native")
    result={"profile":PROFILE,"source_sha256":source,"installable":False,"production_enable":False,
            "closed.map":"".join(k+" closed\n" for k in keys).encode(),
            "configuration.json":original["configuration.json"]}
    # Insert before old release ACLs (which are deliberately retained) and
    # before any header/auth/route forwarding; never rewrite a route target.
    public_anchor="    http-request deny unless nasp_canonical !nasp_ambiguous\n"
    for kind in ("hold","target"):
        old=original[kind+"_marker"];marker="nasp-"+h.digest([source,kind])
        cfg=original[kind+".cfg"].decode().replace(old,marker)
        cfg=_replace_once(cfg,public_anchor,_public_fences(p,marker))
        if private:
            prefix,sep,tail=cfg.partition("frontend "+rt.RELAY_FRONTEND+"\n")
            h.check(sep and cfg.count(sep)==1,"split_private_frontend_missing")
            # Existing source/host/method and header checks stay in front
            # of the new never-forward fence. No special probe exception
            # can reach the native backend during this closed review.
            rule="    http-request del-header X-Real-IP\n"
            tail=_replace_once(tail,rule,_private_fences(marker))
            cfg=prefix+sep+tail
        result[kind+"_marker"]=marker;result[kind+".cfg"]=cfg.encode()
    return result
