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
VOLUME_FN=export.volume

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


    def test_btrfs_single_ssd_identity_declines_multiple_disks(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            ident="11111111-2222-3333-4444-555555555555"
            devices=root/ident/"devices"
            ssd=devices/"nvme0n1p3"
            ssd.mkdir(parents=True)
            (ssd/"dev").write_text("259:3")
            self.assertEqual(export.btrfs_member("/dev/nvme0n1p3",root),("259:3",root/ident))
            (devices/"sda1").mkdir()
            self.assertIsNone(export.btrfs_member("/dev/nvme0n1p3",root))
            self.assertIsNone(export.btrfs_member("/dev/disk/by-id/opaque",root))


class Volumes(unittest.TestCase):
    now=int(time.time())
    raw="30 0 259:3 /@ / rw - btrfs /dev/nvme0n1p3 rw\n31 30 8:1 / /media/one rw - ext4 /dev/sda1 rw\n32 30 8:17 / /media/two rw - ext4 /dev/sdb1 rw"
    config='{"SSD":"/","HDD one":"/media/one","HDD two":"/media/two"}'
    def setUp(self):
        self.identities={
            "/":export.Device("259:3","btrfs:abc","ssd","a"*64),
            "/media/one":export.Device("8:1","8:1","hdd","b"*64),
            "/media/two":export.Device("8:17","8:17","hdd","c"*64),
        }
        self.enterContext(patch.object(export,"identify",side_effect=lambda row,path,boot:self.identities.get(path)))
        self.enterContext(patch.object(export,"read_text",side_effect=lambda path,*_:self.raw if str(path).endswith("mountinfo") else "fixture-boot"))
        self.probe=self.enterContext(patch.object(export,"volume",side_effect=lambda path,id,mounts: {
             "/":[64*GB,128*GB],"/media/one":[900*GB,1000*GB],"/media/two":[1000*GB,4000*GB]}[path]))
    def collect(self,**kwargs):
        return export.disks(self.config,self.raw,now=self.now,**kwargs)
    def payload(self,rows,at=None):
        return dict(version=2,sampled_at=self.now if at is None else at,cpu=22,memory=None,network=None,pools=rows)
    def test_initial_n150_mixed_and_two_hdd_all_missing(self):
        rows,cache=self.collect()
        self.assertEqual([r["state"] for r in rows],["fresh","missing","missing"])
        self.assertEqual([r["power"] for r in rows],["unknown"]*3)
        self.probe.assert_called_once_with("/","30",export.mount_rows(self.raw))
        self.assertEqual(len(cache),1)
        doc=self.payload(rows)
        self.assertEqual(host_file.validate(doc,self.now),doc)
        admin,storage=host_file.project(doc,admin=True)
        self.assertEqual(admin["storage"]["aggregate_state"],"partial")
        self.assertEqual(admin["storage"]["used_percent"],50)
        self.assertEqual(storage["aggregate_state"],"partial")
        member,redacted=host_file.project(doc)
        self.assertEqual(redacted,{"pools":[]})
        self.assertEqual(member["storage_summary"],{"state":"partial","used_percent":50})
        self.assertNotIn("HDD one",str(member))
        self.config='{"HDD one":"/media/one","HDD two":"/media/two"}'
        self.probe.reset_mock()
        rows,_=self.collect()
        self.assertEqual([r["state"] for r in rows],["missing","missing"])
        self.probe.assert_not_called()
        self.assertIsNone(host_file.project(self.payload(rows),admin=True)[0]["storage"])

    def test_manual_capacity_standby_awake_unknown_and_independent_expiry(self):
        rows,cache=self.collect(manual=("HDD one","HDD two"))
        self.assertEqual([r["state"] for r in rows],["fresh"]*3)
        self.assertEqual([r["power"] for r in rows],["unknown"]*3)
        self.probe.reset_mock()
        self.now+=200
        feed={"b"*64:{"identity":"b"*64,"power":"standby","power_at":self.now},
              "c"*64:{"identity":"c"*64,"power":"active","power_at":self.now}}
        rows,cache=self.collect(cache=cache,feed=feed)
        self.assertEqual([r["state"] for r in rows],["fresh","cached","cached"])
        self.assertEqual([r["power"] for r in rows],["unknown","standby","active"])
        self.probe.assert_called_once_with("/","30",export.mount_rows(self.raw))
        sys,storage=host_file.project(self.payload(rows),admin=True)
        self.assertEqual(sys["storage"]["aggregate_state"],"cached")
        self.assertFalse(snapshot._build_alerts(storage["pools"],[]))
        self.assertEqual(rows[1]["sampled_at"],self.now-200)
        self.now+=export.CACHE_AGE+1
        rows,_=self.collect(cache=cache,feed=feed)
        self.assertEqual([r["state"] for r in rows],["fresh","missing","missing"])
        self.assertEqual([r["power"] for r in rows],["unknown"]*3)

    def test_replacement_unmount_denial_and_external_fresh_evidence(self):
        _,cache=self.collect(manual=("HDD one","HDD two"))
        self.identities["/media/one"]=export.Device("8:1","8:1","hdd","d"*64)
        self.identities.pop("/media/two")
        rows,updated=self.collect(cache=cache)
        self.assertEqual([r["state"] for r in rows],["fresh","missing","missing"])
        self.assertEqual(len(updated),1)
        feed={"d"*64:{"identity":"d"*64,"at":self.now,"counts":[90,100],"power":"active","power_at":self.now}}
        rows,updated=self.collect(cache=cache,feed=feed)
        self.assertEqual([r["state"] for r in rows],["fresh","fresh","missing"])
        self.assertEqual(rows[1]["counts"],[90,100])
        self.probe.side_effect=PermissionError
        rows,_=self.collect(cache=cache,feed=feed)
        self.assertEqual(rows[0]["state"],"cached")
        self.assertEqual(rows[1]["state"],"fresh")
        # No fresh systemwide total or alert for missing/replaced disk.
        self.assertEqual(rows[2]["state"],"missing")

    def test_missing_identity_prevents_caching_and_expired_projection(self):
        self.identities["/media/one"]=export.Device("8:1","8:1","hdd",None)
        rows,cache=self.collect(manual=("HDD one",))
        self.assertEqual(rows[1]["state"],"fresh")
        self.assertEqual(len(cache),1)
        rows,_=self.collect(cache=cache)
        self.assertEqual(rows[1]["state"],"missing")
        row=rows[0]
        doc=self.payload([row])
        with patch.object(host_file.time,"time",return_value=self.now+181):
            _,pools=host_file.project(doc,admin=True)
            self.assertEqual(pools["pools"][0]["measurement_state"],"cached")

    def test_private_cache_permissions(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"cache"
            export.publish({"x":1},p,mode=0o600)
            self.assertEqual(export.trusted_json(p,own=True),{"x":1})
            p.chmod(0o640)
            self.assertFalse(export.trusted_json(p,own=True))
            p.chmod(0o666)
            self.assertFalse(export.trusted_json(p))
            link=Path(tmp)/"link";link.symlink_to(p)
            self.assertFalse(export.trusted_json(link))


    def test_timer_opt_in_and_no_manual_wakeup_from_timer(self):
        with patch.object(export.os,"environ",{}),patch.object(export,"collect") as collect, \
             patch("sys.argv",["host_metrics.py","--timer"]):
            export.main()
            collect.assert_not_called()
        with patch("sys.argv",["host_metrics.py","--timer","--sample-volume","HDD one","--allow-spinup"]), \
             patch.object(export,"collect") as collect:
            with self.assertRaises(SystemExit):
                export.main()
            collect.assert_not_called()

    def test_duplicate_filesystem_does_not_block_other_disk(self):
        self.identities["/media/two"]=export.Device("8:1","8:1","hdd","c"*64)
        rows,_=self.collect()
        self.assertEqual([r["state"] for r in rows],["fresh","missing","duplicate"])
        self.probe.assert_called_once_with("/","30",export.mount_rows(self.raw))
        admin,storage=host_file.project(self.payload(rows),admin=True)
        self.assertEqual(admin["storage"]["aggregate_state"],"partial")
        self.assertEqual(len(storage["pools"]),3)


    def test_mount_replacement_stops_before_resolving_child(self):
        mounts=export.mount_rows(self.raw)
        with patch.object(export.os,"open",side_effect=[10,11,12]) as opens, \
             patch.object(export.os,"close"), \
             patch.object(export.os,"fstatvfs") as stats, \
             patch.object(export,"read_text",side_effect=["mnt_id: 30","mnt_id: 900"]):
            self.assertIsNone(VOLUME_FN("/media/one","31",mounts))
            # An unexpected mount on /media is detected before trying one.
            self.assertEqual(opens.call_count,2)
            stats.assert_not_called()

    def test_ntfs3_exact_root_automatic_memory_statfs_and_legacy_guard(self):
        self.raw=self.raw.replace("8:1 / /media/one rw - ext4","8:1 / /media/one rw - ntfs3").replace("8:17 / /media/two rw - ext4","8:17 / /media/two rw - ntfs3")
        rows,cache=self.collect()
        self.assertEqual([r["state"] for r in rows],["fresh","fresh","fresh"])
        self.assertEqual([r["power"] for r in rows],["unknown"]*3)
        self.assertEqual(len(cache),3)
        self.now+=60
        rows,_=self.collect(cache=cache)
        self.assertEqual([r["sampled_at"] for r in rows],[self.now]*3)
        self.raw=self.raw.replace("8:17 / /media/two","8:17 /bound /media/two")
        self.probe.reset_mock()
        rows,_=self.collect()
        self.assertEqual([r["state"] for r in rows],["fresh","fresh","missing"])
        self.assertEqual([c.args[0] for c in self.probe.call_args_list],["/","/media/one"])

    def test_ntfs3_beneath_hdd_ancestor_never_walked(self):
        self.raw=self.raw.replace("/media/two rw - ext4","/media/one/sub rw - ntfs3")
        self.config='{"sub":"/media/one/sub"}'
        self.identities["/media/one/sub"]=self.identities.pop("/media/two")
        rows,_=self.collect()
        self.assertEqual(rows[0]["state"],"missing")
        self.probe.assert_not_called()
