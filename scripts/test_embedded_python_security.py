"""Check security fixes using the packaged Python interpreter and dependencies."""

import contextlib
import email.message
import hashlib
import http.client
import http.cookiejar
import http.cookies
import imaplib
import importlib.util
import io
import json
import os
import platform
import re
import shutil
import socket
import ssl
import stringprep
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

import jwt
from build._compat.tarfile import safe_extractall
from lxml import etree
from oauthlib.common import Request
from oauthlib.oauth2 import BearerToken, DeviceCodeGrant
from zeep import Client, xsd
from zeep.transports import Transport


class EmbeddedPythonSecurityTests(unittest.TestCase):
    def test_optional_json_extra_is_absent(self):
        from stackstate_checks.base.utils import common

        self.assertIsNone(importlib.util.find_spec("orjson"))
        with mock.patch.object(common, "read_file", return_value='{"name": "check", "values": [1, null, true]}'):
            self.assertEqual(
                common.load_json_from_file("check.json"),
                {"name": "check", "values": [1, None, True]},
            )

    def test_soap_client_with_packaged_dependencies(self):
        wsdl = b"""<?xml version="1.0"?>
<definitions xmlns="http://schemas.xmlsoap.org/wsdl/"
 xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/"
 xmlns:tns="urn:embedded-test" xmlns:xsd="http://www.w3.org/2001/XMLSchema"
 targetNamespace="urn:embedded-test">
 <message name="EchoInput"><part name="value" type="xsd:string"/></message>
 <message name="EchoOutput"><part name="value" type="xsd:string"/></message>
 <portType name="EchoPort">
  <operation name="Echo"><input message="tns:EchoInput"/><output message="tns:EchoOutput"/></operation>
 </portType>
 <binding name="EchoBinding" type="tns:EchoPort">
  <soap:binding style="rpc" transport="http://schemas.xmlsoap.org/soap/http"/>
  <operation name="Echo"><soap:operation soapAction="Echo"/>
   <input><soap:body use="literal" namespace="urn:embedded-test"/></input>
   <output><soap:body use="literal" namespace="urn:embedded-test"/></output>
  </operation>
 </binding>
 <service name="EchoService"><port name="EchoPort" binding="tns:EchoBinding">
  <soap:address location="https://example.invalid/soap"/>
 </port></service>
</definitions>"""
        transport = Transport()
        self.addCleanup(transport.session.close)
        client = Client(io.BytesIO(wsdl), transport=transport)
        reply = mock.Mock(status_code=200, headers={"Content-Type": "text/xml"})
        reply.content = b"""<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
<s:Body><EchoResponse xmlns="urn:embedded-test"><value>hello</value></EchoResponse></s:Body>
</s:Envelope>"""
        with mock.patch.object(transport, "post", return_value=reply) as post:
            self.assertEqual(client.service.Echo("hello"), "hello")
        self.assertEqual(post.call_args.args[0], "https://example.invalid/soap")
        request = etree.fromstring(post.call_args.args[1])
        self.assertEqual(request.find(".//value").text, "hello")
        self.assertIsInstance(client.get_type("xsd:string"), xsd.String)

    def test_socket_rejects_null_bytes(self):
        for host in ("127.0.0.1\0.invalid", b"127.0.0.1\0.invalid"):
            with self.subTest(host=host), self.assertRaises((ValueError, UnicodeError)):
                socket.getaddrinfo(host, 80)
        for port in ("80\0ignored", b"80\0ignored"):
            with self.subTest(port=port), self.assertRaises(ValueError):
                socket.getaddrinfo("127.0.0.1", port)
        self.assertTrue(socket.getaddrinfo("127.0.0.1", 80, flags=socket.AI_NUMERICHOST))

    def test_http_response_framing(self):
        def response(headers, body):
            connection = mock.Mock()
            connection.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n" + body)
            result = http.client.HTTPResponse(connection)
            result.begin()
            self.addCleanup(result.close)
            return result

        for length in (b"+5", b"5_0", b"5 0"):
            with self.subTest(length=length):
                result = response(b"Content-Length: " + length + b"\r\n", b"hello")
                self.assertIsNone(result.length)
                self.assertEqual(result.read(), b"hello")
        result = response(b"Content-Length: 5 \t\r\n", b"helloextra")
        self.assertEqual(result.length, 5)
        self.assertEqual(result.read(), b"hello")
        for lengths in (
            b"Content-Length: 5\r\nContent-Length: 6\r\n",
            b"Content-Length: 5, 6\r\n",
            b"Content-Length: 5\r\nContent-Length: 5, 6\r\n",
        ):
            with self.subTest(lengths=lengths):
                with self.assertRaisesRegex(http.client.HTTPException, "conflicting Content-Length"):
                    response(lengths, b"helloextra")
        for lengths in (
            b"Content-Length: 5\r\ncontent-length:\t5 \r\n",
            b"Content-Length: 5,\t5 \r\n",
            b"Content-Length: 5\r\nContent-Length: 5, 5\r\n",
        ):
            with self.subTest(lengths=lengths):
                result = response(lengths, b"helloextra")
                self.assertEqual(result.length, 5)
                self.assertEqual(result.read(), b"hello")
        # Transfer-Encoding takes precedence over Content-Length.
        result = response(
            b"Transfer-Encoding: chunked\r\nContent-Length: 5\r\nContent-Length: 6\r\n",
            b"5\r\nhello\r\n0\r\n\r\n",
        )
        self.assertEqual(result.read(), b"hello")
        for size in (b"-5", b"+5", b"0x5", b"1_f", b" 5"):
            with self.subTest(size=size):
                result = response(b"Transfer-Encoding: chunked\r\n", size + b"\r\nhello\r\n0\r\n\r\n")
                with self.assertRaises(http.client.IncompleteRead):
                    result.read()
        result = response(b"Transfer-Encoding: chunked\r\n", b"5\r\nhello\r\n0\r\n\r\n")
        self.assertEqual(result.read(), b"hello")

    def test_cookie_expiry_obeys_domain_policy(self):
        jar = http.cookiejar.CookieJar()

        def receive(host, cookie):
            headers = email.message.Message()
            headers["Set-Cookie"] = cookie
            response = mock.Mock()
            response.info.return_value = headers
            jar.extract_cookies(response, urllib.request.Request(f"https://{host}/"))

        receive("www.victim.test", "session=retained; Domain=.victim.test; Path=/")
        for expiry in ("Max-Age=0", "Expires=Thu, 01 Jan 1970 00:00:00 GMT"):
            with self.subTest(expiry=expiry):
                receive("www.attacker.test", f"session=x; Domain=.victim.test; Path=/; {expiry}")
                self.assertEqual([cookie.value for cookie in jar], ["retained"])
        receive("www.victim.test", "session=x; Domain=.victim.test; Path=/; Max-Age=0")
        self.assertEqual(len(jar), 0)

    def test_cookie_attributes_reject_separators(self):
        for attribute in http.cookies.Morsel._reserved:
            if attribute == "comment":
                continue
            with self.subTest(attribute=attribute):
                morsel = http.cookies.Morsel()
                with self.assertRaises(http.cookies.CookieError):
                    morsel[attribute] = "value; SameSite=None"
                with self.assertRaises(http.cookies.CookieError):
                    morsel.update({attribute: "value; SameSite=None"})
        cookie = http.cookies.SimpleCookie()
        cookie["session"] = "value"
        cookie["session"]["samesite"] = "Strict"
        cookie["session"]["comment"] = "a;b"
        self.assertIn("SameSite=Strict", cookie.output())
        self.assertIn(r'Comment="a\073b"', cookie.output())

    def test_imap_starttls_discards_plaintext_state(self):
        # Exercise the installed 3.13 implementation without an external server.
        client = object.__new__(imaplib.IMAP4)
        client.state = "NONAUTH"
        client.capabilities = ("IMAP4REV1", "STARTTLS")
        client._tls_established = False
        client.host = "imap.example.invalid"
        client.sock = mock.Mock()
        plaintext_socket = client.sock
        client.untagged_responses = {"EXISTS": [b"3"], "FLAGS": [b"\\Injected"]}
        client._simple_command = mock.Mock(return_value=("OK", [None]))
        client._get_capabilities = mock.Mock()
        context = mock.Mock()
        self.assertEqual(client.starttls(context), ("OK", [None]))
        self.assertEqual(client.untagged_responses, {})
        context.wrap_socket.assert_called_once_with(plaintext_socket, server_hostname=client.host)
        self.assertTrue(client._tls_established)

    def test_archive_cli_avoids_extracted_module_import(self):
        # Extract a harmless canary, then trigger a lazy traceback import with
        # a CRC error. The extracted module must never execute.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "input.zip"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
                output.writestr("traceback.py", "open('canary', 'w').write('executed')\n")
                output.writestr("broken", b"unique-content-to-corrupt")
            archive.write_bytes(
                archive.read_bytes().replace(b"unique-content-to-corrupt", b"changed-content-to-break!")
            )
            result = subprocess.run(
                [sys.executable, "-E", "-m", "zipfile", "-e", str(archive), "."],
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((root / "traceback.py").is_file())
            self.assertIn("Bad CRC-32", result.stderr)
            self.assertFalse((root / "canary").exists(), result.stderr)

    def test_oauth_device_flow_requires_valid_device_code(self):
        # CVE-2026-49272: knowing a valid client ID must not bypass device
        # authorization. Exercise the packaged library with an accepted client.
        for code, error in ((None, "invalid_request"), ("bogus", "invalid_grant")):
            with self.subTest(device_code=code):
                validator = mock.MagicMock()
                validator.validate_device_code.return_value = False
                request = Request(
                    "https://example.invalid/token",
                    http_method="POST",
                    body="grant_type=urn:ietf:params:oauth:grant-type:device_code&client_id=client",
                )
                request.client = mock.Mock(client_id="client")
                request.device_code = code
                grant = DeviceCodeGrant(validator)
                _, body, status = grant.create_token_response(request, BearerToken(validator))
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"], error)
                validator.save_token.assert_not_called()
                if code is None:
                    validator.validate_device_code.assert_not_called()
                else:
                    validator.validate_device_code.assert_called_once_with("client", code, request)

    @unittest.skipUnless(
        os.name == "posix" and shutil.rmtree.avoids_symlink_attacks,
        "requires POSIX fd-based directory removal",
    )
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "requires a non-root user")
    def test_runtime_maintenance(self):
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / "file1"
            target.write_bytes(b"outside")
            before = target.stat()
            directory = tempfile.TemporaryDirectory()
            original = Path(directory.name) / "dir1"
            moved = Path(directory.name) / "dir1_moved"
            original.mkdir()
            (original / "file1").write_bytes(b"inside")
            original.chmod(0o500)
            unlink = os.unlink
            raced = False

            def replace_on_permission_error(path, *, dir_fd=None):
                nonlocal raced
                try:
                    return unlink(path, dir_fd=dir_fd)
                except PermissionError:
                    if not original.is_symlink():
                        original.chmod(0o700)
                        original.rename(moved)
                        original.symlink_to(outside, target_is_directory=True)
                        raced = True
                    raise

            try:
                with mock.patch("os.unlink", replace_on_permission_error), contextlib.suppress(OSError):
                    directory.cleanup()
                self.assertTrue(raced, "runtime check must execute")
                self.assertTrue(target.is_file(), "runtime check must preserve the fixture")
                self.assertEqual(target.read_bytes(), b"outside")
                after = target.stat()
                self.assertEqual((after.st_mode, after.st_mtime_ns), (before.st_mode, before.st_mtime_ns))
            finally:
                if original.is_symlink():
                    original.unlink()
                    moved.rename(original)
                if original.exists():
                    original.chmod(0o700)
                directory.cleanup()

    def test_jwt_options_reuse_preserves_claim_verification(self):
        # CVE-2026-103001: an unsigned inspection must not mutate reusable
        # options and disable expiry checking on a later verified decode.
        secret = 'embedded-python-security-test-key'
        token = jwt.encode({'exp': 1}, secret, algorithm='HS256')
        options = {'verify_signature': False}
        self.assertEqual(jwt.decode(token, options=options), {'exp': 1})
        self.assertEqual(options, {'verify_signature': False})
        options['verify_signature'] = True
        with self.assertRaises(jwt.ExpiredSignatureError):
            jwt.decode(token, secret, algorithms=['HS256'], options=options)

    def test_idna_uses_unicode_3_2_case_folding(self):
        cases = (
            ("\N{CHEROKEE LETTER A}\N{CHEROKEE LETTER A}", b"xn--58da"),
            ("\N{GEORGIAN CAPITAL LETTER AN}.", b"xn--7md."),
            ("\N{CYRILLIC LETTER PALOCHKA}.example", b"xn--d5a.example"),
            ("\N{ROMAN NUMERAL REVERSED ONE HUNDRED}.example.", b"xn--q5g.example."),
        )
        for name, encoded in cases:
            with self.subTest(name=name):
                self.assertEqual(name.encode("idna"), encoded)
        self.assertEqual("example.invalid".encode("idna"), b"example.invalid")

    def test_linked_openssl_carries_3_5_10_fixes(self):
        name, version = ssl.OPENSSL_VERSION.split()[:2]
        self.assertEqual(name, "OpenSSL")
        self.assertGreaterEqual(tuple(map(int, version.split("."))), (3, 5, 10))

    def test_embedded_krb5_carries_kdb_log_fix(self):
        # CVE-2025-24528 is fixed from krb5 1.22; libkrb5 does not export its brand symbol.
        library = Path(sys.executable).resolve().parents[1] / "lib" / "libkrb5.so.3"
        brand = re.search(rb"KRB5_BRAND: \S+ (\d+)\.(\d+)(?:\.(\d+))?", library.read_bytes())
        self.assertIsNotNone(brand)
        self.assertGreaterEqual(tuple(int(part or 0) for part in brand.groups()), (1, 22, 3))

    def test_tarfile_hardlink_relocation(self):
        # CPython gh-157190's test_sneaky_hardlink_relocation, also exercised
        # through the packaged build frontend's extraction wrapper.
        for extraction in ("data", "tar", "build.safe_extractall"):
            with self.subTest(extraction=extraction), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                outside = root / "escape"
                outside.write_bytes(b"outside")
                before = outside.stat()
                destination = root / "dest"
                destination.mkdir()
                archive = io.BytesIO()
                with tarfile.open(fileobj=archive, mode="w") as tar:
                    member = tarfile.TarInfo("a/escape")
                    member.size = len(b"decoy")
                    tar.addfile(member, io.BytesIO(b"decoy"))
                    member = tarfile.TarInfo("a/b/s")
                    member.type = tarfile.SYMTYPE
                    member.linkname = "../escape"
                    tar.addfile(member)
                    member = tarfile.TarInfo("s")
                    member.type = tarfile.LNKTYPE
                    member.linkname = "a/b/s"
                    tar.addfile(member)
                archive.seek(0)
                with tarfile.open(fileobj=archive) as tar:
                    if extraction == "build.safe_extractall":
                        safe_extractall(tar, destination)
                    else:
                        tar.extractall(destination, filter=extraction)
                self.assertEqual((destination / "a/escape").read_bytes(), b"decoy")
                self.assertTrue((destination / "a/b/s").is_symlink())
                self.assertFalse((destination / "s").is_symlink())
                self.assertEqual((destination / "s").read_bytes(), b"decoy")
                self.assertEqual(outside.read_bytes(), b"outside")
                after = outside.stat()
                self.assertEqual((after.st_mode, after.st_mtime_ns), (before.st_mode, before.st_mtime_ns))


if __name__ == "__main__":
    print(sys.version)
    print(platform.machine())
    for imported in (stringprep, tarfile):
        module = Path(imported.__file__)
        print(f"{module}: {hashlib.sha256(module.read_bytes()).hexdigest()}")
    unittest.main(verbosity=2)
