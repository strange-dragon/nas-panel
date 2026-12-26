"""Synthetic read-only regressions: no Docker daemon, upstream or user drives."""
from datetime import datetime, timezone
import httpx
import unittest
from unittest.mock import patch
from app import snapshot
from app.collectors import docker,docker_hints,docker_snapshot

CID="f"*64
BASE={"Id":CID,"Names":["/qbittorrent"],"Image":"lscr.io/linuxserver/qbittorrent:latest","State":"running",
      "Ports":[{"Type":"tcp","IP":"0.0.0.0","PrivatePort":6881,"PublicPort":6881},
               {"Type":"udp","IP":"0.0.0.0","PrivatePort":6881,"PublicPort":6881},
               {"Type":"tcp","IP":"0.0.0.0","PrivatePort":8080,"PublicPort":9080}]}
CPU={"cpu_stats":{"cpu_usage":{"total_usage":100},"system_cpu_usage":1100,"online_cpus":4},
     "precpu_stats":{"cpu_usage":{"total_usage":100},"system_cpu_usage":1000},"memory_stats":{"usage":0}}

class Audit42Metrics(unittest.TestCase):
    def test_stats_two_read_zero_missing_and_snapshot_port_consistent(self):
        calls=[]
        def engine(req):
            calls.append(req)
            return httpx.Response(200,json=[BASE] if req.url.path=="/containers/json" else CPU)
        with patch.object(docker,"_snapshot_file",return_value=""),patch.object(docker.config,"DOCKER_SOCK","fixture"), \
             patch.object(docker,"_client",return_value=httpx.Client(transport=httpx.MockTransport(engine))):
            result=docker.read_docker_result()
        self.assertEqual(result["containers"][0]["port"],9080)
        self.assertEqual(result["containers"][0]["cpu"],0.0)
        self.assertEqual(result["containers"][0]["mem"],0)
        self.assertEqual(calls[1].url.params["one-shot"],"false")
        self.assertTrue(calls[1].url.path.endswith(CID+"/stats"))
        self.assertEqual(docker_hints.resource_metrics(CPU|{"precpu_stats":{}}),(None,0))
        snap={"schema_version":3,"sampled_at":datetime.now(timezone.utc).isoformat().replace("+00:00","Z"),
              "truncated":False,"containers":[{"name":"qbit","project":None,"service":None,"state":"running",
                  "ports":[{"host_port":p["PublicPort"],"container_port":p["PrivatePort"],"binding":"any","protocol":"tcp"}
                           for p in BASE["Ports"] if p["Type"]=="tcp"],
                  "hint":docker_hints.infer_hint(BASE),"cpu":0.0,"mem":0}]}
        with patch.object(docker_snapshot,"read",return_value=("ready",snap)):
            self.assertEqual(docker_snapshot.summary("/fixture")["containers"][0]["port"],9080)
        q=BASE|{"Ports":BASE["Ports"][:2]}
        hint=docker_hints.infer_hint(q)
        self.assertTrue(hint["needs_address"])
        self.assertIsNone(docker_hints.display_port(snap["containers"][0]["ports"][:1],hint))

    def test_unknown_or_partial_docker_cannot_claim_all_normal(self):
        for status in ("stale","unreachable","partial","disabled","unknown","unavailable"):
            source={"id":"fixture","name":"NAS 容器","data_state":status}
            alerts=snapshot._build_alerts([],[],docker_sources=[source])
            self.assertEqual(len(alerts),1)
            self.assertIn("无法确认全部容器状态",alerts[0]["title"])
            self.assertEqual(alerts[0]["key"],"容器采集")
        self.assertFalse(snapshot._build_alerts([],[],docker_sources=[{"id":"fixture","name":"NAS","data_state":"healthy"}]))
        mixed=snapshot._build_alerts([], [{"id":"abc","name":"app","state":"stopped"}],
              docker_sources=[{"id":"fixture","name":"NAS","data_state":"partial"}])
        self.assertEqual({a["key"] for a in mixed},{"容器","容器采集"})

    def test_direct_rotation_covers_full_inventory_and_preview_separately(self):
        listing=[BASE|{"Id":f"{i:012x}"+"f"*52,"Names":[f"/app{i}"]} for i in range(35)]
        def engine(req):
            return httpx.Response(200,json=listing if req.url.path=="/containers/json" else CPU)
        for full,count in ((False,24),(True,35)):
            sampled=set()
            for window in range((count+7)//8):
                with patch.object(docker,"_snapshot_file",return_value=""), \
                     patch.object(docker.config,"DOCKER_SOCK","fixture"), \
                     patch.object(docker.time,"time",return_value=15*window), \
                     patch.object(docker,"_client",return_value=httpx.Client(transport=httpx.MockTransport(engine))):
                    result=docker.read_docker_result(full=full)["containers"]
                self.assertEqual(len(result),count)
                current={r["name"] for r in result if r["cpu"] is not None}
                self.assertGreater(len(current),0)
                self.assertLessEqual(len(current),8)
                self.assertFalse(sampled&current)
                sampled.update(current)
            self.assertEqual(sampled,{f"app{i}" for i in range(count)})
