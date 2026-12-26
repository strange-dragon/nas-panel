"""Synthetic data only: no installed unit, Docker daemon or external service."""
import contextlib
import json
import io
import os
from pathlib import Path
import socket
import stat
import tempfile
import unittest
from unittest.mock import patch

import collect

NOW = "2026-01-01T12:00:00Z"


def row(n="music", **kw):
    return dict({"Names": ["/" + n], "State": "running", "Labels": {}, "Ports": []}, **kw)


def port(ip, host=7654, internal=80, proto="tcp"):
    return {"IP": ip, "Type": proto, "PublicPort": host, "PrivatePort": internal}


@contextlib.contextmanager
def fixture_engine(directory, body, requests, status=200):
    # A Unix socket transport double: exercises the real HTTP request/response code
    # without opening any socket or requiring Docker/network permissions.
    path = str(directory / "fixture.sock")
    header = f"HTTP/1.1 {status} fixture\r\nContent-Length: {len(body)}\r\n\r\n"
    with patch.object(collect.socket, "socket", autospec=True) as factory:
        sock = factory.return_value
        sock.makefile.return_value = io.BytesIO(header.encode() + body)
        sock.sendall.side_effect = lambda data: requests.append(data.splitlines()[0])
        yield path
        factory.assert_called_once_with(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect.assert_called_once_with(path)


class CollectorTest(unittest.TestCase):
    def test_one_get_minimal_atomic_output(self):
        rows = [row(Labels={"com.docker.compose.project": "stack",
                            "com.docker.compose.service": "web", "arbitrary": "not exported"},
                    Image="not exported", Command="not exported", Ports=[
                        port("0.0.0.0"), port("::"), port("127.0.0.1", 7655),
                        port("192.0.2.1", 7656), port("::1", 53, 53, "udp"),
                        {"Type": "tcp", "PrivatePort": 42}
                    ]), row("db", State="exited")]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            requests = []
            with fixture_engine(directory, json.dumps(rows).encode(), requests) as path:
                sample = collect.make_snapshot(collect.read_engine(path), NOW)
            self.assertEqual(requests, [b"GET /containers/json?all=1&limit=201 HTTP/1.1"])
            collect.write_snapshot(directory, sample)
            file = directory / "inventory.json"
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o640)
            self.assertEqual(json.loads(file.read_text()), {
                "schema_version": 2, "sampled_at": NOW, "truncated": False,
                "containers": [{"name":"db", "project": None, "service": None,
                                "state": "stopped", "hint": None, "ports":[]},
                    {"name":"music","project":"stack","service":"web","state":"running","hint":None,"ports":[
                        {"host_port":7654,"container_port":80,"protocol":"tcp","binding":"any"},
                        {"host_port":7655,"container_port":80,"protocol":"tcp","binding":"loopback"},
                        {"host_port":7656,"container_port":80,"protocol":"tcp","binding":"specific"}]}]})
            with file.open("rb") as old:
                collect.write_snapshot(directory, collect.make_snapshot([], NOW))
                self.assertNotEqual(os.fstat(old.fileno()).st_ino, file.stat().st_ino)
                self.assertEqual(json.load(old), sample)

    def test_snapshot_suggestions_carry_only_rpc_or_application_port_not_identity_inputs(self):
        secret_labels = {"private.token": "do-not-export"}
        source = {"org.opencontainers.image.source": "https://github.com/strange-dragon/metaX"}
        rows = [row("download", Image="superng6/aria2:a2b-latest", Labels=secret_labels,
                    Ports=[port("0.0.0.0", 48080, 8080), port("0.0.0.0", 46800, 6800)]),
                row("compose", Image="ghcr.io/strange-dragon/dockcg", Labels=secret_labels,
                    Ports=[port("::", 45001, 5001)]),
                row("metadata", Image="metax-backend:local", Labels={**secret_labels, **source},
                    Ports=[port("127.0.0.1", 18081, 18080)])]
        sample = collect.make_snapshot(rows, NOW)
        hints = {c["name"]: c["hint"] for c in sample["containers"]}
        self.assertEqual(hints, {
            "download": {"adapter": "aria2", "ipv4": 46800, "ipv6": None, "hostname": 46800},
            "compose": {"adapter": "dockcg", "ipv4": None, "ipv6": 45001, "hostname": 45001},
            "metadata": {"adapter": "metax", "ipv4": None, "ipv6": None, "hostname": None},
        })
        for private in ("ghcr.io", "superng6", "do-not-export", "github.com", "127.0.0.1"):
            self.assertNotIn(private, json.dumps(sample))

    def test_inactive_never_connects(self):
        with patch.object(collect.subprocess, "run") as run, patch.object(collect, "read_engine") as read:
            run.return_value.returncode = 3
            collect.main()
            self.assertIn("is-active", run.call_args.args[0])
            read.assert_not_called()

    def test_failure_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sample = collect.make_snapshot([], NOW)
            collect.write_snapshot(directory, sample)
            for payload, code in [(b"invalid JSON", 200), (b"not available", 503)]:
                with self.subTest(code=code):
                    with fixture_engine(directory, payload, [], code) as path:
                        with self.assertRaises(ValueError):
                            collect.read_engine(path)
            with patch.object(collect.os, "replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    collect.write_snapshot(directory, collect.make_snapshot([row()], NOW))
            self.assertEqual(list(directory.iterdir()), [directory / "inventory.json"])
            self.assertEqual(json.loads((directory / "inventory.json").read_text()), sample)

    def test_limits_and_duplicates(self):
        capped = collect.make_snapshot([row(f"c{i}") for i in range(201)], NOW)
        self.assertTrue(capped["truncated"])
        self.assertEqual(len(capped["containers"]), 200)
        mappings = [port("::", i + 1) for i in range(128)] + [port("0.0.0.0", 1)]
        self.assertFalse(collect.make_snapshot([row(Ports=mappings)], NOW)["truncated"])
        capped = collect.make_snapshot([row(Ports=mappings + [port("::", 129)])], NOW)
        self.assertTrue(capped["truncated"])
        self.assertEqual(len(capped["containers"][0]["ports"]), 128)
        self.assertIsNone(collect.binding(""))
        self.assertIsNone(collect.binding("fe80::1%eth0"))
        self.assertEqual(collect.binding("::ffff:127.0.0.1"), "loopback")
        self.assertTrue(collect.make_snapshot([row(),row()], NOW)["truncated"])

    def test_bounded_v3_stats_only_whitelisted_scalars(self):
        raw={'cpu_stats':{'cpu_usage':{'total_usage':120},'system_cpu_usage':1100,'online_cpus':4},
             'precpu_stats':{'cpu_usage':{'total_usage':100},'system_cpu_usage':1000},'memory_stats':{'usage':25*1024*1024},'secrets':'never-export'}
        self.assertEqual(collect.resource_metrics(raw),(80.0,25))
        with tempfile.TemporaryDirectory() as tmp:
            requests=[]
            with fixture_engine(Path(tmp),json.dumps(raw).encode(),requests) as path:
                self.assertEqual(collect.read_stats('f'*64,1.7,path),raw)
            self.assertIn(b'one-shot=false',requests[0])
        self.assertIsNone(collect.resource_metrics(raw|{'precpu_stats':{}})[0])
        raw0=raw|{'precpu_stats':{'cpu_usage':{'total_usage':120},'system_cpu_usage':1000}}
        self.assertEqual(collect.resource_metrics(raw0),(0.0,25))
        self.assertEqual(collect.resource_metrics({'memory_stats':{'usage':0}}),(None,0))
        rows=[row(f'container{i}',Id=f'{i:064x}') for i in range(12)]
        with patch.object(collect,'read_stats',return_value=raw) as read, patch.object(collect.time,'time',return_value=0):
            values=collect.collect_metrics(rows,collect.time.monotonic()+5)
        self.assertEqual(read.call_count,8);self.assertEqual(len(values),8)
        sample=collect.make_snapshot(rows,NOW,values)
        self.assertEqual(sample['schema_version'],3)
        self.assertEqual(sample['containers'][0]['cpu'],80.0)
        self.assertNotIn('never-export',json.dumps(sample));self.assertNotIn('total_usage',json.dumps(sample))
        self.assertIsNone(next(r for r in sample['containers'] if r['name']=='container11')['cpu'])


    def test_rotation_is_stable_and_covers_every_eligible_running_row(self):
        rows=[row(f"app{i}",Id=f"{i:064x}") for i in range(19)]
        rows+=[row("stopped",Id="e"*64,State="exited"),row("invalid",Id="bad")]
        seen=set()
        for window in range(3):
            with patch.object(collect.time,"time",return_value=60*window), \
                 patch.object(collect,"read_stats",return_value={}) as read:
                result=collect.collect_metrics(list(reversed(rows)),collect.time.monotonic()+5)
            self.assertLessEqual(read.call_count,8)
            self.assertFalse(set(result)&seen)
            seen.update(result)
        self.assertEqual(seen,{f"app{i}" for i in range(19)})


if __name__ == "__main__":
    unittest.main()
