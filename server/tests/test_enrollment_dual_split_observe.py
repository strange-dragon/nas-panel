"""Static stopped-role readback contract with synthetic typed Docker bytes.

The production closed observer remains unmodified and no live Docker/native
process or credential is touched. This fixture checks rejection before any
future positive shared/app proof could be considered.
"""
import hashlib
import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
import enrollment_dual_split_observe as candidate
from app import enrollment_preflight as pf
import test_enrollment_dual_closed as fixture


class Inspect:
    def __init__(self,p,stopped=()):
        self.f=fixture.Inspect(p);self.p=p;self.stopped=set(stopped);self.roles=self.f.roles
        self.alter={};self.peer_alter=None;self.calls=[];self.iteration=0

    def cert(self,path):
        return self.f.cert(path)

    def __call__(self,args):
        self.calls.append(args)
        if args[0]=="info":
            self.iteration+=1
            return self.f(args)
        if args[0]=="network":
            raw=self.f(args).split("|")
            absent={self.roles[n]["cid"] for n in self.stopped}
            raw[-1]="".join(x+";" for x in raw[-1].split(";") if x and x.split("=")[0] not in absent)
            if self.peer_alter:raw=self.peer_alter(raw)
            return "|".join(raw)
        if args[-2]!=candidate.ROLE_FMT:return self.f(args)
        cid=args[-1];name,r=next((name,r) for name,r in self.roles.items() if r["cid"]==cid)
        down=name in self.stopped;links={}
        for n,ip in self.f.expected[cid].items():
            links["fixture-"+n[:6]]={"NetworkID":n,"IPAMConfig":{"IPv4Address":ip,"IPv6Address":"","LinkLocalIPs":None},
                                  "EndpointID":"" if down else hashlib.sha256((cid+n).encode()).hexdigest(),
                                  "IPAddress":"" if down else ip,"GlobalIPv6Address":""}
        f=[cid,r["image_id"],r["compose_project"],r["compose_service"],"false" if down else "true",
           "exited" if down else "running","0" if down else str(100+sorted(self.roles).index(name)),
           "false","false","0","2026-01-01T00:00:00Z","2026-01-01T00:00:01Z",json.dumps(links)]
        f.extend(self.f(["inspect","--type","container","--format",pf.RELAY_SHAPE_FMT,cid]).split("|"))
        if name in self.alter:self.alter[name](f,links)
        return "|".join(f)


class StaticIdentityOnly(unittest.TestCase):
    def observe(self,ins):
        return candidate.observe_static_closed(ins.p,read=ins,cert_check=ins.cert)

    def test_two_sided_known_stopped_or_both_down_remain_static_only(self):
        for relay in (True,False):
            for stopped in ((),("webmusic",),("qbittorrent",),("webmusic","qbittorrent")):
                with self.subTest(relay=relay,stopped=stopped):
                    ins=Inspect(fixture.policy(relay=relay),stopped)
                    out=self.observe(ins)
                    self.assertEqual(out["state"],"static_identity_only")
                    self.assertEqual(out["stopped_routes"],sorted(stopped))
                    self.assertFalse(out["installed"]);self.assertFalse(out["active"])
                    self.assertEqual(set(out),{"profile","state","installed","active","stopped_routes"})
                    self.assertEqual(ins.iteration,2)
                    self.assertTrue(all(a[0] in ("info","inspect","network") for a in ins.calls))

    def test_no_omission_for_unknown_target_or_static_drift_or_state(self):
        for stopped in ("webmusic","qbittorrent"):
            for field,value in ((0,"a"*64),(1,"sha256:"+"0"*64),(2,"other"),(5,"created"),(6,"3"),(7,"true"),(8,"true"),(13,"true")):
                with self.subTest(stopped=stopped,field=field):
                    ins=Inspect(fixture.policy(),[stopped]);ins.alter[stopped]=lambda f,l:f.__setitem__(field,value)
                    with self.assertRaises(ValueError):self.observe(ins)

    def test_stopped_unconfigured_or_present_endpoint_is_not_safe(self):
        for field,value in (("IPAMConfig",None),("IPAddress","172.99.0.8"),("EndpointID","a"*64),("NetworkID","a"*64)):
            ins=Inspect(fixture.policy(),["webmusic"])
            def alter(f,links):
                next(iter(links.values()))[field]=value;f[12]=json.dumps(links)
            ins.alter["webmusic"]=alter
            with self.subTest(field=field),self.assertRaises(ValueError):self.observe(ins)

    def test_shared_failure_and_unexpected_network_peer_or_geometry_denied(self):
        for name in ("haproxy","panel","authelia"):
            with self.subTest(shared=name),self.assertRaises(ValueError):
                self.observe(Inspect(fixture.policy(),[name]))
        ins=Inspect(fixture.policy(),["qbittorrent"])
        ins.peer_alter=lambda raw:raw[:-1]+[raw[-1]+"7"*64+"=172.99.0.8/24,;"]
        with self.assertRaises(ValueError):self.observe(ins)
        ins=Inspect(fixture.policy(),["webmusic"])
        ins.peer_alter=lambda raw:raw[:5]+['[{"Subnet":"172.99.0.0/24","Gateway":"172.99.0.1"}]']+raw[6:]
        with self.assertRaises(ValueError):self.observe(ins)

    def test_malformed_or_duplicate_json_cannot_be_classified_stopped(self):
        for bad in ('{"bad":','{"same":{},"same":{}}'):
            ins=Inspect(fixture.policy(),["webmusic"])
            ins.alter["webmusic"]=lambda f,links:f.__setitem__(12,bad)
            with self.assertRaises(ValueError):self.observe(ins)

    def test_disagreement_between_observations_denies_without_using_old_role(self):
        ins=Inspect(fixture.policy(),["webmusic"])
        def change(f,links):
            if ins.iteration==2:f[9]="1" # a changed process history snapshot
        ins.alter["webmusic"]=change
        with self.assertRaisesRegex(ValueError,"split_observation_changed"):self.observe(ins)
        with self.assertRaises(ValueError):candidate.observe_static_closed(ins.p,read=ins,cert_check=lambda path:"a"*64)



class KernelClosedReview(unittest.TestCase):
    def review(self,stopped,*,fail=False,overlap=False,restart=False):
        p=fixture.policy();ins=Inspect(p,stopped);seen=[]
        cid_pid={n:100+sorted(ins.roles).index(n) for n in ins.roles}
        with ExitStack() as stack:
            def mock(obj,key,value):
                return stack.enter_context(patch.object(obj,key,value))
            mock(candidate.os,"getresuid",lambda:(0,0,0))
            mock(candidate.pf,"docker",ins);mock(candidate.pf,"cert_sha",ins.cert)
            observed={}
            def stamp(pid):
                observed[pid]=observed.get(pid,0)+1
                return [pid,1000+pid+(1 if restart and observed[pid]>1 else 0)]
            mock(candidate,"process",stamp)
            mock(candidate.Path,"stat",lambda path:SimpleNamespace(st_ino=1 if overlap else int(str(path).split("/")[2])))
            mock(candidate.relay,"caps",lambda pid:None)
            def music(one,roles):
                self.assertNotIn("qbittorrent",roles);self.assertNotIn("webmusic",roles)
                self.assertEqual(roles["app"][0],cid_pid["webmusic"]);seen.append("music")
                if fail:raise ValueError("native_listener_unconfirmed")
                return ["music-shape-fixture"]
            mock(candidate.relay,"kernel_pin",music)
            def listener(pid,ip,port):
                self.assertEqual(pid,cid_pid["qbittorrent"]);seen.append("qbit")
                if fail:raise ValueError("native_listener_unconfirmed")
                return [ip,port,42,[[pid,1000+pid]]]
            mock(candidate.relay,"listener",listener)
            mock(candidate.relay,"_proc_read",lambda path,limit:"fixture")
            mock(candidate.relay,"native_route",lambda raw,net:["route-fixture"])
            mock(candidate.runtime,"_version_owner",lambda listening:[listening[3][0],"executable-fixture"])
            mock(candidate.runtime,"_udp_listener",lambda pid,ip,port,owner:[ip,port,owner])
            result=candidate.observe_kernel_closed(p)
        return result,seen

    def test_only_live_application_primitives_read_no_healthy_authorization(self):
        for stopped,present in (("webmusic","qbittorrent"),("qbittorrent","webmusic")):
            with self.subTest(stopped=stopped):
                out,seen=self.review([stopped])
                self.assertEqual(out,{"profile":candidate.PROFILE,"state":"kernel_shape_review_only","installed":False,
                                      "active":False,"stopped_routes":[stopped],"observed_app_shapes":[present]})
                self.assertTrue(seen)
                self.assertEqual(set(seen),{"qbit" if present=="qbittorrent" else "music"})
        out,seen=self.review(["webmusic","qbittorrent"])
        self.assertEqual(out["observed_app_shapes"],[]);self.assertFalse(seen)

    def test_namespace_overlap_or_unconfirmed_healthy_shape_is_refused(self):
        for stopped in ("webmusic","qbittorrent"):
            with self.subTest(stopped=stopped),self.assertRaises(ValueError):self.review([stopped],overlap=True)
            with self.subTest(stopped=stopped),self.assertRaisesRegex(ValueError,"native_listener_unconfirmed"):self.review([stopped],fail=True)
            with self.subTest(stopped=stopped),self.assertRaisesRegex(ValueError,"split_kernel_changed"):self.review([stopped],restart=True)


if __name__=="__main__":unittest.main()
