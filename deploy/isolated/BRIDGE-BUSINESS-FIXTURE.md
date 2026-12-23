# Disposable managed webMusic browser acceptance

This is a test-only continuation of the existing closed-generation probe.
It is not a supported production activation command. It only runs as root on a
GitHub-hosted, x86-64, trusted main push of this repository and Python 3.12.
The command requires --disposable-runner --expected-sha <checked-out-sha>.
The browser subprocesses keep the non-root runner UID/GID and use a separate
synthetic trust store with no sandbox bypass.

The isolated project uses fresh, root-private paths under /run, one
internal Docker bridge with no published ports, five exact Compose CIDs with four enrolled bridge endpoints
and a separate tmpfs directory mounted RO into the non-root Panel. The runtime
uses the real host artifact builder, authority poller and transition driver.
Initial configuration is created from real container IDs before the edge/IdP
start; only the host renderer creates proxy configuration. TLS is verified
against a synthetic CA. The pinned numeric upstream IP remains authenticated by
the certificate's IP SAN for Panel. The separate reviewed DNS SAN
(witness.r09.test) authenticates the same leaf in HAProxy 3.2 through its
verifyhost and explicit SNI; the backend connection remains a fixed numeric
IP and no DNS route or DNS resolver is added. Preflight must verify both names
and the same CA-authenticated DER leaf fingerprint. Wrong names, wrong IP SAN
or untrusted CAs remain rejected. The isolated image uses a CA mount over
certifi's bundle (no modification of host trust or production image). All
credentials and three MFA identities are generated locally. The released native
container shares only the TLS witness network namespace; the fixture
independently pins both real CIDs, process incarnations, image identities and
their exact shared namespace. It cannot add a fifth bridge endpoint to evade
the production authority's exact-peer check. A/B are distinct
ordinary upstream accounts. The outsider has no upstream account.

## Setup dependencies

- Panel image is rebuilt from a Git archive of the exact tested SHA, carrying
  the OCI revision label. No previously published Panel image is substituted.
- webMusic: published Linux amd64 manifest digest
  e164ef54af5afa958de8ba5d6c1e4f7c1be88b8c273a4b5a2ab59f4c9b768083.
- Official Authelia image: authelia/authelia:4.39.28.
- Official HAProxy base: haproxy:3.2-trixie, with disposable derived image
  installing exact Debian Lua packages (signed APT metadata, Lua 5.4 amd64
  LPeg package independently pinned). These are fixture setup dependencies,
  not additions to Panel dependencies or a production image change.
- Official auth-request/http upstream sources are URL/commit/SHA256 locked in
  bridge_business_setup.py. Only the import name is adapted
  (haproxy-lua-http to http) to load the exact root-managed file; neither
  authentication nor request behavior is rewritten. The Lua JSON package
  (1.3.4-3) checksum is checked against signed Debian APT metadata; native LPeg
  (1.1.0-2) also matches fixed package SHA256. Runtime source/package digests
  are reported without fixture credentials. This is a new dependency lock,
  not an assertion of exact equivalence to earlier retired prototypes.

Once setup finishes, runtime services are only on the internal network;
nothing is pulled during business acceptance. The released AOT container is
not patched. A TLS witness only forwards to its pinned unmodified native HTTP
endpoint and records independent request markers/statuses.

The actual test uses real OIDC/MFA through the edge, independently checks A/B
native identity and outsider denial, logout isolation and withdrawal. The
actual production root CLI is now the sole operation that can publish a
positive admission lease or change the native gate in this fixture. The
test-only observer has read-only native socket commands and cannot issue a
grant. The earlier fixture-only publisher's successful browser test remains
separate historical evidence, not proof of this production publisher.

The runner refuses any occupied fixed production path before exclusive
creation on the disposable host. It exercises stale activation refusal,
renewal with no grant, actual activation, same-epoch renewal while a browser
session is usable, and actual withdrawal (closed gate, browser 503, no native
arrival). An explicit second activation must have a newer epoch and reject
both old browser sessions, without a synthetic cookie or identity. It then
obtains a fresh native B session and waits for real wall-clock lease expiry;
the open gate must deny the expired capability, and the production renew
command must refuse and close it. No host time changes or fabricated proofs.
After test completion the actual root withdrawal and project cleanup run;
only fixed paths exclusively created by this fixture can be removed.

A failed native validation, readback, process reload, browser observation or
cleanup reports failure, not a passing receipt. No prior pass is inferred
from this code, local unit tests, or a successful closed-transition check.


## Separate automatic-application mode

A second invocation of the trusted runner may pass --auto-reconcile. It creates
its own fresh Compose project, authority and fixed path ownership; the manual
production fixture remains unchanged. Never run these two modes concurrently.
The automatic fixture uses the real root CLI runtime-auto-enable --maintenance
from a pristine seeded hold, then the actual typed Panel-owned inbox and
runtime-auto-reconcile (one proposal per invocation). It compares the public
root attempt projection with the independently observed lease epoch and actual
worker/IdP processes; the ordinary proposal receipt still says
candidate_not_applied.

The create case has two different permitted groups and an excluded third
identity, verified through real fresh MFA and native browser sessions. A stale
revision must be rejected without replacing the current admission. The update
removes B's group, requires a real new worker, IdP process and grant epoch, and
denies old browser access. Both A and B then complete real MFA again in fresh
browser profiles against the restarted IdP; A enters using its existing
binding and B is denied by the updated group scope. Retire must produce a
distinct closed runtime, an actual empty root head and 503/no-native-arrival
from both existing browser profiles. Renewals are real production CLI
operations under the automatic same-generation guard, not extended test TTLs.
Final explicit root withdrawal disarms automatic mode before the disposable
project is destroyed. The mode is a candidate test until actually executed;
its local checks do not establish real automatic-application acceptance.
