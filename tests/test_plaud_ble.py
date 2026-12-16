"""Test the production Plaud protocol with mocked BlueZ and synthetic keys and audio."""

import asyncio
import base64
import io
import json
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from test_integrations import LocalFixture
import config_utils as cu
import plaud_ble_protocol as protocol
import plaud_ble_worker as worker
from plaud_importer import imported_path

MAC = "AA:BB:CC:DD:EE:FF"
SERIAL = "8810123456789ABC"
RECORDING_ID = 1760000000


class Services:
    def __init__(self, *items):
        self.values = dict(items)

    def __iter__(self):
        return iter([SimpleNamespace(uuid=worker.SERVICE, characteristics=list(self.values.values()))])

    def get_characteristic(self, uuid):
        return self.values.get(uuid)


def char(uuid, *properties):
    return uuid, SimpleNamespace(uuid=uuid, properties=list(properties))


class FakeClient:
    def __init__(self):
        self.services = Services(char(worker.NOTIFY, "notify"), char(worker.WRITE, "write-without-response"),
                                 char(worker.uuid(0x2A19), "read"), char(worker.uuid(0x2A26), "read"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def read_gatt_char(self, characteristic):
        return b"\x5d" if characteristic.uuid == worker.uuid(0x2A19) else b"1.0.0"


class FakeRecorder(FakeClient):
    def __init__(self, key, audio, *, short_end_marker=False, drop_once_at=None):
        super().__init__()
        self.audio = audio
        self.short_end_marker = short_end_marker
        self.drop_once_at = drop_once_at
        self.sent = []
        self.counter = 20
        self.nonce, self.aad = b"N" * 12, b"A" * 12
        secret_key = b"K" * 32
        self.aead = ChaCha20Poly1305(secret_key)
        secret = secret_key + self.nonce + self.aad + self.aead.encrypt(self.nonce, b"PLAUD.AI", self.aad)
        self.secret = key.public_key().encrypt(secret, padding.PKCS1v15())

    async def start_notify(self, characteristic, notification):
        self.notify = notification

    def send(self, packet):
        self.counter += 1
        payload = struct.pack("<I", self.counter) + packet
        self.notify(None, self.aead.encrypt(self.nonce, payload, self.aad))

    async def write_gatt_char(self, characteristic, packet, *, response):
        if packet.startswith(b"\x10\xfe"):
            self.sent.append(protocol.RSA_SIGNATURE)
            if packet[3] == packet[2] - 1:
                for index in (2, 0, 1):
                    chunk = self.secret[index * 100:(index + 1) * 100]
                    self.notify(None, struct.pack("<HBB", protocol.RSA_SECRET, 3, index) + chunk)
            return
        raw = self.aead.decrypt(self.nonce, packet, self.aad)
        self.sent.append(protocol.command_id(raw[4:]))
        if self.sent[-1] == protocol.HANDSHAKE:
            assert raw[10:] == b"fixture-token".ljust(32, b"0")
            self.send(protocol.command(1, b"\0\x14\0\0\0\x01\0\0\x01"))
        elif self.sent[-1] == protocol.RECORDINGS:
            self.send(protocol.command(26, struct.pack("<IHHIIBB", 1700000000, 1, 0,
                                                        RECORDING_ID, len(self.audio), 0, 0)))
        elif self.sent[-1] == protocol.TRANSFER_START:
            sid, start, end = struct.unpack("<III", raw[7:])
            assert (sid, end) == (RECORDING_ID, len(self.audio))
            self.send(protocol.command(28, struct.pack("<IB", RECORDING_ID, 0)))
            for offset in range(start, len(self.audio), 100):
                if self.drop_once_at is not None and offset == self.drop_once_at:
                    self.drop_once_at = None
                    continue
                payload = self.audio[offset:offset + 100]
                self.send(struct.pack("<BIIB", 2, RECORDING_ID, offset, len(payload)) + payload)
                if offset == start and start == 0:
                    # Send a harmless duplicate chunk to verify deduplication.
                    self.send(struct.pack("<BIIB", 2, RECORDING_ID, offset, len(payload)) + payload)
            if self.short_end_marker:
                self.send(struct.pack("<BIIB", 2, RECORDING_ID, 0xFFFFFFFF, 1))
            else:
                self.send(struct.pack("<BIIBB", 2, RECORDING_ID, 0xFFFFFFFF, 1, 1))
        elif self.sent[-1] == protocol.TRANSFER_STOP:
            self.send(protocol.command(protocol.TRANSFER_STOP_RSP))
        else:
            raise AssertionError("Unexpected command sent to simulated recorder")


class PlaudBLETests(LocalFixture):
    def test_discovery_by_name_uuid_and_note_pro_advertisement(self):
        def advert(name, address, uuids, rssi, data=None):
            return (SimpleNamespace(name=name, address=address), SimpleNamespace(
                local_name=None, service_uuids=uuids, rssi=rssi, manufacturer_data=data or {}))

        fake_protocol = bytes.fromhex("0271030456010801088810123456789abc001400")
        scanner = SimpleNamespace(discover=AsyncMock(return_value={
            1: advert("Note Pro", MAC, [], -50, {0x005D: fake_protocol}),
            2: advert(None, "AA:11:22:33:44:55", [worker.SERVICE.upper()], -60),
            3: advert("Unrelated", "11:22:33:44:55:66", [], -20),
            4: advert("Nicebuild", "01:22:33:44:55:66", [], -70),
        }))
        result = asyncio.run(worker.discover(scanner=scanner))
        scanner.discover.assert_awaited_once_with(timeout=8.0, return_adv=True)
        self.assertEqual([item["name"] for item in result], ["Note Pro", "Plaud", "Nicebuild"])
        self.assertEqual(result[0]["protocol"], 20)
        self.assertEqual(result[0]["serial"], SERIAL)
        self.assertEqual(result[0]["manufacturer_data"], {"005d": fake_protocol.hex()})

    def test_inspect_standard_characteristics(self):
        result = asyncio.run(worker.inspect_device(MAC, client_factory=lambda *_a, **_k: FakeClient()))
        self.assertTrue(result["plaud_service"])
        self.assertTrue(result["plaud_control"])
        self.assertEqual(result["battery"], 93)
        self.assertEqual(result["firmware"], "1.0.0")

    def identity(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        source = self.root / "local-key.json"
        source.write_text(json.dumps({"serial": SERIAL, "bindingToken": "fixture-token", "privateKey": pem,
                                      "signature": base64.b64encode(b"S" * 256).decode()}))
        worker.import_identity(MAC, source)
        return key

    def test_key_validation_and_private_storage(self):
        with self.assertRaisesRegex(protocol.PlaudError, "JSON do vínculo") as missing:
            worker.load_identity(MAC)
        self.assertEqual(missing.exception.status, "needs_device_key")
        self.identity()
        self.assertEqual(worker.identity_path(MAC).stat().st_mode & 0o777, 0o600)
        self.assertEqual(worker.identity_path(MAC).parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(worker.load_identity(MAC).serial, SERIAL)
        with self.assertRaisesRegex(protocol.PlaudError, "bindingToken"):
            worker.validate_identity({"serial": SERIAL, "bindingToken": "Invalid whitespace"})
        with self.assertRaises(ValueError):
            worker.identity_path("../bad")

    def test_authenticated_list_pull_decrypt_and_deduplicate(self):
        key = self.identity()
        plain = io.BytesIO()
        protocol.wrap_mono_opus(io.BytesIO(b"\xb8" + b"\0" * 79), plain)
        audio = plain.getvalue()
        header = bytearray(512)
        struct.pack_into("<8sHH", header, 0, b"PLAUD.AI", 1, 512)
        header[128:144] = struct.pack("<I", 1) + b"N" * 12
        content_key = b"Y" * 32
        header[256:512] = key.public_key().encrypt(content_key, padding.PKCS1v15())
        stream = Cipher(algorithms.ChaCha20(content_key, bytes(header[128:144])), None).encryptor()
        wire_audio = bytes(header) + stream.update(audio) + stream.finalize()

        connections = []

        def factory(*_args, **_kwargs):
            client = FakeRecorder(key, wire_audio)
            connections.append(client)
            return client

        result = asyncio.run(worker.transfer(MAC, client_factory=factory))
        self.assertEqual(result["recordings"], [{"id": RECORDING_ID, "size": len(wire_audio), "imported": False}])
        result = asyncio.run(worker.transfer(MAC, [RECORDING_ID], self.output, client_factory=factory))
        self.assertEqual(result["errors"], [])
        target, = self.output.glob("*.ogg")
        self.assertEqual(target.read_bytes(), audio)
        self.assertIn(worker.recording_key(worker.load_identity(MAC), protocol.Recording(RECORDING_ID, len(wire_audio))),
                      cu.read_json(imported_path()))
        repeated = asyncio.run(worker.transfer(MAC, [RECORDING_ID], self.output, client_factory=factory))
        self.assertEqual(repeated, {"paths": [], "skipped": 1, "errors": []})
        self.assertNotIn(protocol.TRANSFER_START, connections[-1].sent)
        self.assertNotIn(30, connections[1].sent)
        self.assertEqual(len(list(self.output.iterdir())), 1)

    def test_short_end_marker_and_gap_resume(self):
        key = self.identity()
        plain = io.BytesIO()
        protocol.wrap_mono_opus(io.BytesIO(b"\xb8" + b"\0" * 79), plain)
        audio = plain.getvalue()
        header = bytearray(512)
        struct.pack_into("<8sHH", header, 0, b"PLAUD.AI", 1, 512)
        header[128:144] = struct.pack("<I", 1) + b"N" * 12
        content_key = b"Z" * 32
        header[256:512] = key.public_key().encrypt(content_key, padding.PKCS1v15())
        stream = Cipher(algorithms.ChaCha20(content_key, bytes(header[128:144])), None).encryptor()
        wire_audio = bytes(header) + stream.update(audio) + stream.finalize()

        clients = []

        def factory(*_args, **_kwargs):
            client = FakeRecorder(key, wire_audio, short_end_marker=True, drop_once_at=200)
            clients.append(client)
            return client

        result = asyncio.run(worker.transfer(MAC, [RECORDING_ID], self.output, client_factory=factory))
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["paths"]), 1)
        self.assertEqual((self.output / result["paths"][0]).read_bytes(), audio)
        self.assertIn(protocol.TRANSFER_STOP, clients[0].sent)
        self.assertEqual(clients[0].sent.count(protocol.TRANSFER_START), 2)
        self.assertNotIn(30, clients[0].sent)

    def test_crypto_rejects_tampering_and_replay(self):
        aead = ChaCha20Poly1305(b"K" * 32)
        nonce, aad = b"N" * 12, b"A" * 12
        cipher = protocol.PacketCipher(b"K" * 32 + nonce + aad + aead.encrypt(nonce, b"PLAUD.AI", aad))
        encrypted = aead.encrypt(nonce, struct.pack("<I", 8) + b"data", aad)
        self.assertEqual(cipher.decode(encrypted), b"data")
        self.assertIsNone(cipher.decode(encrypted))
        with self.assertRaisesRegex(protocol.PlaudError, "autenticação"):
            cipher.decode(encrypted[:-1] + bytes([encrypted[-1] ^ 1]))
