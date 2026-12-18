import asyncio
import unittest
from unittest.mock import patch
import httpx
from app import config
from app.integrations import detector, upstream


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks, slow=False):
        self.chunks = chunks
        self.slow = slow
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if self.slow:
                await asyncio.sleep(.05)
            yield chunk

    async def aclose(self):
        self.closed = True


class FakeTransport(httpx.AsyncBaseTransport):
    def __init__(self, stream, headers=None):
        self.stream = stream
        self.headers = headers or {}
        self.request = None

    async def handle_async_request(self, request):
        self.request = request
        return httpx.Response(200, headers=self.headers, stream=self.stream)


class UpstreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_pinned_ip_preserves_tls_sni_host_and_path(self):
        fake = FakeTransport(Stream([b"ok"]))
        transport = upstream.PinnedTransport(httpx.URL("https://nas.lan:8443"), "192.168.1.5", limit=10, inner=fake)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await client.get("https://nas.lan:8443/api?a=b")
            self.assertEqual(result.text, "ok")
            self.assertEqual(fake.request.url.host, "192.168.1.5")
            self.assertEqual(fake.request.url.query, b"a=b")
            self.assertEqual(fake.request.headers["host"], "nas.lan:8443")
            self.assertEqual(fake.request.extensions["sni_hostname"], "nas.lan")
            with self.assertRaises(httpx.RequestError):
                await client.get("https://other.lan:8443/api")
        self.assertTrue(fake.stream.closed)

    async def test_real_tls_pinned_connection_verifies_original_hostname(self):
        import datetime
        import ssl
        import tempfile
        from pathlib import Path
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "nas.test")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("nas.test")]), critical=False)
                .sign(key, hashes.SHA256()))
        with tempfile.TemporaryDirectory() as tmp:
            cert_path, key_path = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert_path, key_path)
            received = []
            async def serve(reader, writer):
                try:
                    request = await reader.readuntil(b"\r\n\r\n")
                    received.append(request)
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                    await writer.drain()
                finally:
                    writer.close()
                    await writer.wait_closed()
            server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=ctx)
            async with server:
                port = server.sockets[0].getsockname()[1]
                verify = ssl.create_default_context(cafile=str(cert_path))
                transport = upstream.PinnedTransport(httpx.URL(f"https://nas.test:{port}"), "127.0.0.1",
                    limit=100, inner=httpx.AsyncHTTPTransport(verify=verify, trust_env=False))
                async with httpx.AsyncClient(transport=transport) as client:
                    self.assertEqual((await client.get(f"https://nas.test:{port}/")).text, "ok")
                self.assertIn(f"host: nas.test:{port}".encode(), received[0].lower())
                wrong = upstream.PinnedTransport(httpx.URL(f"https://wrong.test:{port}"), "127.0.0.1",
                    limit=100, inner=httpx.AsyncHTTPTransport(verify=verify, trust_env=False))
                async with httpx.AsyncClient(transport=wrong) as client:
                    with self.assertRaises(httpx.ConnectError):
                        await client.get(f"https://wrong.test:{port}/")

    async def test_body_size_deadline_and_compression(self):
        cases = [(Stream([b"123", b"456"]), {}, 5, 1),
                 (Stream([b"1"], slow=True), {}, 5, .01),
                 (Stream([b"test"]), {"content-encoding": "gzip"}, 5, 1),
                 (Stream([b"test"]), {"content-length": "999"}, 5, 1)]
        for stream, headers, limit, deadline in cases:
            fake = FakeTransport(stream, headers)
            transport = upstream.PinnedTransport(httpx.URL("https://nas.lan"), "192.168.1.5",
                                                 limit=limit, deadline=deadline, inner=fake)
            async with httpx.AsyncClient(transport=transport) as client:
                with self.assertRaises(httpx.RequestError):
                    await client.get("https://nas.lan")
            self.assertTrue(stream.closed)

    async def test_dns_allowlist_and_mapped_loopback(self):
        for address in ("127.0.0.1", "::ffff:127.0.0.1", "169.254.169.254", "fd00:ec2::254"):
            with self.assertRaises(ValueError):
                detector.normalize_service_url(f"http://[{address}]" if ":" in address else f"http://{address}")
        with patch.object(config, "UPSTREAM_ALLOWED_CIDRS", ["192.168.1.0/24"]), \
             patch.object(upstream, "_resolve_and_check", return_value=["192.168.1.5", "10.0.0.7"]):
            with self.assertRaises(ValueError):
                await upstream.upstream_client("https://nas.lan", timeout=httpx.Timeout(1))

    async def test_plaintext_credentials_require_explicit_opt_in(self):
        with patch.object(config, "UPSTREAM_ALLOW_HTTP_CREDENTIALS", False):
            with self.assertRaises(ValueError):
                await upstream.upstream_client("http://nas.lan", timeout=httpx.Timeout(1), credentials=True)
