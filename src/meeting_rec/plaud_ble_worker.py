"""JSON worker for local BLE discovery, imports and explicit device deletion."""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import json
import os
import re
import struct
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from bleak.exc import BleakError
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

import config_utils as cu
from gdrive_sync import library_stem, relative_name
from plaud_importer import imported_path, prepare_destination
from plaud_ble_protocol import PlaudError, ReadSession, Recording, decode_recording, device_key_error, validate_ogg


def uuid(number: int) -> str:
    return f"{number:08x}-0000-1000-8000-00805f9b34fb"


SERVICE = uuid(0x1910)
ADVERTISED_SERVICE = uuid(0x504C)
NOTIFY = uuid(0x2BB0)
WRITE = uuid(0x2BB1)
DEVICE_FIELDS = {uuid(0x2A24): "model", uuid(0x2A26): "firmware",
                 uuid(0x2A25): "serial", uuid(0x2A19): "battery"}


def note_pro_details(manufacturer_data: dict) -> dict:
    # Linux Bleak has already stripped the two-byte company ID from the payload.
    payload = manufacturer_data.get(0x005D, b"")
    if len(payload) < 20 or (payload[0], payload[3], payload[8]) != (2, 4, 8):
        return {}
    project, = struct.unpack_from("<H", payload, 1)
    if project not in {881, 883}:
        return {}
    protocol, = struct.unpack_from("<H", payload, 18)
    return {"serial": bytes(payload[9:17]).hex().upper(), "protocol": protocol}


@dataclass(frozen=True)
class Identity:
    serial: str
    token: str
    signature: bytes
    key: RSAPrivateKey


def address_value(value: str) -> str:
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", value or ""):
        raise ValueError("Selecione um Plaud Bluetooth ou informe um endereço MAC válido.")
    return value.upper()


def identity_path(address: str) -> Path:
    return cu.STATE_DIR / "plaud_keys" / (address_value(address).replace(":", "-") + ".json")


def validate_identity(data: dict) -> Identity:
    if not isinstance(data, dict):
        raise device_key_error("O arquivo de credenciais precisa ser um objeto JSON.")
    serial = data.get("serial")
    token = data.get("bindingToken")
    signature = data.get("signature")
    private = data.get("privateKey")
    if not isinstance(serial, str) or not re.fullmatch(r"[a-zA-Z0-9-]{6,32}", serial):
        raise device_key_error("Informe o número de série do seu Plaud no campo serial.")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", token):
        raise device_key_error("Informe o bindingToken do vínculo atual do aparelho (até 32 caracteres ASCII).")
    if not isinstance(signature, str) or not 20 <= len(signature) <= 5500:
        raise device_key_error("O JSON precisa da assinatura local do número de série no campo signature (Base64).")
    if not isinstance(private, str) or not private or len(private) > 10000:
        raise device_key_error("O JSON precisa da chave RSA privada do vínculo no campo privateKey (PEM).")
    try:
        decoded = base64.b64decode("".join(signature.split()), validate=True)
        key = serialization.load_pem_private_key(private.encode(), password=None)
    except (ValueError, TypeError, binascii.Error, UnsupportedAlgorithm) as exc:
        raise device_key_error("A assinatura Base64 ou a chave privada PEM é inválida.") from exc
    if not decoded or not isinstance(key, RSAPrivateKey) or key.key_size != 2048:
        raise device_key_error("O protocolo 20 requer uma assinatura de série e uma chave privada RSA de 2048 bits.")
    return Identity(serial.upper(), token, decoded, key)


def read_identity_file(source: Path) -> dict:
    try:
        with source.open("r", encoding="utf-8") as handle:
            data = json.loads(handle.read(32769))
    except (OSError, ValueError) as exc:
        raise device_key_error("Não foi possível ler o JSON de credenciais do Plaud.") from exc
    if not isinstance(data, dict):
        raise device_key_error("O arquivo de credenciais precisa ser um objeto JSON.")
    return data


def import_identity(address: str, source: Path, token: str = "", serial: str = "") -> dict:
    """Accept an OpenPlod-style JSON or the prior archiver's local RSA credential directory."""
    source = source.expanduser()
    if source.is_dir():
        signatures = read_identity_file(source / "sn_signature.json")
        if not serial:
            raise device_key_error("Informe o número de série para selecionar a assinatura no diretório.")
        signature = next((value for key, value in signatures.items() if key.upper() == serial.upper()), None)
        try:
            with (source / "user_rsa_private.pem").open(encoding="utf-8") as handle:
                private = handle.read(10001)
        except OSError as exc:
            raise device_key_error("O diretório precisa do arquivo user_rsa_private.pem.") from exc
        data = {"serial": serial, "bindingToken": token, "signature": signature, "privateKey": private}
    else:
        data = read_identity_file(source)
    identity = validate_identity(data)
    target = identity_path(address)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.parent.chmod(0o700)
    cu.write_json_atomic(target, {field: data[field] for field in ("serial", "bindingToken", "signature", "privateKey")})
    return {"configured": True, "serial": identity.serial}


def load_identity(address: str) -> Identity:
    path = identity_path(address)
    if not path.is_file():
        raise device_key_error("Em Plaud → Importar credenciais locais, selecione o JSON do vínculo existente "
                               "(serial, bindingToken, signature e privateKey) ou o diretório com as chaves RSA.")
    if path.stat().st_mode & 0o077:
        raise device_key_error("O arquivo de credenciais Plaud precisa da permissão 0600.")
    return validate_identity(read_identity_file(path))


async def discover(timeout: float = 8.0, *, scanner=None) -> list[dict]:
    if scanner is None:
        from bleak import BleakScanner
        scanner = BleakScanner
    found = await scanner.discover(timeout=timeout, return_adv=True)
    devices = []
    for device, adv in found.values():
        names = (adv.local_name or "", device.name or "")
        services = [value.lower() for value in adv.service_uuids]
        if not {SERVICE, ADVERTISED_SERVICE}.intersection(services) and not any(
                re.search(r"plaud|note[\s_-]*pro|note[\s_-]*pin|nicebuild", name, re.I) for name in names):
            continue
        devices.append({"name": names[0] or names[1] or "Plaud", "address": device.address, "rssi": adv.rssi,
                        "service_uuids": services, "manufacturer_data": {
                            f"{company:04x}": bytes(value).hex() for company, value in adv.manufacturer_data.items()
                        }, **note_pro_details(adv.manufacturer_data)})
    return sorted(devices, key=lambda item: (-item["rssi"], item["address"]))


def plaud_characteristics(client):
    notify = client.services.get_characteristic(NOTIFY)
    write = client.services.get_characteristic(WRITE)
    if (notify is None or write is None or "notify" not in notify.properties or
            not {"write", "write-without-response"}.intersection(write.properties)):
        return None
    return notify, write


async def inspect_device(address: str, *, client_factory=None) -> dict:
    if client_factory is None:
        from bleak import BleakClient
        client_factory = BleakClient
    async with client_factory(address_value(address), timeout=15) as client:
        services = [{"uuid": service.uuid, "characteristics": [
            {"uuid": characteristic.uuid, "properties": list(characteristic.properties)}
            for characteristic in service.characteristics
        ]} for service in client.services]
        result = {"address": address, "plaud_service": any(s["uuid"] == SERVICE for s in services),
                  "plaud_control": bool(plaud_characteristics(client)), "services": services}
        result["is_plaud"] = result["plaud_service"] or result["plaud_control"]
        for field, name in DEVICE_FIELDS.items():
            characteristic = client.services.get_characteristic(field)
            if characteristic is None or "read" not in characteristic.properties:
                continue
            try:
                data = await asyncio.wait_for(client.read_gatt_char(characteristic), 4)
            except (TimeoutError, RuntimeError, OSError):
                continue
            except Exception as exc:
                from bleak.exc import BleakError
                if isinstance(exc, BleakError):
                    continue
                raise
            if data:
                result[name] = data[0] if name == "battery" else bytes(data).decode("utf-8", errors="replace").strip("\0 ")
    return result


def recording_key(identity: Identity, recording: Recording) -> str:
    return f"ble:{identity.serial}:{recording.id}:{recording.size}"


def publish_recording(audio, directory: Path, identity: Identity, recording: Recording) -> Path | None:
    """Publish complete audio and the dedup entry under the same library lock as folder imports."""
    key = recording_key(identity, recording)
    base = datetime.fromtimestamp(recording.id).strftime("%Y-%m-%d_%H-%M-%S_Plaud")
    with cu.state_lock("plaud"), cu.state_lock("library"):
        prepare_destination(directory)
        manifest = cu.read_json(imported_path()) or {}
        if key in manifest:
            return None
        stems = {library_stem(path) for path in directory.iterdir()}
        stem, index = base, 2
        while stem in stems:
            stem = f"{base}_{index}"
            index += 1
        target = directory / (stem + ".ogg")
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".plaud-") as spool:
            audio.seek(0)
            while block := audio.read(65536):
                spool.write(block)
            spool.flush()
            os.utime(spool.name, (recording.id, recording.id))
            os.fsync(spool.fileno())
            os.link(spool.name, target)
            manifest[key] = {"file": relative_name(target), "imported_at": datetime.now().isoformat(timespec="seconds")}
            try:
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                cu.write_json_atomic(imported_path(), manifest)
            except OSError:
                target.unlink()
                raise
        return target


async def transfer(address: str, ids: list[int] | None = None, output: Path | None = None, *,
                   client_factory=None, delete: bool = False, delete_after_pull: bool = False) -> dict:
    identity = load_identity(address)
    if client_factory is None:
        from bleak import BleakClient
        client_factory = BleakClient
    async with client_factory(address_value(address), timeout=20) as client:
        chars = plaud_characteristics(client)
        if chars is None:
            raise PlaudError("O aparelho não oferece os canais GATT Plaud 2BB0/2BB1.", "unsupported_gatt")
        serial_field = client.services.get_characteristic(uuid(0x2A25))
        if serial_field is not None and "read" in serial_field.properties:
            try:
                data = await asyncio.wait_for(client.read_gatt_char(serial_field), 4)
            except Exception:
                data = b""
            actual = bytes(data).decode("ascii", errors="replace").strip("\0 ").upper()
            if actual and actual != identity.serial:
                raise device_key_error("O número de série GATT não corresponde ao das credenciais locais.")
        link = ReadSession(client, *chars)
        await link.connect(identity)
        recordings = await link.recordings()
        manifest = cu.read_json(imported_path()) or {}
        if ids is None:
            return {"recordings": [{"id": rec.id, "size": rec.size,
                                    "imported": recording_key(identity, rec) in manifest}
                                   for rec in sorted(recordings, key=lambda rec: rec.id, reverse=True)]}
        selected = set(ids)
        unavailable = sorted(selected - {r.id for r in recordings})
        errors = [f"Gravação {item} indisponível no aparelho." for item in unavailable]
        deleted, kept = [], []

        async def erase(recording_id):
            try:
                await link.delete_recording(recording_id)
            except (PlaudError, TimeoutError, OSError, BleakError) as exc:
                errors.append(f"Exclusão de {recording_id}: {str(exc) or 'tempo limite excedido.'}")
            else:
                deleted.append(recording_id)

        paths, skipped = [], 0
        for rec in recordings:
            if rec.id not in selected:
                continue
            if delete:
                await erase(rec.id)
                continue
            if recording_key(identity, rec) in manifest:
                skipped += 1
                kept.append(rec.id)
                continue
            with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as audio:
                try:
                    await link.download(rec, source)
                except (PlaudError, TimeoutError, OSError, BleakError) as exc:
                    errors.append(f"Gravação {rec.id}: {str(exc) or 'tempo limite excedido.'}")
                    errors.append("A conexão foi interrompida. Atualize a lista para selecionar os itens restantes.")
                    break
                try:
                    decode_recording(source, audio, identity.key, link.channels, link.ogg)
                    if delete_after_pull:
                        validate_ogg(audio)
                    path = publish_recording(audio, output, identity, rec)
                    if path:
                        paths.append(str(path))
                        if delete_after_pull:
                            await erase(rec.id)
                    else:
                        skipped += 1
                        kept.append(rec.id)
                except (PlaudError, OSError, ValueError) as exc:
                    errors.append(f"Gravação {rec.id}: {exc}")
        result = {"paths": paths, "skipped": skipped, "errors": errors}
        if delete or delete_after_pull:
            result.update(deleted=deleted, failed=sorted(selected - set(deleted) - set(kept)), kept=kept)
        return result


async def dispatch(args: argparse.Namespace) -> dict:
    if args.command == "scan":
        return {"devices": await discover()}
    address = address_value(args.address)
    if args.command == "inspect":
        result = await inspect_device(address)
        if result["is_plaud"]:
            try:
                load_identity(address)
                result["needs_device_key"] = False
            except PlaudError as exc:
                result.update(needs_device_key=True, message=str(exc))
        return result
    if args.command == "import-key":
        from_context = json.load(sys.stdin) if args.context_stdin else {}
        if not isinstance(from_context, dict) or any(
                not isinstance(from_context.get(key, ""), str) for key in ("token", "serial")):
            raise device_key_error("O contexto das credenciais locais é inválido.")
        return import_identity(address, args.path, from_context.get("token", ""), from_context.get("serial", ""))
    if args.command == "list":
        return await transfer(address)
    if args.command == "delete":
        return await transfer(address, args.ids, delete=True)
    return await transfer(address, args.ids, args.output_dir.expanduser().absolute(),
                          delete_after_pull=args.delete_after_pull)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("scan")
    for name in ("inspect", "list", "pull", "delete", "import-key"):
        operation = commands.add_parser(name)
        operation.add_argument("--address", required=True)
        if name in {"pull", "delete"}:
            operation.add_argument("--ids", type=int, nargs="+", required=True)
        if name == "pull":
            operation.add_argument("--output-dir", type=Path, required=True)
            operation.add_argument("--delete-after-pull", action="store_true")
        if name == "import-key":
            operation.add_argument("--path", type=Path, required=True)
            operation.add_argument("--context-stdin", action="store_true")
    args = parser.parse_args()
    status = "ok"
    try:
        with cu.state_lock("plaud-ble", blocking=False):
            result = asyncio.run(dispatch(args))
    except BlockingIOError:
        status, result = "busy", {"message": "Já existe uma operação Bluetooth Plaud em andamento."}
    except PlaudError as exc:
        status, result = exc.status, {"message": str(exc)}
    except TimeoutError:
        status, result = "timeout", {"message": "O Plaud parou de responder. Acorde o aparelho e desconecte "
                                                 "o aplicativo no celular. Se persistir, confira o vínculo local."}
    except BleakError as exc:
        status, result = "bluetooth_error", {"message": f"Falha Bluetooth no BlueZ: {exc}"}
    except (OSError, ValueError, RuntimeError) as exc:
        status, result = "error", {"message": str(exc)}
    print(json.dumps({"status": status, "needs_device_key": status == "needs_device_key", **result}, ensure_ascii=False))
    return int(status not in {"ok", "needs_device_key"})


if __name__ == "__main__":
    raise SystemExit(main())
