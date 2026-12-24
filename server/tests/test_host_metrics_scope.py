"""Synthetic mounts, counters and timer samples only; never measures the test host."""
import asyncio
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from app import snapshot
from app.collectors import host_file, system
from app.sampling import Observation

EXPORT=Path(__file__).resolve().parents[2]/"deploy/docker-inventory/host_metrics.py"
spec=importlib.util.spec_from_file_location("host_metrics_fixture",EXPORT)
export=importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)
GB=10**9

class Meter(unittest.TestCase):
    def doc(self):
        return dict(version=1,sampled_at=int(time.time()),cpu=42.5,memory=[4*2**30,16*2**30],
                    network=[1024**2,2*1024**2],pools=[["私人盘",64*GB,128*GB],["资料盘",50*GB,1000*GB]])

    def test_percent_and_alert_from_raw_while_preserving_legacy_display(self):
        for u,t,pct,alert in ((64,128,50,False),(50,1024,4.9,False),(850,1024,83,True),(7995,10000,80,False)):
            pool={"id":"p","name":"demo",**system.storage_fields(u*GB,t*GB)}
            self.assertEqual(pool["used_percent"],pct)
            self.assertEqual(bool(snapshot._build_alerts([pool],[])),alert)
        s,storage=host_file.project(self.doc(),admin=True)
        self.assertEqual(s["storage"]["used_percent"],10.1)
        self.assertEqual(snapshot._public_storage_summary(Observation("fresh",storage)),{"state":"ready","used_percent":10.1})
        self.assertFalse(snapshot._build_alerts(storage["pools"],[]))

    def test_reader_rejects_stale_oversize_symlink_or_unknown_schema(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"host.json"; d=self.doc()
            export.publish(d,path)
            self.assertEqual(host_file.read(str(path)),d)
            path.chmod(0o666)
            self.assertIsNone(host_file.read(str(path)))
            path.chmod(0o640)
            (Path(tmp)/"link").symlink_to(path)
            self.assertIsNone(host_file.read(str(Path(tmp)/"link")))
            for update in ({"sampled_at":int(time.time())-181},{"sampled_at":int(time.time())+60},
                           {"version":2},{"cpu":True},{"extra":"not trusted"},{"pools":[["/private/path",1,2]]},
                           {"network":[-1,1]},{"pools":[["A",1,2],["A",2,2]]}):
                path.write_text(json.dumps(d|update))
                self.assertIsNone(host_file.read(str(path)))
            path.write_bytes(b" "*17000)
            self.assertIsNone(host_file.read(str(path)))
            self.assertIsNone(host_file.read(str(path.parent)))

    def test_cpu_memory_network_deltas_and_no_probe_of_unapproved_disks(self):
        self.assertEqual(export.ram("MemTotal: 2048 kB\nMemAvailable: 1024 kB"),[1048576,2097152])
        a=export.counters("cpu 10 0 30 60 0 0 0 0 5 1","eth0: 12 0 0 0 0 0 0 0 5",{"eth0"})
        b=export.counters("cpu 15 0 30 65 0 0 0 0 7 1","eth0: 20 0 0 0 0 0 0 0 9",{"eth0"})
        self.assertEqual(export.rates(a,b,{"eth0"},.5),(50,[16,8]))
        self.assertEqual(export.rates(b,a,{"eth0"},.5),(None,None))
        raw="35 0 8:1 / / rw - ext4 /dev/mock rw\n36 35 8:2 / /data rw - ext4 /dev/mock2 rw"
        selection='{"private":"/data"}'
        with patch.object(export,"safely_nonrotating",side_effect=lambda dev:dev=="8:1"),patch.object(export,"volume") as volume:
            self.assertIsNone(export.disks(selection,raw))
            self.assertIsNone(export.disks('{"x":"/other"}',raw))
            volume.assert_not_called()
        with patch.object(export,"safely_nonrotating",return_value=True),patch.object(export,"volume",return_value=[64,128]) as vol:
            self.assertEqual(export.disks(selection,raw),[["private",64,128]])
            vol.assert_called_once_with("/data","36")

    def test_snapshot_member_never_gets_alias_size_interface_or_admin_properties(self):
        doc=self.doc()
        class Coordinator:
            async def observe(self,key,*_,**kwargs):
                if key=="approved-host-metrics": return Observation("fresh",doc)
                if key in ("weather","admin-updates"): return Observation("disabled")
                raise AssertionError("must not collect misleading local data "+key)
        with patch.object(snapshot.config,"HOST_METRICS_FILE","/configured"),patch.object(snapshot,"coordinator",return_value=Coordinator()),patch.object(snapshot.zwc,"is_configured",return_value=False):
            for role in ("admin","member"):
                result=asyncio.run(snapshot._host_snapshot({"id":"fixture","role":role}))
                sys=result["system"]
                self.assertEqual(sys["measurement_scope"],"host_snapshot")
                self.assertEqual(sys["cpu"],42.5)
                if role=="admin":
                    self.assertEqual(sys["storage"]["used_percent"],10.1)
                    self.assertEqual(len(result["storage"]["pools"]),2)
                else:
                    self.assertEqual(result["storage"],{"pools":[]})
                    self.assertEqual(sys["network_summary"]["up_mb_s"],2.0)
                    self.assertEqual(sys["storage_summary"]["used_percent"],10.1)
                    for forbidden in ("私人盘","资料盘","used_bytes","total_bytes","eth0"):
                        self.assertNotIn(forbidden,str(result))


    def test_stale_host_cannot_supply_even_cached_fresh_data(self):
        old=self.doc()|{"sampled_at":int(time.time())-190}
        class Coordinator:
            async def observe(self,key,*_,**kwargs):
                if key=="approved-host-metrics": return Observation("fresh",old)
                if key=="admin-fast": return Observation("fresh",{"system":{"cpu":61}})
                return Observation("disabled")
        with patch.object(snapshot.config,"HOST_METRICS_FILE","/configured"),patch.object(snapshot,"coordinator",return_value=Coordinator()),patch.object(snapshot.zwc,"is_configured",return_value=False):
            r=asyncio.run(snapshot._host_snapshot({"id":"u","role":"admin"}))
            self.assertEqual(r["system"]["measurement_scope"],"panel_runtime")
            self.assertIs(r["system"]["host_snapshot_unavailable"],True)
            self.assertEqual(r["system"]["cpu"],61)
            self.assertNotIn("私人盘",str(r))


    def test_btrfs_single_ssd_only_no_device_probe_or_subvolume_double_count(self):
        with TemporaryDirectory() as tmp,patch.object(export,"safely_nonrotating",side_effect=lambda n:n=="259:3"):
            root=Path(tmp)
            ident="11111111-2222-3333-4444-555555555555"
            devices=root/ident/"devices"
            ssd=devices/"nvme0n1p3"
            ssd.mkdir(parents=True)
            (ssd/"dev").write_text("259:3")
            self.assertEqual(export.btrfs_identity("/dev/nvme0n1p3",root),"btrfs:"+ident)
            (devices/"sda1").mkdir()
            self.assertIsNone(export.btrfs_identity("/dev/nvme0n1p3",root))
            self.assertIsNone(export.btrfs_identity("/dev/disk/by-id/opaque",root))
        mounts="30 0 0:39 /@ / rw - btrfs /dev/nvme0n1p3 rw\n31 30 0:40 /@home /home rw - btrfs /dev/nvme0n1p3 rw"
        with patch.object(export,"disk_identity",return_value="btrfs:fixture"),patch.object(export,"volume",return_value=[1,2]) as v:
            self.assertIsNone(export.disks('{"root":"/","home":"/home"}',mounts))
            v.assert_called_once_with("/","30")
