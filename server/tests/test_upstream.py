import asyncio
from contextlib import asynccontextmanager
import unittest
from unittest.mock import Mock, patch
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


_START = "connection.connect_tcp.started"
_FAIL = "connection.connect_tcp.failed"
_CONNECTED = "connection.connect_tcp.complete"
_PRIMARY = "192.0.2.1"
_ALTERNATE = "2001:db8::1"
_ORIGIN = httpx.URL("https://nas.test:8443")


class ScriptedTransport(httpx.AsyncBaseTransport):
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        return await next(self.steps)(request)


async def trace(request, *events):
    callback = request.extensions.get("trace")
    if callback:
        for event in events:
            await callback(event, {})


def dial_error(error, *events):
    async def fail(request):
        await trace(request, *events)
        raise error("synthetic", request=request)
    return fail


async def ok(request):
    await trace(request, _START, _CONNECTED)
    return httpx.Response(200, stream=Stream([b"ok"]))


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

    async def test_dual_stack_proven_tcp_failure_delivers_one_body_and_stays_pinned(self):
        seen_bodies = []
        admissions = 0

        class CountingBody(httpx.AsyncByteStream):
            async def __aiter__(self):
                seen_bodies.append(b"synthetic message")
                yield b"synthetic message"

        @asynccontextmanager
        async def admit():
            nonlocal admissions
            admissions += 1
            yield

        async def accept(request):
            self.assertEqual(b"".join([part async for part in request.stream]), b"synthetic message")
            return await ok(request)

        inner = ScriptedTransport(dial_error(httpx.ConnectError, _START, _FAIL), accept, ok)
        transport = upstream.PinnedTransport(_ORIGIN, _PRIMARY, alternate=_ALTERNATE, limit=10, inner=inner)
        with patch.object(upstream, "coordinator", return_value=Mock(upstream=admit)):
            async with httpx.AsyncClient(transport=transport) as client:
                first = await client.post("https://nas.test:8443/api", content=CountingBody())
                again = await client.get("https://nas.test:8443/next")
        self.assertEqual((first.text, again.text), ("ok", "ok"))
        self.assertEqual(admissions, 3)  # both physical dials plus the subsequent request
        self.assertEqual(seen_bodies, [b"synthetic message"])
        self.assertEqual([req.url.host for req in inner.requests], [_PRIMARY, _ALTERNATE, _ALTERNATE])
        self.assertTrue(all(req.headers["host"] == "nas.test:8443" and req.extensions["sni_hostname"] == "nas.test"
                            for req in inner.requests))

    async def test_concurrent_initial_requests_share_the_selected_address(self):
        dialing, release_dial = asyncio.Event(), asyncio.Event()

        async def first_failed(request):
            await trace(request, _START)
            dialing.set()
            await release_dial.wait()
            await trace(request, _FAIL)
            raise httpx.ConnectError("synthetic", request=request)

        inner = ScriptedTransport(first_failed, ok, ok)
        transport = upstream.PinnedTransport(_ORIGIN, _PRIMARY, alternate=_ALTERNATE, limit=10, inner=inner)
        async with httpx.AsyncClient(transport=transport) as client:
            first = asyncio.create_task(client.get("https://nas.test:8443/first"))
            await asyncio.wait_for(dialing.wait(), 1)
            second = asyncio.create_task(client.get("https://nas.test:8443/second"))
            try:
                await asyncio.sleep(0)
                self.assertEqual([req.url.host for req in inner.requests], [_PRIMARY])
            finally:
                release_dial.set()
                results = await asyncio.wait_for(asyncio.gather(first, second), 1)
        self.assertEqual([response.text for response in results], ["ok", "ok"])
        self.assertEqual([req.url.host for req in inner.requests], [_PRIMARY, _ALTERNATE, _ALTERNATE])

    async def test_non_dial_failures_never_select_alternate(self):
        cases = [
            (httpx.ConnectError, ()),
            (httpx.ConnectError, (_START, "future.unknown", _FAIL)),
            (httpx.ConnectError, (_START, _CONNECTED, "connection.start_tls.failed")),
            (httpx.ConnectError, (_START, "http11.send_request_headers.started", _FAIL)),
            (httpx.WriteError, (_START, _CONNECTED, "http11.send_request_headers.started")),
            (httpx.ReadTimeout, (_START, _CONNECTED, "http11.receive_response_headers.started")),
            (httpx.RemoteProtocolError, (_START, _CONNECTED)),
        ]
        for error, events in cases:
            with self.subTest(error=error, events=events):
                inner = ScriptedTransport(dial_error(error, *events), ok)
                transport = upstream.PinnedTransport(_ORIGIN, _PRIMARY, alternate=_ALTERNATE, limit=10, inner=inner)
                async with httpx.AsyncClient(transport=transport) as client:
                    with self.assertRaises(error):
                        await client.post("https://nas.test:8443/api", json={"fixture": True})
                self.assertEqual([request.url.host for request in inner.requests], [_PRIMARY])

    async def test_http_responses_are_never_retried_even_when_not_successful(self):
        for code in (401, 503):
            async def status(request):
                await trace(request, _START, _CONNECTED)
                return httpx.Response(code, stream=Stream([b"not ok"]))

            inner = ScriptedTransport(status)
            transport = upstream.PinnedTransport(_ORIGIN, _PRIMARY, alternate=_ALTERNATE, limit=10, inner=inner)
            async with httpx.AsyncClient(transport=transport) as client:
                self.assertEqual((await client.get("https://nas.test:8443/api")).status_code, code)
            self.assertEqual([request.url.host for request in inner.requests], [_PRIMARY])

    async def test_two_attempts_share_one_request_deadline_and_no_fallback_on_outer_timeout(self):
        async def slow_failure(request):
            await trace(request, _START)
            await asyncio.sleep(.13)
            await trace(request, _FAIL)
            raise httpx.ConnectTimeout("synthetic", request=request)

        async def block(request):
            await trace(request, _START)
            await asyncio.Event().wait()

        # Each phase in isolation is shorter than the deadline, but both exceed it.
        for first, expected in [(slow_failure, [_PRIMARY, _ALTERNATE]), (block, [_PRIMARY])]:
            with self.subTest(expected=expected):
                inner = ScriptedTransport(first, slow_failure)
                transport = upstream.PinnedTransport(_ORIGIN, _PRIMARY, alternate=_ALTERNATE, limit=10,
                                                     deadline=.22, inner=inner)
                async with httpx.AsyncClient(transport=transport) as client:
                    with self.assertRaisesRegex(httpx.RequestError, "upstream deadline exceeded"):
                        await client.get("https://nas.test:8443/api")
                self.assertEqual([request.url.host for request in inner.requests], expected)

    async def test_only_a_validated_opposite_family_is_offered_after_one_resolution(self):
        with patch.object(config, "UPSTREAM_ALLOWED_CIDRS", ["192.0.2.0/24", "2001:db8::/32"]), \
             patch.object(upstream, "_resolve_and_check", return_value=[
                 "2001:db8::1", "192.0.2.2", "::ffff:192.0.2.1", "192.0.2.1"]) as lookup, \
             patch.object(upstream, "PinnedTransport", wraps=upstream.PinnedTransport) as chosen:
            client = await upstream.upstream_client(str(_ORIGIN), timeout=httpx.Timeout(1))
            await client.aclose()
            lookup.assert_called_once_with("nas.test", 8443)
            chosen.assert_called_once_with(_ORIGIN, _PRIMARY, alternate=_ALTERNATE, limit=2 * 1024 * 1024)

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

    async def test_malformed_upstream_allowlist_fails_closed(self):
        with patch.object(config, "UPSTREAM_ALLOWED_CIDRS", ["not-a-network"]), \\
             patch.object(upstream, "_resolve_and_check", return_value=["192.168.1.5"]):
            with self.assertRaisesRegex(ValueError, "UPSTREAM_ALLOWED_CIDRS"):
                await upstream.upstream_client("https://nas.lan", timeout=httpx.Timeout(1))

    async def test_plaintext_credentials_require_explicit_opt_in(self):
        with patch.object(config, "UPSTREAM_ALLOW_HTTP_CREDENTIALS", False):
            with self.assertRaises(ValueError):
                await upstream.upstream_client("http://nas.lan", timeout=httpx.Timeout(1), credentials=True)
