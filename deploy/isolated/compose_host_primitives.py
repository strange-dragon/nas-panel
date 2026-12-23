#!/usr/bin/env python3
"""Disposable Linux CI observation, NOT a deployment tool, SSO test or production preflight.

Use only on a fresh disposable runner with the two existing official images already pulled.
The second container is a UID 9912 file reader in the Authelia image, NOT a running IdP.
"""
import json
import os
import re
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCOPE = "compose_mount_and_gate_primitives_only"
UID, OTHER = 9912, 9913
SEL, GEN, CTRL = "/proof/selector", "/proof/generations", "/proof/control"
MAP, CFG = "/proof/guard/closed.map", "/proof/selector/current/haproxy.cfg"
TAGS = ("haproxy:3.2-trixie", "authelia/authelia:latest")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def note(**data):
    print(json.dumps({"scope": SCOPE, "activation_supported": False, **data}), flush=True)


def config(g, mapfile=MAP, listener=CTRL + "/http.sock"):
    return f"""global
    master-worker no-exit-on-failure
    nbthread 1
    description primitive-{g}
defaults
    mode http
    timeout connect 1s
    timeout client 3s
    timeout server 3s
frontend synthetic_only
    bind {listener} mode 600
    acl known hdr(host) -m str a.proof.test b.proof.test
    acl released str(release),map({mapfile},closed) -m str open
    http-request return status 404 unless known
    http-request return status 503 unless released
    http-request return status 200 content-type text/plain string {g} if {{ hdr(host) -m str {g.lower()}.proof.test }}
    http-request return status 404
"""


def select(root, name):
    p = root / "selector"
    (p / "next").symlink_to("../generations/" + name)
    (p / "next").replace(p / "current")
    require([q.name for q in p.iterdir()] == ["current"], "unexpected selector entries")


def fixture(root):
    def make(path, mode, group=0):
        path.mkdir()
        os.chown(path, 0, group)
        path.chmod(mode)

    def write(path, body, mode, group=0):
        path.write_text(body)
        os.chown(path, 0, group)
        path.chmod(mode)

    for n in ("selector", "haproxy", "control", "guard", "docker-config"):
        make(root / n, 0o755 if n == "selector" else 0o700)
    make(root / "reader", 0o750, UID)
    write(root / "guard/closed.map", "release closed\n", 0o600)
    for g in ("A", "B", "invalid"):
        make(root / "haproxy" / g, 0o700)
        make(root / "reader" / g, 0o750, UID)
        write(root / "haproxy" / g / "haproxy.cfg",
              config(g) if g != "invalid" else "not_a_haproxy_section\n", 0o600)
        write(root / "reader" / g / "reader-only", g + "\n", 0o640, UID)
    select(root, "A")


def service(root, role, digest):
    proxy = role == "haproxy"
    mounts = {SEL: ("selector", True), GEN: (role, True)}
    if proxy:
        mounts.update({CTRL: ("control", False), "/proof/guard": ("guard", True)})
    binds = [{"type": "bind", "source": str(root / src), "target": dst,
              "read_only": ro, "bind": {"create_host_path": False}}
             for dst, (src, ro) in mounts.items()]
    return {
        "image": digest, "pull_policy": "never", "read_only": True, "restart": "no",
        "network_mode": "none", "pids_limit": 24, "mem_limit": "128m",
        "healthcheck": {"disable": True},
        "security_opt": ["no-new-privileges:true"], "cap_drop": ["ALL"],
        "user": "0:0" if proxy else f"{UID}:{UID}", "volumes": binds,
        # Use a dedicated tmpfs for the image's /config VOLUME; no secret/config injected.
        **({} if proxy else {"tmpfs": ["/config:ro,noexec,nosuid,nodev,size=1m"]}),
        "entrypoint": ["haproxy"] if proxy else ["/bin/sh"],
        "command": (["-W", "-db", "-S", CTRL + "/master.sock,mode,600,level,admin", "-f", CFG]
                    if proxy else ["-ec", "exec sleep 240"]),
    }


def host_uid(pid, uid):
    status = Path(f"/proc/{pid}/status").read_text().splitlines()
    require(next(x for x in status if x.startswith("Uid:")).split()[1:] == [str(uid)] * 4,
            "unexpected host UID")
    require(next(x for x in status if x.startswith("Gid:")).split()[1:] == [str(uid)] * 4,
            "unexpected host GID")
    for field, expected in (("NoNewPrivs:", 1), ("CapEff:", 0), ("CapBnd:", 0)):
        require(int(next(x for x in status if x.startswith(field)).split()[1], 16) == expected,
                "unexpected process privilege: " + field)
    require(Path(f"/proc/{pid}/uid_map").read_text().split() == ["0", "0", "4294967295"],
            "unexpected host/container UID mapping")
    require("1" == next(x for x in status if x.startswith("NSpid:")).split()[-1],
            "init PID is not namespace PID 1")


def unix_call(path, data, peer=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(4)
        conn.connect(str(path))
        if peer is not None:
            cred = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            require(cred == (peer, 0, 0), "master socket peer differs from inspected host PID/UID/GID")
        conn.sendall(data)
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile("rb") as output:
            raw = output.read(65537)
            require(len(raw) <= 65536, "Unix reply exceeded bound")
            return raw.decode("ascii")


def wait(observe):
    end = time.monotonic() + 12
    while True:
        try:
            return observe()
        except (OSError, RuntimeError):
            if time.monotonic() >= end:
                raise
            time.sleep(0.1)


def run(root):
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": str(root),
           "DOCKER_CONFIG": str(root / "docker-config"), "DOCKER_HOST": "unix:///var/run/docker.sock"}
    project = root.name

    def cmd(*argv):
        return subprocess.run(["docker", *argv], env=env, cwd=root, check=True,
                              timeout=45, stdout=subprocess.PIPE, text=True).stdout.strip()

    def compose(*argv):
        return cmd("compose", "-p", project, "-f", "fixture.json", *argv)

    def field(cid, name):
        return json.loads(cmd("inspect", "--type", "container", "--format", "{{json ." + name + "}}", cid))

    fixture(root)
    info = os.stat("/var/run/docker.sock")
    require(stat.S_ISSOCK(info.st_mode), "local Docker Unix socket absent")
    note(docker_socket_mode=oct(stat.S_IMODE(info.st_mode)), docker_socket_uid=info.st_uid,
         docker_socket_gid=info.st_gid, production_docker_socket_ownership_not_certified=True)

    services, image_ids = {}, {}
    for role, ref in zip(("haproxy", "reader"), TAGS):
        image_ids[role] = cmd("image", "inspect", "-f", "{{.Id}}", ref)
        digests = json.loads(cmd("image", "inspect", "-f", "{{json .RepoDigests}}", ref))
        repo = ref.split(":")[0]
        accepted = {repo, "docker.io/" + (repo if "/" in repo else "library/" + repo)}
        digest = next((s for s in digests if s.partition("@")[0] in accepted and
                       re.fullmatch("sha256:[a-f0-9]{64}", s.partition("@")[2])), None)
        require(digest, "no local official RepoDigest: " + ref)
        services[role] = service(root, role, digest)
        note(role=role, local_image=digest)
    (root / "fixture.json").write_text(json.dumps({"services": services}))
    require(not cmd("ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"),
            "test project already exists")

    ids = {}
    try:
        compose("up", "-d", "--pull", "never", "--no-build")
        for role, svc in services.items():
            cid = compose("ps", "-q", role)
            require(re.fullmatch("[a-f0-9]{64}", cid), "expected one running container: " + role)
            ids[role] = cid
            require(field(cid, "Image") == image_ids[role], "unexpected image")
            actual = {m["Destination"]: (m["Source"], not m["RW"]) for m in field(cid, "Mounts")
                      if m["Type"] == "bind"}
            expected = {m["target"]: (m["source"], m["read_only"]) for m in svc["volumes"]}
            require(actual == expected, "unexpected actual host binds: " + role)
            require(field(cid, "HostConfig.NetworkMode") == "none" and
                    not field(cid, "HostConfig.PortBindings") and field(cid, "HostConfig.ReadonlyRootfs")
                    and not field(cid, "HostConfig.Privileged") and field(cid, "HostConfig.CapDrop") == ["ALL"]
                    and any(v in {"no-new-privileges:true", "no-new-privileges=true", "no-new-privileges"}
                            for v in field(cid, "HostConfig.SecurityOpt")),
                    "actual isolation does not match fixture")
            pid = field(cid, "State.Pid")
            host_uid(pid, 0 if role == "haproxy" else UID)
            note(role=role, cid=cid[:12], pid=pid, host_uid=0 if role == "haproxy" else UID,
                 binds={p: "ro" if v[1] else "rw" for p, v in actual.items()})

        hp, rd = ids["haproxy"], ids["reader"]
        master_pid = field(hp, "State.Pid")
        master, http = root / "control/master.sock", root / "control/http.sock"

        def cli(line):
            return unix_call(master, (line + "\n").encode(), master_pid)

        def views(g):
            # Read the same selector in both namespaces, but only the role's own files.
            for cid, name, hidden in ((hp, "haproxy.cfg", "reader-only"), (rd, "reader-only", "haproxy.cfg")):
                current = SEL + "/current"
                out = cmd("exec", cid, "/bin/sh", "-ec",
                          f'test ! -e "{current}/{hidden}"; test -f "{current}/{name}"; readlink "{current}"')
                require(out == "../generations/" + g, "wrong live selector generation")
            require(cmd("exec", rd, "cat", SEL + "/current/reader-only") == g, "wrong reader bytes")
            require(cmd("exec", hp, "cat", CFG) == (root / "haproxy" / g / "haproxy.cfg").read_text().strip(),
                    "wrong HAProxy configuration bytes")

        def worker(g, state):
            rows = [s.split() for s in cli("show proc").splitlines() if s.strip() and not s.startswith("#")]
            require(len(rows) == 2 and rows[0][:2] == ["1", "master"] and rows[1][1] == "worker"
                    and rows[1][0].isdigit(), "not exactly one master and one drained/active worker")
            pid = int(rows[1][0])
            info = cli(f"@!{pid} show info").splitlines()
            require(f"Pid: {pid}" in info and "Stopping: 0" in info and f"description: primitive-{g}" in info,
                    "worker identity or generation mismatch")
            require(re.fullmatch(r"0x[0-9a-fA-F]+ release " + state,
                                 cli(f"@!{pid} show map {MAP}").strip()), "wrong worker-local gate")
            return pid

        def visible(want):
            for host, code in zip(("a.proof.test", "b.proof.test", "other.proof.test"), want):
                message = f"GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode()
                line = unix_call(http, message).split("\r\n", 1)[0]
                require(re.fullmatch(r"HTTP/1\.[01] " + str(code) + r"( .*)?", line), "wrong HTTP gate: " + line)

        views("A")
        # Open existing input read-write WITHOUT truncating or writing. UID 0 owns the 0600
        # file, so the proxy assertion also tests kernel mount enforcement, not just mode bits.
        for cid, leaf in ((hp, "haproxy.cfg"), (rd, "reader-only")):
            cmd("exec", cid, "/bin/sh", "-ec",
                f'if (exec 7<>"{SEL}/current/{leaf}") 2>/dev/null; then exit 1; fi')
        a = wait(lambda: worker("A", "closed"))
        for path in (master, http):
            s = path.lstat()
            require(stat.S_ISSOCK(s.st_mode) and stat.S_IMODE(s.st_mode) == 0o600 and (s.st_uid,s.st_gid) == (0,0),
                    "fixture Unix socket not root-private")
        # Never use the checkout user's groups or any deployment secrets for this check.
        for uid in (UID, OTHER):
            subprocess.run([sys.executable, "-I", "-c", """
import errno, socket, sys
s = socket.socket(socket.AF_UNIX)
try: s.connect(sys.argv[1])
except OSError as e: sys.exit(0 if e.errno == errno.EACCES else 1)
else: sys.exit(1)
""", str(master)], cwd="/", user=uid, group=uid, extra_groups=[], env={}, check=True, timeout=5)
        visible((503, 503, 404))
        # Opening A is safe only in this synthetic network-none fixture, without any upstream.
        require(not cli(f"@!{a} set map {MAP} release open").strip(), "map update not acknowledged")
        require(worker("A", "open") == a, "worker changed")
        visible((200, 404, 404))
        require((root / "guard/closed.map").read_bytes() == b"release closed\n", "guard file mutated")
        select(root, "B")
        views("B")
        require(cli("reload").splitlines()[:1] == ["Success=1"], "valid reload rejected")
        b = wait(lambda: worker("B", "closed"))
        require(a != b and field(hp, "State.Pid") == master_pid, "reload did not replace only the worker")
        visible((503, 503, 404))
        select(root, "invalid")
        views("invalid")
        require(cli("reload").splitlines()[:1] == ["Success=0"], "invalid reload not explicitly rejected")
        require(worker("B", "closed") == b, "old closed worker lost")
        visible((503, 503, 404))
        note(master_pid=master_pid, namespace_worker_A=a, namespace_worker_B=b,
             invalid_reload_retained_worker=b, other_uid_denied=[UID, OTHER],
             closed_http=[503,503,404], transient_open_A_http=[200,404,404],
             idp_started=False, application_authentication_tested=False)
    finally:
        signal.alarm(0)  # Leave enough of the six-minute CI budget for bounded cleanup.
        compose("down", "--timeout", "2", "--volumes")
        require(not cmd("ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"),
                "fixture cleanup incomplete")


def main():
    require(sys.argv[1:] == ["--disposable-runner"] and os.geteuid() == 0,
            "requires explicit --disposable-runner and host root on a dedicated disposable CI runner")
    os.umask(0o077)
    # No Docker host overrides, deployments, cloud credentials, external HTTP or shared socket chmod.
    signal.alarm(150)
    with tempfile.TemporaryDirectory(prefix="naspanel-primitive-", dir="/tmp") as path:
        run(Path(path))
    note(observation="passed")


if __name__ == "__main__":
    def stop(*_):
        raise RuntimeError("observation interrupted")
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGALRM, stop)
    try:
        main()
    except Exception as exc:
        note(observation="failed_or_unavailable", reason=str(exc))
        sys.exit(1)
