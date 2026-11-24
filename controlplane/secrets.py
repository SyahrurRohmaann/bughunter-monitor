"""Penyimpanan rahasia provider (TN0.3, aturan keras #6).

API key provider **tidak pernah** masuk DB, `pipeline_events.payload`, log,
response body, exception message, maupun nama file. Yang disimpan di DB hanya
*path* file (`model_providers.api_key_ref`).

Kontrak penulisan (04-api-spec.md #27/#28):
- direktori ``CP_SECRETS_DIR`` dibuat ``mkdir -p`` dengan mode ``0700``;
- mode proses diturunkan dengan ``umask(0o077)`` selama penulisan;
- tulis atomik: file sementara di direktori yang sama lalu ``os.replace``;
- hasil akhir ``chmod 0600``.

Kegagalan penulisan melempar :class:`SecretWriteError` (pesan tanpa isi key).
Pemanggil API membatalkan transaksi DB sehingga tidak pernah ada provider
dengan ``api_key_ref`` yang menunjuk file tidak ada.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

DEFAULT_SECRETS_DIR = "/srv/control/secrets"

# Nama file key: HANYA id provider (UUID), tidak pernah memuat potongan key.
KEY_FILENAME_TEMPLATE = "provider-{provider_id}.key"

_MODE_DIR = 0o700
_MODE_FILE = 0o600


class SecretWriteError(Exception):
    """Gagal menulis file rahasia. Pesan tidak pernah memuat isi key."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def secrets_dir() -> Path:
    """Direktori rahasia dari ``CP_SECRETS_DIR`` (default /srv/control/secrets)."""
    return Path(os.environ.get("CP_SECRETS_DIR", DEFAULT_SECRETS_DIR))


def key_path(provider_id: str, base_dir: str | os.PathLike | None = None) -> Path:
    """Path file key untuk provider. Nama file hanya berisi id (bukan key)."""
    base = Path(base_dir) if base_dir is not None else secrets_dir()
    return base / KEY_FILENAME_TEMPLATE.format(provider_id=provider_id)


def _ensure_dir(base: Path) -> None:
    """mkdir -p + mode 0700. Direktori rahasia tidak boleh world/group-readable."""
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, _MODE_DIR)
    except OSError:
        # Windows: chmod tidak menerapkan mode POSIX apa adanya. Bukan alasan
        # membatalkan penulisan key; cek mode POSIX hanya bermakna di POSIX.
        pass


def write_key(provider_id: str, api_key: str,
              base_dir: str | os.PathLike | None = None) -> str:
    """Tulis key secara atomik. Return *path* (untuk disimpan sebagai api_key_ref).

    Raises :class:`SecretWriteError` bila direktori/file tidak bisa ditulis.
    Pesan error hanya menyebut path/tahap, tidak pernah isi key.
    """
    if not api_key:
        # Jangan pernah menulis file kosong: provider tanpa key tidak sah.
        raise SecretWriteError("api_key kosong: file rahasia tidak ditulis")

    base = Path(base_dir) if base_dir is not None else secrets_dir()
    target = base / KEY_FILENAME_TEMPLATE.format(provider_id=provider_id)

    previous_umask = os.umask(0o077)
    try:
        try:
            _ensure_dir(base)
        except OSError as exc:
            raise SecretWriteError(
                f"gagal menyiapkan direktori rahasia: {exc.__class__.__name__}"
            ) from None

        tmp_name: str | None = None
        try:
            # TemporaryFile di direktori tujuan agar os.replace tetap atomik
            # (satu filesystem). namanya acak dan tidak memuat id/key.
            fd, tmp_name = tempfile.mkstemp(prefix=".tmp-secret-", dir=str(base))
            try:
                os.write(fd, api_key.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(tmp_name, _MODE_FILE)
            os.replace(tmp_name, target)
            tmp_name = None
        except OSError as exc:
            raise SecretWriteError(
                f"gagal menulis file rahasia: {exc.__class__.__name__}"
            ) from None
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

        try:
            os.chmod(target, _MODE_FILE)
        except OSError as exc:
            # File sudah tertulis tetapi mode tidak bisa diperketat: anggap gagal
            # supaya pemanggil membatalkan transaksi DB.
            raise SecretWriteError(
                f"gagal mengatur mode file rahasia: {exc.__class__.__name__}"
            ) from None

        return str(target)
    finally:
        os.umask(previous_umask)


def read_key(provider_id: str, base_dir: str | os.PathLike | None = None) -> str:
    """Baca key dari file. Return string tanpa newline tambahan.

    Raises :class:`SecretWriteError` (pesan tanpa isi key) bila file tidak ada.
    """
    return read_key_path(key_path(provider_id, base_dir))


def read_key_path(path: str | os.PathLike) -> str:
    """Baca key dari path eksplisit (dipakai `api_key_ref` yang tersimpan di DB)."""
    try:
        return Path(path).read_text(encoding="utf-8").rstrip("\r\n")
    except OSError as exc:
        raise SecretWriteError(
            f"file rahasia tidak bisa dibaca: {exc.__class__.__name__}"
        ) from None


def delete_key(provider_id: str, base_dir: str | os.PathLike | None = None) -> bool:
    """Hapus file key (dipakai saat provider dihapus). Return True bila terhapus."""
    path = key_path(provider_id, base_dir)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def check_secrets_dir(base_dir: str | os.PathLike | None = None) -> dict:
    """Diagnostik `cli secret-dir-check` — tanpa membaca isi file key.

    Return: {path, exists, writable, files, mode}. `mode` None bila bukan POSIX
    atau path belum ada.
    """
    base = Path(base_dir) if base_dir is not None else secrets_dir()
    exists = base.exists()
    mode = None
    if exists:
        try:
            mode = oct(base.stat().st_mode & 0o777)
        except OSError:
            mode = None
    files = 0
    if exists and base.is_dir():
        try:
            files = sum(1 for p in base.iterdir() if p.is_file())
        except OSError:
            files = -1
    return {
        "path": str(base),
        "exists": exists,
        "writable": exists and os.access(base, os.W_OK),
        "files": files,
        "mode": mode,
    }
