#!/usr/bin/env python3
"""Sync Sprout garden cartoon assets from Google Drive into local `assets/`.

Features:
- Reads OAuth credentials from `~/.secrets/google/token.json` (never prints secrets).
- Automatically refreshes expired tokens via `refresh_token` and atomically writes
  back the updated token file with `0600` permissions.
- Recursively syncs `teacher/`, `cards/`, `animations/`, and `bgm/` from the given
  Google Drive folder ID into `<repo>/assets/`.
- Validates binary headers (PNG / GIF / MP3) and writes a secret-free `assets/manifest.json`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import struct
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_FOLDER_ID = os.getenv("SPROUT_DRIVE_FOLDER_ID", "")
DEFAULT_TOKEN_PATH = Path("~/.secrets/google/token.json").expanduser()
DEFAULT_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
TARGET_CATEGORIES = ("teacher", "cards", "animations", "bgm")
EXPRESSION_GRID_NAMES = (
    ("idle", "listening", "cheering"),
    ("viseme_ae", "viseme_th", "viseme_f"),
)
FOLDER_MIME = "application/vnd.google-apps.folder"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _atomic_write_json(path: Path, payload: dict[str, Any], mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if mode is not None:
            os.chmod(tmp_path, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def sanitize_drive_entry_name(raw_name: str) -> str:
    """Sanitize a remote Google Drive file/folder title into a safe single path segment.

    Rejects empty names, NUL-only names, or `.` / `..` path traversal components, and
    replaces `/` or `\\` inside Drive titles with `_` so remote filenames cannot escape
    or inject nested directories outside the expected category folder.
    """
    if not isinstance(raw_name, str):
        raise ValueError("Google Drive entry name must be a string")
    cleaned = raw_name.replace("\x00", "").strip()
    if not cleaned:
        raise ValueError(f"Unsafe empty Google Drive entry name: {raw_name!r}")
    raw_segments = [seg for seg in cleaned.replace("\\", "/").split("/") if seg]
    if not raw_segments or any(seg in (".", "..") for seg in raw_segments):
        raise ValueError(f"Unsafe path traversal in Google Drive entry name: {raw_name!r}")
    safe_name = cleaned.replace("/", "_").replace("\\", "_")
    if safe_name in (".", "..") or Path(safe_name).name != safe_name:
        raise ValueError(f"Unsafe Google Drive entry name: {raw_name!r}")
    return safe_name


def validate_asset_bytes(filename: str, raw: bytes) -> dict[str, Any]:
    """Verify binary header integrity and return non-secret metadata."""
    ext = Path(filename).suffix.lower()
    info: dict[str, Any] = {
        "format": ext.lstrip("."),
        "valid": False,
        "file_size_bytes": len(raw),
    }
    if ext == ".png":
        if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
            width, height = struct.unpack(">II", raw[16:24])
            info["valid"] = width > 0 and height > 0
            info["width"] = width
            info["height"] = height
    elif ext == ".gif":
        if len(raw) >= 10 and raw[:6] in (b"GIF87a", b"GIF89a"):
            width, height = struct.unpack("<HH", raw[6:10])
            info["valid"] = width > 0 and height > 0
            info["width"] = width
            info["height"] = height
    elif ext == ".mp3":
        has_id3 = len(raw) >= 10 and raw[:3] == b"ID3"
        has_sync = len(raw) >= 4 and raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0
        info["valid"] = (has_id3 or has_sync) and len(raw) > 256
    elif ext in (".jpg", ".jpeg"):
        info["valid"] = len(raw) >= 4 and raw[:3] == b"\xff\xd8\xff"
    elif ext == ".webp":
        info["valid"] = len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    else:
        info["valid"] = len(raw) > 0
    return info


class GoogleDriveClient:
    """Minimal zero-dependency Google Drive API v3 client with automatic token refresh."""

    def __init__(self, token_path: Path = DEFAULT_TOKEN_PATH, timeout_sec: float = 60.0) -> None:
        self.token_path = token_path
        self.timeout_sec = timeout_sec
        self._token_data: dict[str, Any] = self._load_token_file()

    def _load_token_file(self) -> dict[str, Any]:
        if not self.token_path.is_file():
            raise FileNotFoundError(f"OAuth token file not found: {self.token_path}")
        raw = self.token_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("OAuth token file must contain a JSON object")
        return data

    def _is_token_expired(self) -> bool:
        token = self._token_data.get("token") or self._token_data.get("access_token")
        if not token:
            return True
        expiry_dt = _parse_iso_utc(self._token_data.get("expiry"))
        if expiry_dt is None:
            # No recorded expiry: allow initial attempt and refresh automatically on 401.
            return False
        return datetime.now(timezone.utc) >= (expiry_dt - timedelta(seconds=120))

    def _refresh_access_token(self) -> str:
        refresh_token = self._token_data.get("refresh_token")
        client_id = self._token_data.get("client_id")
        client_secret = self._token_data.get("client_secret")
        token_uri = self._token_data.get("token_uri") or "https://oauth2.googleapis.com/token"
        if not (refresh_token and client_id and client_secret):
            raise RuntimeError("OAuth token file is missing refresh_token/client_id/client_secret")

        body = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            token_uri,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                refreshed = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"OAuth token refresh failed with HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"OAuth token refresh network error: {exc.reason}") from None

        new_token = refreshed.get("access_token")
        if not new_token:
            raise RuntimeError("OAuth token refresh response missing access_token")

        expires_in = int(refreshed.get("expires_in", 3599))
        expiry_iso = (
            (datetime.now(timezone.utc) + timedelta(seconds=expires_in))
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )

        updated = dict(self._token_data)
        updated["token"] = new_token
        updated["access_token"] = new_token
        updated["expiry"] = expiry_iso
        if refreshed.get("refresh_token"):
            updated["refresh_token"] = refreshed["refresh_token"]

        _atomic_write_json(self.token_path, updated, mode=stat.S_IRUSR | stat.S_IWUSR)
        self._token_data = updated
        print("Refreshed Google OAuth access token and saved atomically (0600).")
        return str(new_token)

    def _get_access_token(self, force_refresh: bool = False) -> str:
        if force_refresh or self._is_token_expired():
            return self._refresh_access_token()
        token = self._token_data.get("token") or self._token_data.get("access_token")
        if not token:
            return self._refresh_access_token()
        return str(token)

    def _request_bytes(self, url: str) -> bytes:
        for attempt in range(2):
            token = self._get_access_token(force_refresh=(attempt == 1))
            req = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {token}"},
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    continue
                raise RuntimeError(f"Google Drive API request failed with HTTP {exc.code}") from None
            except urllib.error.URLError as exc:
                raise RuntimeError(f"Google Drive API network error: {exc.reason}") from None
        raise RuntimeError("Google Drive API authentication failed after token refresh")

    def list_children(self, folder_id: str) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        page_token: str | None = None
        safe_folder_id = folder_id.replace("'", "\\'")
        query = f"'{safe_folder_id}' in parents and trashed = false"

        while True:
            params: dict[str, str] = {
                "q": query,
                "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime,md5Checksum)",
                "pageSize": "200",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "orderBy": "name",
            }
            if page_token:
                params["pageToken"] = page_token
            url = f"{DRIVE_API_BASE}/files?{urllib.parse.urlencode(params)}"
            payload = json.loads(self._request_bytes(url).decode("utf-8"))
            entries.extend(payload.get("files", []))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return entries

    def download_file(self, file_id: str) -> bytes:
        url = f"{DRIVE_API_BASE}/files/{urllib.parse.quote(file_id)}?alt=media&supportsAllDrives=true"
        return self._request_bytes(url)


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def slice_teacher_expressions_sheet(output_dir: Path) -> dict[str, dict[str, Any]]:
    """Slice a regular 2x3 `teacher_expressions_sheet.png` into 6 clean PNG sprites.

    Keeps the original sprite sheet intact and writes:
    `assets/teacher/expressions/{idle,listening,cheering,viseme_ae,viseme_th,viseme_f}.png`.
    """
    sheet_path = output_dir / "teacher" / "teacher_expressions_sheet.png"
    if not sheet_path.is_file():
        return {}

    try:
        from PIL import Image
    except ImportError:
        print(
            "Note: Pillow (PIL) not installed in current Python; skipping expression sheet slicing.",
            file=sys.stderr,
        )
        return {}

    im = Image.open(sheet_path)
    width, height = im.size
    rows = len(EXPRESSION_GRID_NAMES)
    cols = len(EXPRESSION_GRID_NAMES[0])
    if width % cols != 0 or height % rows != 0:
        print(
            f"Note: teacher_expressions_sheet.png ({width}x{height}) is not divisible by {cols}x{rows}; skipping slice.",
            file=sys.stderr,
        )
        return {}

    cell_w = width // cols
    cell_h = height // rows
    expr_dir = output_dir / "teacher" / "expressions"
    expr_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, dict[str, Any]] = {}
    for r, row_names in enumerate(EXPRESSION_GRID_NAMES):
        for c, name in enumerate(row_names):
            box = (c * cell_w, r * cell_h, (c + 1) * cell_w, (r + 1) * cell_h)
            crop = im.crop(box)
            out_path = expr_dir / f"{name}.png"
            tmp_path = expr_dir / f".{name}.png.tmp"
            crop.save(tmp_path, format="PNG", optimize=True)
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, out_path)
            raw = out_path.read_bytes()
            rel_path = f"teacher/expressions/{name}.png"
            results[name] = {
                "name": name,
                "relative_path": rel_path,
                "url": f"/assets/{rel_path}",
                "file_size_bytes": len(raw),
                "width": cell_w,
                "height": cell_h,
                "grid_row": r,
                "grid_col": c,
                "format_valid": validate_asset_bytes(out_path.name, raw)["valid"],
            }
            print(f"[sliced    ] {rel_path} ({len(raw):,} B {cell_w}x{cell_h})")
    return results


def sync_drive_assets(
    *,
    folder_id: str | None = None,
    output_dir: Path = DEFAULT_ASSETS_DIR,
    token_path: Path = DEFAULT_TOKEN_PATH,
    categories: tuple[str, ...] = TARGET_CATEGORIES,
    force: bool = False,
) -> dict[str, Any]:
    resolved_folder_id = (
        folder_id if folder_id is not None else os.getenv("SPROUT_DRIVE_FOLDER_ID", DEFAULT_FOLDER_ID)
    ).strip()
    if not resolved_folder_id:
        raise ValueError(
            "Google Drive folder ID is required: pass --folder-id or set SPROUT_DRIVE_FOLDER_ID."
        )
    client = GoogleDriveClient(token_path=token_path)
    root_children = client.list_children(resolved_folder_id)

    category_folders: dict[str, dict[str, Any]] = {}
    for item in root_children:
        if item.get("mimeType") == FOLDER_MIME and item.get("name") in categories:
            category_folders[item["name"]] = item

    missing_cats = [c for c in categories if c not in category_folders]
    if missing_cats:
        print(f"Warning: Drive folder missing expected categories: {missing_cats}", file=sys.stderr)

    manifest_items: dict[str, dict[str, Any]] = {}
    category_counts: dict[str, int] = {c: 0 for c in categories}
    total_bytes = 0

    def walk_folder(cat_name: str, current_folder_id: str, rel_prefix: Path) -> None:
        nonlocal total_bytes
        category_root = (output_dir / cat_name).resolve()
        for child in client.list_children(current_folder_id):
            raw_name = child.get("name", "")
            safe_name = sanitize_drive_entry_name(raw_name)
            mime = child.get("mimeType", "")
            if mime == FOLDER_MIME:
                next_rel = rel_prefix / safe_name
                next_local = (output_dir / next_rel).resolve()
                if not next_local.is_relative_to(category_root):
                    raise ValueError(f"Refusing to traverse outside category directory: {next_rel}")
                walk_folder(cat_name, child["id"], next_rel)
                continue
            if mime.startswith("application/vnd.google-apps."):
                # Skip native Google Docs/Sheets shortcuts if any
                continue

            rel_path = (rel_prefix / safe_name).as_posix()
            local_path = (output_dir / rel_path).resolve()
            if not local_path.is_relative_to(category_root):
                raise ValueError(f"Refusing to write asset outside category directory: {rel_path}")
            remote_md5 = child.get("md5Checksum")

            need_download = force or not local_path.is_file()
            if not need_download and remote_md5:
                need_download = _file_md5(local_path) != remote_md5

            if need_download:
                raw = client.download_file(child["id"])
                _atomic_write_bytes(local_path, raw)
                status_tag = "downloaded"
            else:
                raw = local_path.read_bytes()
                status_tag = "cached"

            validation = validate_asset_bytes(safe_name, raw)
            if not validation["valid"]:
                raise ValueError(f"Asset failed header validation: {rel_path}")

            entry: dict[str, Any] = {
                "relative_path": rel_path,
                "url": f"/assets/{rel_path}",
                "category": cat_name,
                "filename": safe_name,
                "mime_type": mime,
                "file_size_bytes": len(raw),
                "modified_time": child.get("modifiedTime"),
                "md5_checksum": remote_md5 or hashlib.md5(raw).hexdigest(),
                "format": validation["format"],
                "format_valid": validation["valid"],
            }
            if "width" in validation and "height" in validation:
                entry["width"] = validation["width"]
                entry["height"] = validation["height"]

            manifest_items[rel_path] = entry
            category_counts[cat_name] = category_counts.get(cat_name, 0) + 1
            total_bytes += len(raw)

            dim_info = (
                f" {validation['width']}x{validation['height']}"
                if "width" in validation
                else ""
            )
            print(f"[{status_tag:10s}] {rel_path} ({len(raw):,} B{dim_info})")

    for cat in categories:
        folder = category_folders.get(cat)
        if not folder:
            continue
        walk_folder(cat, folder["id"], Path(cat))

    expressions = slice_teacher_expressions_sheet(output_dir)

    manifest = {
        "schema_version": "1.0.0",
        "synced_at": _utc_now_iso(),
        "source": "google_drive",
        "categories": list(categories),
        "category_counts": category_counts,
        "asset_count": len(manifest_items),
        "total_size_bytes": total_bytes,
        "items": dict(sorted(manifest_items.items())),
        "expressions": expressions,
    }
    manifest_path = output_dir / "manifest.json"
    _atomic_write_json(manifest_path, manifest, mode=0o644)
    print(
        f"\nSynced {manifest['asset_count']} assets "
        f"({total_bytes / (1024 * 1024):.2f} MB) -> {manifest_path}"
    )
    return manifest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sync Sprout garden cartoon assets from Google Drive into local assets/."
    )
    parser.add_argument(
        "--folder-id",
        default=os.getenv("SPROUT_DRIVE_FOLDER_ID", DEFAULT_FOLDER_ID),
        help="Google Drive root folder ID (or set SPROUT_DRIVE_FOLDER_ID env var)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_ASSETS_DIR,
        help=f"Local assets destination directory (default: {DEFAULT_ASSETS_DIR})",
    )
    parser.add_argument(
        "--token-path",
        type=Path,
        default=DEFAULT_TOKEN_PATH,
        help=f"Google OAuth token JSON path (default: {DEFAULT_TOKEN_PATH})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download all files even when local MD5 matches Drive.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    sync_drive_assets(
        folder_id=args.folder_id,
        output_dir=args.output_dir,
        token_path=args.token_path,
        force=args.force,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
