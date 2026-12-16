"""A folder that ignores case in names and keeps the case it was given, as macOS's disk does.

    python scripts/rehearse/casefold_fs.py BACKING MOUNTPOINT      # runs until unmounted

Used by scripts/rehearse.sh to run the whole test suite on a case-insensitive disk on
Linux, where the kernel here has no casefolding file system. Needs fusepy (pip install
fusepy==3.0.1) and libfuse 2. Every name is looked up as typed first, then by
comparing lower-cased names in its folder; a new name that matches an existing one in
other letters opens the existing one, as on macOS.
"""

import errno
import os
import sys

from fuse import FUSE, FuseOSError, Operations


class CaseFold(Operations):
    def __init__(self, backing: str) -> None:
        self.backing = os.path.realpath(backing)

    def _real(self, path, last_may_be_new=False):
        """The backing path for `path`, each part matched without regard to case."""
        real = self.backing
        parts = [p for p in path.split("/") if p]
        for at, part in enumerate(parts):
            candidate = os.path.join(real, part)
            if not os.path.lexists(candidate):
                try:
                    names = os.listdir(real)
                except OSError:
                    names = []
                match = [n for n in names if n.lower() == part.lower()]
                if match:
                    candidate = os.path.join(real, match[0])
                elif not (last_may_be_new and at == len(parts) - 1):
                    raise FuseOSError(errno.ENOENT)
            real = candidate
        return real

    def access(self, path: str, mode: int) -> None:
        if not os.access(self._real(path), mode):
            raise FuseOSError(errno.EACCES)

    def chmod(self, path: str, mode: int) -> None:
        return os.chmod(self._real(path), mode)

    def chown(self, path: str, uid: int, gid: int) -> None:
        return os.lchown(self._real(path), uid, gid)

    def getattr(self, path: str, fh: int | None = None) -> dict:
        st = os.lstat(self._real(path))
        return {k: getattr(st, k) for k in ("st_atime", "st_ctime", "st_gid", "st_mode", "st_mtime", "st_nlink", "st_size", "st_uid")}

    def readdir(self, path: str, fh: int) -> list[str]:
        return [".", ".."] + os.listdir(self._real(path))

    def readlink(self, path: str) -> str:
        return os.readlink(self._real(path))

    def mknod(self, path: str, mode: int, dev: int) -> None:
        return os.mknod(self._real(path, True), mode, dev)

    def rmdir(self, path: str) -> None:
        return os.rmdir(self._real(path))

    def mkdir(self, path: str, mode: int) -> None:
        real = self._real(path, True)
        if os.path.lexists(real):
            raise FuseOSError(errno.EEXIST)
        return os.mkdir(real, mode)

    def statfs(self, path: str) -> dict:
        st = os.statvfs(self._real(path))
        return {k: getattr(st, k) for k in ("f_bavail", "f_bfree", "f_blocks", "f_bsize", "f_favail", "f_ffree", "f_files", "f_flag", "f_frsize", "f_namemax")}

    def unlink(self, path: str) -> None:
        return os.unlink(self._real(path))

    def symlink(self, name: str, target: str) -> None:
        return os.symlink(target, self._real(name, True))

    def rename(self, old: str, new: str) -> None:
        source = self._real(old)
        target = self._real(new, True)
        # Renaming to a name that differs only in case keeps one entry with the new letters, as on macOS.
        wanted = os.path.join(os.path.dirname(target), os.path.basename(new))
        if os.path.lexists(target) and os.path.realpath(target) == os.path.realpath(source):
            os.rename(source, wanted)
            return
        os.rename(source, target)

    def link(self, target: str, name: str) -> None:
        return os.link(self._real(name), self._real(target, True))

    def utimens(self, path: str, times: tuple[float, float] | None = None) -> None:
        return os.utime(self._real(path), times, follow_symlinks=False)

    def open(self, path: str, flags: int) -> int:
        return os.open(self._real(path), flags)

    def create(self, path: str, mode: int, fi: object = None) -> int:
        # Read and write: a temporary file (pytest's output capture) is written, then read back.
        return os.open(self._real(path, True), os.O_RDWR | os.O_CREAT, mode)

    def read(self, path: str, length: int, offset: int, fh: int) -> bytes:
        os.lseek(fh, offset, os.SEEK_SET)
        return os.read(fh, length)

    def write(self, path: str, buf: bytes, offset: int, fh: int) -> int:
        os.lseek(fh, offset, os.SEEK_SET)
        return os.write(fh, buf)

    def truncate(self, path: str, length: int, fh: int | None = None) -> None:
        if fh is not None:
            return os.ftruncate(fh, length)
        with open(self._real(path), "r+") as f:
            f.truncate(length)

    def flush(self, path: str, fh: int) -> None:
        return os.fsync(fh)

    def release(self, path: str, fh: int) -> None:
        return os.close(fh)

    def fsync(self, path: str, fdatasync: bool, fh: int) -> None:
        return os.fsync(fh)


if __name__ == "__main__":
    backing, mountpoint = sys.argv[1], sys.argv[2]
    FUSE(CaseFold(backing), mountpoint, nothreads=True, foreground=True, allow_other=True)
