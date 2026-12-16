"""JSON-only command line program run in the MeetingRec virtualenv."""

from __future__ import annotations

import argparse
import contextlib
import json
import mimetypes
import os
import sys
from pathlib import Path

import config_utils as cu
import gdrive_sync as drive

SCOPES = ["https://www.googleapis.com/auth/drive"]
SERVICE = "meeting-rec-studio"
TOKEN_KEY = "gdrive_oauth_token"


def client_path():
    return cu.STATE_DIR / "gdrive_client.json"


def token_path():
    return cu.STATE_DIR / "gdrive_token.json"


def import_client(path: Path) -> dict:
    client = cu.read_json(path)
    installed = (client or {}).get("installed")
    if not isinstance(installed, dict) or not all(installed.get(k) for k in (
            "client_id", "client_secret", "auth_uri", "token_uri")):
        raise ValueError("Selecione o JSON de um cliente OAuth 2.0 do tipo Aplicativo para computador.")
    if (installed["auth_uri"] != "https://accounts.google.com/o/oauth2/auth"
            or installed["token_uri"] != "https://oauth2.googleapis.com/token"):
        raise ValueError("O JSON deve usar os endpoints oficiais do Google.")
    cu.write_json_atomic(client_path(), client)
    return {"client": True}


def store_token(data: str) -> None:
    import keyring

    try:
        keyring.set_password(SERVICE, TOKEN_KEY, data)
    except Exception:
        cu.write_text_atomic(token_path(), data)
    else:
        token_path().unlink(missing_ok=True)


def load_token() -> dict | None:
    import keyring

    fallback = cu.read_json(token_path())
    if fallback:
        return fallback
    try:
        data = keyring.get_password(SERVICE, TOKEN_KEY)
        return json.loads(data) if data else None
    except Exception:
        return None


def credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    data = load_token()
    if not data:
        raise ValueError("Conecte sua conta Google em Preferências.")
    creds = Credentials.from_authorized_user_info(data, SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except Exception as exc:
            raise ValueError("Renove a conexão do Google Drive em Preferências.") from exc
        store_token(creds.to_json())
    return creds


def service_for(creds):
    import google_auth_httplib2
    import httplib2
    from googleapiclient.discovery import build

    http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=45))
    return build("drive", "v3", http=http, cache_discovery=False)


def connect() -> dict:
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not client_path().is_file():
        raise ValueError("Importe as credenciais do cliente Google primeiro.")
    flow = InstalledAppFlow.from_client_secrets_file(str(client_path()), SCOPES, autogenerate_code_verifier=True)
    creds = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=180, prompt="consent",
                                  authorization_prompt_message=None,
                                  success_message="Autorização recebida. Volte ao MeetingRec Studio.")
    user = service_for(creds).about().get(fields="user(emailAddress)").execute(num_retries=2)
    email = user["user"]["emailAddress"]
    previous = cu.load_config()["gdrive_account_email"]
    store_token(creds.to_json())
    changes = {"gdrive_account_email": email}
    if previous != email:
        changes.update(gdrive_enabled=False, gdrive_folder_id="", gdrive_folder_name="", gdrive_folder_path="")
    cu.update_config(changes)
    return {"connected": True, "email": email}


def disconnect() -> dict:
    import keyring

    cu.update_config({"gdrive_enabled": False, "gdrive_account_email": "", "gdrive_folder_id": "",
                      "gdrive_folder_name": "", "gdrive_folder_path": ""})
    token_path().unlink(missing_ok=True)
    try:
        keyring.delete_password(SERVICE, TOKEN_KEY)
    except keyring.errors.PasswordDeleteError:
        pass
    except Exception as exc:
        raise ValueError("A sincronização foi desativada. Desbloqueie o chaveiro para remover o token.") from exc
    return {"connected": False}


def media_for(source, path: Path):
    from googleapiclient.http import MediaIoBaseUpload

    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return MediaIoBaseUpload(source, mimetype=mime, resumable=True, chunksize=8 * 1024 * 1024)


def run_sync(stem: str | None) -> dict:
    config = cu.load_config()
    folder, email = config["gdrive_folder_id"], config["gdrive_account_email"]
    if not (config["gdrive_enabled"] and folder and email):
        raise ValueError("Conecte uma conta e selecione uma pasta do Google Drive.")
    status = {"pid": os.getpid(), "stem": stem}
    cu.write_json_atomic(cu.SYNCING_PATH, status)
    cu.SYNC_ERROR_PATH.unlink(missing_ok=True)
    try:
        service = service_for(credentials())
        manifest = drive.read_manifest()
        stats = dict(uploaded=0, updated=0, skipped=0, failed=0)
        directory = Path(config["output_dir"]).expanduser().resolve()
        for local in [directory, *sorted(p for p in directory.iterdir() if drive.visible_folder(p))]:
            prefix = "" if local == directory else local.name + "/"
            if stem is not None and Path(stem).parent != Path(prefix):
                continue
            parent = folder
            parent_error = None
            if prefix:
                try:
                    parent = drive.ensure_subfolder(service, folder, local.name)
                except Exception as exc:
                    parent_error = exc
            paths = [p for p in sorted(local.iterdir()) if drive.eligible(p, config["gdrive_sync_audio"])
                     and (stem is None or prefix + drive.library_stem(p) == stem)]
            if parent_error and not paths:
                stats["failed"] += 1
            for path in paths:
                key = prefix + path.name
                try:
                    if parent_error:
                        raise parent_error
                    result = drive.sync_file(service, path, folder, email, manifest, media_for,
                                             key=key, parent=parent)
                    stats[result] += 1
                except Exception as exc:
                    entry = manifest.get(key, {})
                    if entry.get("folder_id") != folder or entry.get("account") != email:
                        entry = {}
                    entry.update(folder_id=folder, account=email, error=error_message(exc))
                    manifest[key] = entry
                    cu.write_json_atomic(drive.manifest_path(), manifest)
                    stats["failed"] += 1
        return stats
    except Exception as exc:
        cu.write_json_atomic(cu.SYNC_ERROR_PATH, {"stem": stem, "error": error_message(exc)})
        raise
    finally:
        cu.SYNCING_PATH.unlink(missing_ok=True)


def error_message(exc: Exception) -> str:
    if isinstance(exc, ValueError) and type(exc) is ValueError:
        return str(exc)
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status:
        return f"O Google Drive retornou HTTP {status}. Confira o acesso à pasta e à conta selecionada."
    return f"Falha ao acessar o Google Drive ({type(exc).__name__})."


def handle(args: argparse.Namespace) -> dict:
    if args.command == "auth-status":
        email = cu.load_config()["gdrive_account_email"]
        return {"connected": bool(email and load_token()), "email": email, "client": client_path().is_file()}
    if args.command == "import-client":
        return import_client(args.path)
    if args.command == "connect":
        return connect()
    if args.command == "disconnect":
        return disconnect()
    if args.command in {"sync-all", "sync-stem"}:
        return run_sync(getattr(args, "stem", None))
    if not cu.load_config()["gdrive_account_email"]:
        raise ValueError("Conecte sua conta Google em Preferências.")
    service = service_for(credentials())
    if args.command == "list-folders":
        return {"folders": drive.list_folders(service, args.parent, args.search)}
    name = args.name.strip()
    if not name:
        raise ValueError("Digite o nome da nova pasta.")
    return service.files().create(body={"name": name, "mimeType": drive.FOLDER_MIME, "parents": [args.parent]},
                                  fields="id,name").execute()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for key in ("auth-status", "connect", "disconnect", "sync-all"):
        sub.add_parser(key)
    sub.add_parser("sync-stem").add_argument("stem")
    sub.add_parser("import-client").add_argument("path", type=Path)
    folders = sub.add_parser("list-folders")
    folders.add_argument("parent")
    folders.add_argument("--search", default="")
    create = sub.add_parser("create-folder")
    create.add_argument("parent")
    create.add_argument("name")
    args = parser.parse_args()
    try:
        with contextlib.redirect_stdout(sys.stderr), cu.state_lock("gdrive"):
            result = handle(args)
    except Exception as exc:
        print(json.dumps({"error": error_message(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
