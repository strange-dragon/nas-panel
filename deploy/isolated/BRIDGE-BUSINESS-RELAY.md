# Disposable original webMusic private TLS relay acceptance

This is an additional manual production-issuer acceptance mode, **not** a
new deployment service or a substitute for the direct-HTTPS and automatic
reconciliation fixtures. Only the guarded GitHub-hosted Linux/amd64 push to
trusted main may execute it. The temporary sandbox uses the exact selected
source and published immutable original webMusic AOT image.

```sh
sudo -n --preserve-env=CI,GITHUB_ACTIONS,RUNNER_ENVIRONMENT,GITHUB_REF,GITHUB_REPOSITORY,GITHUB_EVENT_NAME,GITHUB_SHA,GITHUB_WORKSPACE,RUNNER_OS,RUNNER_ARCH \
  "$RUNNER_TEMP/nasp-biz-venv/bin/python" -B deploy/isolated/run_bridge_business.py \
  --disposable-runner --expected-sha "$GITHUB_SHA" --private-relay
```

Use the option alone for the manual timed-gate lifecycle. Also combine
`--private-relay --auto-reconcile` in a separate fresh run to prove actual typed
create, group-narrowing update, and public retirement with independent private
data admission. Run sequentially
on a fresh disposable runner because production fixed private authority/mount
paths are deliberately exercised; each mode refuses pre-existing objects.
Relay mode additionally exclusively creates the real root-only private cursor
directory `/run/nas-panel-native-admission` as a separate 0700 tmpfs, never
mounted into Panel, and unmounts/removes only its own successfully created path.

The four real business containers are the existing HAProxy, Authelia, Panel,
and the released, **unmodified** original webMusic HTTP AOT. No witness
transport container, native source edit or production extra process is used.
The two private links have exact reviewed addresses: identity (HAProxy,
Authelia, Panel), app management (HAProxy, original webMusic). The native
application alone has the separately reviewed noninternal egress attachment
and default gateway. The original `YPM_HOST` binds only its actual management
address. Panel dials the dedicated HAProxy numeric private HTTPS identity
address and port, not the native HTTP management IP or public app URL. The
private relay leaf uses separate exact IP and DNS SAN identities and the
public origin leaf is distinct. HAProxy validates source/Host/path and
forwards only the reviewed original API to the pinned HTTP listener; business
entry uses the original real broker and IdP. This is an explicitly approved
isolated HTTP final leg, not TLS all the way to the native app.

Fixtures create synthetic accounts using the actual AOT server's native
login/user API. A short-lived local gateway listener and disposable ordinary
egress peer verify a synthetic data path and rejection of WebUI/relay
access from egress. The peer is removed before the production proof checks
the sole reviewed egress endpoint. This does not test public Internet access,
real music plugins, or any user data. No persistent egress test service.

The actual root renderer, transition, production issuer, lease/withdrawal
CLI, and same-worker proof are used unchanged. The fixture independently
checks real CIDs, original native listener, actual native version and
anonymous API, separate CA/IP/DNS handshakes, private source/Host/method/path
refusals, wrong CA/SNI, and no direct Panel-management or app-facing relay
bypass. The private timed gate is initially empty on every actual worker. Exact root
anonymous gateway version/me probes remain available for proof; ordinary Panel
requests (even read-only and synthetic bearer-authenticated) cannot reach native
until actual root private admission. Repeated legitimate real nonroot Panel
HTTPS requests prove neither the private worker TTL nor wall deadline is
refreshed by reads. The fixture lets the actual table naturally expire,
observes HTTP503 and zero application server counter advance; expired renewal
must fail, and only fresh explicit root proof can restore access.
Public withdrawal/retirement preserves independently live and renewed private
admission; ordinary collector access does not create a public browser lease.
The final explicit private withdrawal clears both. Native auth remains required.

The existing real browser business flow then uses three independent MFA/OIDC
profiles, two personal native bindings, original root HTML and native
identity, outsider refusal, logout/isolation, re-entry, real renewal,
withdrawal, fresh epoch and expiry. For this mode, the independent traffic
observation is the exact selected HAProxy worker's **actual application
server counter** (read-only master socket), not a synthetic per-request
marker receipt or the direct-HTTPS TLS-witness database. After original
HTML success each browser visits the same-origin native JSON document to
stop SPA background traffic without modifying cookies. Negative observation
requires the actual application counter stay unchanged over a quiet window;
positive requires real native status/identity and server counter advance.
It does not imply exact marker-correlated upstream logging. Before any public admission, an actual
extra unreviewed app-link peer must refuse root private renewal; the original
native app remains real and healthy, so subsequent timed denial with zero
native hits proves authorization loss rather than app downtime. Removing the
peer alone must not rearm; fresh exact root proof may do so. Then explicitly
stop the exact disposable original native CID, reject renewal and await
clear/expiry without leaking even a synthetic credential upstream, restart
that same reviewed CID, and verify no implicit rearm until a distinct actual
root proof. This does not prove malicious different-CID same-IP replacement.
After ordinary public lease expiry, the public journal is intentionally
uncertain; the fixture never attempts new private admission after it.
Final private withdrawal only closes. No synthetic positive identity or
direct table writer is used. Any counter drift
or uncertain worker, route, proof, or cleanup fails the fixture.

Local unit and transport tests exercise source-mode assembly, real
OpenSSL/HTTP/TLS probes, kernel listener decoding and counter assertions;
they are not evidence of Docker, HAProxy, actual native AOT or browser
acceptance. Only the actual disposable CI mode can prove that end to end.
