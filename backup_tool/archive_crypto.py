"""Versioned authenticated streaming AES-256-GCM archive files.

The key is a separate raw 32-byte file. No password-derived keys, plaintext
deletion, or overwriting destinations is performed by this module.
"""
import os
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_MAGIC = b"RMBACKUP-AESGCM\x01"
_NONCE_BYTES = 12
_TAG_BYTES = 16
_CHUNK = 1024 * 1024


def generate_key(path):
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(os.urandom(32))
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _read_key(path):
    with Path(path).open("rb") as stream:
        key = stream.read(33)
    if len(key) != 32:
        raise ValueError("Key file must contain exactly 32 random bytes")
    return key


def _transform(source, target, key_path, decrypt):
    source, target = Path(source), Path(target)
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    if source.is_symlink() or not source.is_file():
        raise ValueError("Input must be a regular file, not a symlink")
    key = _read_key(key_path)
    fd, temp = tempfile.mkstemp(prefix=".archive-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as inp:
            if decrypt:
                header = inp.read(len(_MAGIC) + _NONCE_BYTES)
                if len(header) != len(_MAGIC) + _NONCE_BYTES or not header.startswith(_MAGIC):
                    raise ValueError("Invalid archive header")
                length = os.fstat(inp.fileno()).st_size - len(header) - _TAG_BYTES
                if length < 0:
                    raise ValueError("Truncated encrypted archive")
                inp.seek(-_TAG_BYTES, os.SEEK_END)
                tag = inp.read(_TAG_BYTES)
                inp.seek(len(header))
                ctx = Cipher(algorithms.AES(key), modes.GCM(header[len(_MAGIC):], tag)).decryptor()
                ctx.authenticate_additional_data(header)
                while length:
                    chunk = inp.read(min(_CHUNK, length))
                    if not chunk:
                        raise ValueError("Truncated encrypted archive")
                    out.write(ctx.update(chunk))
                    length -= len(chunk)
                if inp.read(_TAG_BYTES) != tag or inp.read(1):
                    raise ValueError("Archive changed during decryption")
                try:
                    out.write(ctx.finalize())
                except InvalidTag as exc:
                    raise ValueError("Archive authentication failed") from exc
            else:
                nonce = os.urandom(_NONCE_BYTES)
                header = _MAGIC + nonce
                ctx = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
                ctx.authenticate_additional_data(header)
                out.write(header)
                while chunk := inp.read(_CHUNK):
                    out.write(ctx.update(chunk))
                out.write(ctx.finalize())
                out.write(ctx.tag)
            out.flush()
            os.fsync(out.fileno())
        # Atomic no-clobber publication in the same directory. Fail closed
        # on filesystems that do not support hard links.
        os.link(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)


def encrypt_file(source, target, key_path):
    _transform(source, target, key_path, decrypt=False)


def decrypt_file(source, target, key_path):
    _transform(source, target, key_path, decrypt=True)
