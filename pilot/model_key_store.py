"""Private, write-only provider credentials for the authenticated settings page."""
from contextlib import suppress
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile

KEY_DIRECTORY_ENV = "RUIYI_AI_KEY_DIR"
KEY_FORMAT = re.compile(r"[A-Za-z0-9._-]{8,512}")
KEY_FILES = {"deepseek": "deepseek.key", "openai": "openai.key"}


def key_directory():
    location = os.environ.get(KEY_DIRECTORY_ENV)
    if not location:
        return None
    directory = Path(location)
    try:
        mode = directory.stat(follow_symlinks=False).st_mode
        if not stat.S_ISDIR(mode) or (os.name == "posix" and mode & 0o077):
            return None
    except OSError:
        return None
    return directory


def stored_key(provider):
    root = key_directory()
    if root is None or provider not in KEY_FILES:
        return ""
    try:
        fd = os.open(root / KEY_FILES[provider], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
                     getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if not stat.S_ISREG(mode) or (os.name == "posix" and mode & 0o077):
                return ""
            key = stream.read(513).decode("ascii")
            return key if KEY_FORMAT.fullmatch(key) else ""
    except (OSError, UnicodeError):
        return ""


def save_key(provider, key):
    root = key_directory()
    if root is None:
        raise OSError("private model key directory unavailable")
    if provider not in KEY_FILES or not KEY_FORMAT.fullmatch(key):
        raise ValueError("invalid model credential")
    temp = None
    try:
        with NamedTemporaryFile("wb", dir=root, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(key.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, root / KEY_FILES[provider])
    finally:
        if temp is not None:
            with suppress(FileNotFoundError):
                temp.unlink()
