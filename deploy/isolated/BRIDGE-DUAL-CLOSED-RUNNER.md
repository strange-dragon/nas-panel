# Actual disposable dual closed runner

The reusable bridge_dual_closed_fixture setup is assembled by
run_bridge_dual_closed.py. Run only a trusted-main push on hosted Linux/amd64
with the same disposable root runner prerequisites and Python 3.12 venv as the
existing single application fixture:

```sh
sudo -n --preserve-env=CI,GITHUB_ACTIONS,RUNNER_ENVIRONMENT,GITHUB_REF,GITHUB_REPOSITORY,GITHUB_EVENT_NAME,GITHUB_SHA,GITHUB_WORKSPACE,RUNNER_OS,RUNNER_ARCH \
  "$RUNNER_TEMP/nasp-dual-venv/bin/python" -B deploy/isolated/run_bridge_dual_closed.py \
  --disposable-runner --expected-sha "$GITHUB_SHA"
```

Run sequentially, never beside another fixture that uses the same actual
production root paths. It refuses pre-existing objects and creates/removes only
its exact temporary project, networks, roles, private root paths and mounts.
No positive command or lease generation, no direct table mutation, no
additional proxy, no true deployment or real NAS. No browser or native login
during the closed stage. Original webMusic is real HTTP and original official
qBit is native HTTPS on its separately reviewed direct link. No public ports
(including P2P). The two independent egress checks exercise only a local
synthetic data endpoint from the actual native container network namespaces;
they do not claim actual application torrent traffic or Internet access.

The runner invokes only the genuine independent root
enrollment_dual_admin.py seed/enroll/poll/stage/install-closed/prove-closed
operations. Expected desired generations are pristine hold 0, both typed
creates 2, music group narrowing 3, qBit retirement 4. For each transition
the actual new HAProxy worker and actual new Authelia process are required,
with original Panel/webMusic/qBit process incarnations and both native kernel
management listener pins unchanged. The actual production closed proof checks
correct root file/CA/peer/ports, both public 503, native anonymous refusal,
nonroot Panel actual connector/empty head, and actual cross-link isolation.
Fixture additionally observes the same selected worker, both application
server counters unchanged across real closed route probes, independent private
table empty, no private cursor, and monotone empty lease generation read through
the actual nonroot Panel. Receipts remain candidate_not_applied, never
promoted to positive grant. qBit binding must be unchanged across music
group update and music binding unchanged across qBit retirement.

Local runner unit tests check strict Compose shape, fixed read-only server
counter query and boundary assertions that reject unchanged worker/IdP,
changed app process evidence or stale empty lease generation. Mocks are
only invariant tests; they do not constitute runtime evidence. Only actual
ordinary CI execution with genuine five-role Docker and genuine root proof
can establish closed runtime acceptance. Later MFA and dual original-app
positive authorization require a distinct production issuer implementation,
not a test hook or modifying the closed runner to open gates.
