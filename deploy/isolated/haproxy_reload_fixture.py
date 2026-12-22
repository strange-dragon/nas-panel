"""Actual HAProxy master CLI reload/rollback on a disposable loopback listener.
Requires only the already approved HAProxy 3.x binary; production uses an
operator-owned private Unix master socket, never exposed to the Panel.
"""
from __future__ import annotations
import os,pathlib,socket,subprocess,tempfile,time
import httpx

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]

def read_reload(port:int) -> bool:
    with socket.create_connection(("127.0.0.1",port),timeout=10) as s:
        s.settimeout(20)
        s.sendall(b"reload\n")
        buf=b""
        while True:
            data=s.recv(4096)
            if not data:break
            buf+=data
            if len(buf)>65536:raise RuntimeError("master reply too large")
        first=buf.splitlines()[0] if buf else b""
        if first==b"Success=1":return True
        if first==b"Success=0":return False
        raise RuntimeError("master reload status missing")

def run():
    binary=pathlib.Path(os.environ["NAS_TEST_HAPROXY"]).resolve()
    with tempfile.TemporaryDirectory(prefix="nas-haproxy-reload-") as tmp:
        p=pathlib.Path(tmp);cfg=p/"haproxy.cfg";web,master=port(),port()
        def config(body):
            return f"global\n    master-worker no-exit-on-failure\ndefaults\n    mode http\n    timeout connect 2s\n    timeout client 5s\n    timeout server 5s\nfrontend local\n    bind 127.0.0.1:{web}\n    http-request return status 200 content-type text/plain string {body}\n"
        def write(text):
            temp=p/"candidate";temp.write_text(text);os.replace(temp,cfg)
        def valid():
            return subprocess.run([str(binary),"-c","-f",str(cfg)],stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,timeout=10).returncode==0
        write(config("initial"));assert valid()
        proc=subprocess.Popen([str(binary),"-W","-db","-S",f"127.0.0.1:{master},level,admin",
            "-f",str(cfg)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            with httpx.Client(trust_env=False,timeout=5) as c:
                url=f"http://127.0.0.1:{web}/";deadline=time.monotonic()+12
                while time.monotonic()<deadline:
                    try:
                        if c.get(url).text=="initial":break
                    except httpx.HTTPError:pass
                    time.sleep(.1)
                else:raise RuntimeError("master worker did not start")
                write("invalid configuration\n");assert not valid()
                assert c.get(url).text=="initial","validation touched running config"
                write(config("updated"));assert valid()
                assert read_reload(master),"valid reload rejected"
                assert c.get(url).text=="updated"
                write("invalid configuration\n")
                assert not read_reload(master),"invalid config was reported successful"
                assert c.get(url).text=="updated","failed reload killed previous worker"
                write(config("initial"));assert valid()
                assert read_reload(master),"rollback reload rejected"
                assert c.get(url).text=="initial"
                print("PASS actual HAProxy master reload status, native validation, failed reload retains old worker, atomic rollback")
        finally:
            proc.terminate()
            try:proc.wait(5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
if __name__=="__main__":run()
