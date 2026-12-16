"""Read-only Plaud Note Pro protocol-20 reconnect and audio decoding.

Wire formats follow https://github.com/roopen219/plaude-archiver/blob/main/PLAUD_NOTE_PRO_PROTOCOL.md.
The recorder's existing binding is used as-is. Pairing and write operations
that modify device state (settings, binding, and deletion) are excluded.
"""

from __future__ import annotations

import asyncio
import shutil
import struct
import tempfile
import time
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305


class PlaudError(RuntimeError):
    def __init__(self, message: str, status: str = "protocol_error"):
        super().__init__(message)
        self.status = status


def device_key_error(message: str) -> PlaudError:
    return PlaudError(message, "needs_device_key")


HANDSHAKE = 1
SERIAL_CHECK = 2
RECORDINGS = 26
TRANSFER_START = 28
TRANSFER_TAIL = 29
TRANSFER_STOP = 29
TRANSFER_STOP_RSP = 30
DELETE_FILE = 30
DELETE_FILE_RSP = 31
RSA_SIGNATURE = 0xFE10
RSA_PAIR_REQUEST = 0xFE11
RSA_SECRET = 0xFE12
ECC_CHALLENGE = 0xFE30


@dataclass(frozen=True)
class Recording:
    id: int
    size: int


def command(opcode: int, args: bytes = b"") -> bytes:
    return struct.pack("<BH", 1, opcode) + args


def command_id(data: bytes) -> int | None:
    return struct.unpack_from("<H", data, 1)[0] if len(data) >= 3 and data[0] == 1 else None


def signature_frames(signature: bytes):
    total = (len(signature) + 99) // 100
    for index in range(total):
        yield struct.pack("<HBB", RSA_SIGNATURE, total, index) + signature[index * 100:(index + 1) * 100]


class PacketCipher:
    """Protocol-20 AEAD with the counters and nonce supplied by the vendor protocol."""

    def __init__(self, secret: bytes):
        if len(secret) != 80:
            raise device_key_error("O segredo recebido do Plaud tem um tamanho inesperado.")
        self._cipher = ChaCha20Poly1305(secret[:32])
        self._nonce = secret[32:44]
        self._aad = secret[44:56]
        self._sent = 1
        self._received = -1
        try:
            if self._cipher.decrypt(self._nonce, secret[56:], self._aad) == b"PLAUD.AI":
                return
        except InvalidTag:
            pass
        raise device_key_error("A chave local não autenticou a sessão Bluetooth do Plaud.")

    def encode(self, packet: bytes) -> bytes:
        self._sent += 1
        return self._cipher.encrypt(self._nonce, struct.pack("<I", self._sent) + packet, self._aad)

    def decode(self, data: bytes) -> bytes | None:
        try:
            packet = self._cipher.decrypt(self._nonce, data, self._aad)
        except InvalidTag as exc:
            raise PlaudError("O Plaud enviou um pacote Bluetooth que falhou na autenticação.") from exc
        if len(packet) < 5:
            raise PlaudError("Pacote Bluetooth truncado.")
        sequence, = struct.unpack_from("<I", packet)
        if sequence <= self._received:
            return None
        self._received = sequence
        return packet[4:]


class ReadSession:
    def __init__(self, client, notify, write):
        self.client = client
        self.notify = notify
        self.write = write
        self.queue = asyncio.Queue()
        self.cipher = None
        self.channels = 1
        self.ogg = False

    def _notification(self, _characteristic, data):
        self.queue.put_nowait(bytes(data))

    async def _send(self, packet: bytes) -> None:
        if self.cipher:
            packet = self.cipher.encode(packet)
        confirmed_write = "write-without-response" not in self.write.properties
        if len(packet) > getattr(self.write, "max_write_without_response_size", len(packet)):
            if "write" not in self.write.properties:
                raise PlaudError("O tamanho de pacote Bluetooth negociado é insuficiente para este Plaud.")
            confirmed_write = True
        await self.client.write_gatt_char(self.write, packet, response=confirmed_write)

    async def _receive(self, deadline: float) -> bytes:
        while True:
            packet = await asyncio.wait_for(self.queue.get(), deadline - time.monotonic())
            if self.cipher:
                packet = self.cipher.decode(packet)
            elif packet.startswith(struct.pack("<H", ECC_CHALLENGE)):
                raise PlaudError("O aparelho usa o protocolo 30 (ECC). A importação local deste firmware "
                                 "ainda precisa de suporte para a chave ECC.", "unsupported_protocol")
            if packet:
                return packet

    async def _reply(self, opcodes, deadline: float) -> bytes:
        while True:
            packet = await self._receive(deadline)
            if command_id(packet) in opcodes:
                return packet

    async def connect(self, identity) -> None:
        await self.client.start_notify(self.notify, self._notification)
        for frame in signature_frames(identity.signature):
            await self._send(frame)
        parts = {}
        total = None
        deadline = time.monotonic() + 15
        while total is None or len(parts) < total:
            message = await self._receive(deadline)
            if message.startswith(struct.pack("<H", RSA_PAIR_REQUEST)):
                raise device_key_error("O Plaud solicitou um novo vínculo. Importe as credenciais locais "
                                       "de um vínculo já existente neste aparelho.")
            if not message.startswith(struct.pack("<H", RSA_SECRET)):
                continue
            if len(message) < 5:
                raise PlaudError("Parte truncada do segredo de sessão.")
            count, index = message[2:4]
            if not count or index >= count or (total is not None and total != count):
                raise PlaudError("Partes incompatíveis do segredo de sessão.")
            total = count
            parts[index] = message[4:]
        encrypted = b"".join(parts[i] for i in range(total))
        if len(encrypted) != 256:
            raise PlaudError("O segredo RSA recebido do Plaud não tem 256 bytes.")
        try:
            secret = identity.key.decrypt(encrypted, padding.PKCS1v15())
        except ValueError as exc:
            raise device_key_error("A chave RSA local não corresponde à chave com que o Plaud foi vinculado.") from exc
        self.cipher = PacketCipher(secret)
        token = identity.token.encode("ascii").ljust(32, b"0")
        await self._send(command(HANDSHAKE, b"\x02\x00\x00" + token))
        response = await self._reply({HANDSHAKE, SERIAL_CHECK}, time.monotonic() + 15)
        if command_id(response) == SERIAL_CHECK:
            await self._send(command(HANDSHAKE, b"\x02\x00\x01" + token))
            response = await self._reply({HANDSHAKE}, time.monotonic() + 15)
        if len(response) < 12:
            raise PlaudError("O Plaud enviou uma resposta de identificação truncada.")
        if response[3] == 1:
            raise device_key_error("O Plaud recusou o bindingToken. Use o token do vínculo atual do aparelho.")
        if response[3] != 0:
            raise PlaudError(f"O Plaud recusou a sessão (status {response[3]}). Confira se ele está disponível.")
        version, = struct.unpack_from("<H", response, 4)
        if version != 20:
            raise PlaudError(f"O aparelho negociou o protocolo {version}. A transferência implementada usa o 20.",
                             "unsupported_protocol")
        self.channels = response[8]
        self.ogg = response[11] == 1

    async def recordings(self) -> list[Recording]:
        await self._send(command(RECORDINGS, struct.pack("<IIB", int(time.time()), 0, 0)))
        result = []
        deadline = time.monotonic() + 20
        while True:
            page = await self._reply({RECORDINGS}, deadline)
            if len(page) < 11 or (len(page) - 11) % 10:
                raise PlaudError("Lista de gravações truncada.")
            total, first = struct.unpack_from("<HH", page, 7)
            if first != len(result):
                raise PlaudError("O Plaud enviou uma página fora de ordem. Atualize a lista.")
            result.extend(Recording(*struct.unpack_from("<II", page, index))
                          for index in range(11, len(page), 10))
            if len(result) == total:
                return result
            if len(result) > total:
                raise PlaudError("A lista de gravações mudou durante a leitura.")

    async def delete_recording(self, recording_id: int) -> None:
        if self.cipher is None:
            raise PlaudError("Autentique o Plaud antes de apagar gravações.")
        await self._send(command(DELETE_FILE, struct.pack("<I", recording_id)))
        response = await self._reply({DELETE_FILE_RSP}, time.monotonic() + 15)
        if len(response) < 8:
            raise PlaudError("Resposta de exclusão truncada.")
        if response[7]:
            raise PlaudError(f"O Plaud recusou a exclusão (status {response[7]}).")
        if struct.unpack_from("<I", response, 3)[0] != recording_id:
            raise PlaudError("Resposta de exclusão para outra gravação.")

    def _drain_queue(self) -> None:
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _stop_transfer(self) -> None:
        try:
            await self._send(command(TRANSFER_STOP))
            await self._reply({TRANSFER_STOP_RSP}, time.monotonic() + 5)
        except (TimeoutError, PlaudError, OSError):
            pass
        self._drain_queue()

    async def _download_range(self, recording: Recording, offset: int, target) -> tuple[int, bool]:
        """Request bytes from `offset` to `recording.size`. Returns (new_offset, finished)."""
        self._drain_queue()
        await self._send(command(TRANSFER_START, struct.pack("<III", recording.id, offset, recording.size)))
        head = await self._reply({TRANSFER_START}, time.monotonic() + 15)
        if len(head) < 7 or struct.unpack_from("<I", head, 3)[0] != recording.id or (len(head) >= 8 and head[7]):
            raise PlaudError("O Plaud recusou a transferência desta gravação.")
        deadline = time.monotonic() + 20
        while True:
            packet = await self._receive(deadline)
            if command_id(packet) == TRANSFER_TAIL and len(packet) >= 9:
                if struct.unpack_from("<I", packet, 3)[0] == recording.id:
                    return offset, True
            if packet[0] != 2:
                continue
            if len(packet) < 10:
                raise PlaudError("Parte da gravação truncada.")
            item, position, length = struct.unpack_from("<IIB", packet, 1)
            if item != recording.id:
                continue
            if position == 0xFFFFFFFF:
                # End-of-stream marker: firmware may send 10 bytes ([02][sid][FFFFFFFF][code])
                # or 11 bytes ([02][sid][FFFFFFFF][len][code]). Completeness is verified by byte count.
                return offset, True
            data = packet[10:10 + length]
            if not length or len(data) != length:
                raise PlaudError(f"Transferência interrompida no byte {offset} da gravação. Tente novamente.")
            if position < offset:
                continue
            if position > offset:
                return offset, False
            if offset + length > recording.size:
                raise PlaudError(f"Transferência excedeu o tamanho esperado ({recording.size} bytes).")
            target.write(data)
            offset += length
            deadline = time.monotonic() + 20

    async def download(self, recording: Recording, target) -> None:
        if recording.size <= 0:
            raise PlaudError("O Plaud informou uma gravação vazia.")
        offset = 0
        restarts = 0
        progress_at_restart = 0
        while True:
            try:
                offset, finished = await self._download_range(recording, offset, target)
            except TimeoutError:
                finished = False
            if finished and offset == recording.size:
                target.seek(0)
                return
            if offset > recording.size:
                raise PlaudError(f"Transferência excedeu o tamanho esperado ({recording.size} bytes).")
            if offset > progress_at_restart:
                restarts = 0
                progress_at_restart = offset
            restarts += 1
            if restarts > 3:
                await self._stop_transfer()
                raise PlaudError(f"Transferência incompleta ({offset} de {recording.size} bytes). Tente novamente.")
            await self._stop_transfer()


def decrypt_payload(source, target, rsa_key) -> None:
    header = source.read(512)
    if len(header) != 512:
        raise PlaudError("Cabeçalho de áudio Plaud truncado.")
    version, size = struct.unpack_from("<HH", header, 8)
    if version != 1 or size != 512:
        raise PlaudError(f"Formato de áudio Plaud versão {version} ainda sem suporte.", "unsupported_protocol")
    try:
        key = rsa_key.decrypt(header[256:], padding.PKCS1v15())[-32:]
    except ValueError as exc:
        raise device_key_error("A chave RSA local não abriu a chave desta gravação.") from exc
    if len(key) != 32:
        raise device_key_error("A chave desta gravação tem tamanho inválido.")
    counter_and_nonce = header[128:144]
    segment, = struct.unpack_from("<I", header, 144)
    if segment > 65536:
        raise PlaudError("O tamanho do segmento de áudio é inválido.")
    if segment:
        nonce = b"\0" * 4 + counter_and_nonce[4:]
        while block := source.read(segment):
            cipher = Cipher(algorithms.ChaCha20(key, nonce), mode=None).decryptor()
            target.write(cipher.update(block) + cipher.finalize())
    else:
        cipher = Cipher(algorithms.ChaCha20(key, counter_and_nonce), mode=None).decryptor()
        while block := source.read(65536):
            target.write(cipher.update(block))
        target.write(cipher.finalize())
    target.seek(0)


def _ogg_crc_table() -> tuple[int, ...]:
    table = []
    for value in range(256):
        crc = value << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
        table.append(crc)
    return tuple(table)


OGG_CRC_TABLE = _ogg_crc_table()


def _ogg_crc(page: bytes) -> int:
    crc = 0
    for value in page:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ OGG_CRC_TABLE[(crc >> 24) ^ value]
    return crc


def ogg_page(packets: list[bytes], index: int, flags: int, granule: int) -> bytes:
    # Each supported Opus packet, or header packet, fits in one lacing value.
    header = struct.pack("<4sBBQIIIB", b"OggS", 0, flags, granule, 0x504C4144, index, 0, len(packets))
    page = bytearray(header + bytes(map(len, packets)) + b"".join(packets))
    struct.pack_into("<I", page, 22, _ogg_crc(page))
    return bytes(page)


def validate_ogg(audio) -> None:
    """Check container integrity before allowing a device copy to be removed."""
    audio.seek(0)
    serial = None
    index = 0
    end = False
    granule = 0
    while header := audio.read(27):
        if len(header) != 27 or not header.startswith(b"OggS\0") or end:
            raise PlaudError("Cabeçalho Ogg inválido.")
        flags, granule, page_serial, page_index, checksum, count = struct.unpack_from("<BQIIIB", header, 5)
        lacing = audio.read(count)
        body = audio.read(sum(lacing))
        if len(lacing) != count or len(body) != sum(lacing):
            raise PlaudError("Página Ogg truncada.")
        if index == 0:
            serial = page_serial
            if not flags & 2 or not body.startswith(b"OpusHead"):
                raise PlaudError("Cabeçalho Opus ausente.")
        if (page_serial != serial or page_index != index
                or _ogg_crc(header[:22] + b"\0" * 4 + header[26:] + lacing + body) != checksum):
            raise PlaudError("A sequência ou a soma de verificação Ogg é inválida.")
        index += 1
        end = bool(flags & 4)
    if not end or index < 3 or not 0 < granule < 0xFFFFFFFFFFFFFFFF:
        raise PlaudError("O áudio Ogg não tem um final completo.")


def wrap_mono_opus(source, target) -> None:
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, 312, 16000, 0, 0)
    tags = b"OpusTags" + struct.pack("<I", 10) + b"MeetingRec" + struct.pack("<I", 0)
    target.write(ogg_page([head], 0, 2, 0))
    target.write(ogg_page([tags], 1, 0, 0))
    index = 2
    granule = 0
    data = source.read(4000)
    if not data:
        raise PlaudError("O Plaud retornou um arquivo de áudio vazio.")
    while data:
        following = source.read(4000)
        if len(data) % 80:
            raise PlaudError("A gravação Opus termina com um quadro incompleto.")
        frames = [data[i:i + 80] for i in range(0, len(data), 80)]
        granule += len(frames) * 960
        target.write(ogg_page(frames, index, 0 if following else 4, granule))
        index += 1
        data = following


def decode_recording(source, target, key, channels: int, ogg: bool) -> None:
    with tempfile.TemporaryFile() as decrypted:
        encrypted = source.read(8) == b"PLAUD.AI"
        source.seek(0)
        if encrypted:
            decrypt_payload(source, decrypted, key)
            source = decrypted
        header = source.read(64)
        source.seek(0)
        if header.startswith(b"OggS") and b"OpusHead" in header:
            shutil.copyfileobj(source, target)
        elif not ogg and channels == 1:
            wrap_mono_opus(source, target)
        else:
            raise PlaudError("O áudio recebido não contém o cabeçalho Ogg/Opus esperado.")
