"""Read the files that the system administrator manages, and check the installed board against them."""
import json
import os
from pathlib import Path
import stat

from gemba.work.protection import Held


class OperatorHeld(Held):
    """Fixed operator diagnostics suitable for the terminal."""


def require(ok, message):
    if not ok:
        raise OperatorHeld(message)


def root_file(path, limit=65536, *, private=True):
    """Open only root-managed, bounded regular files. A dedicated service group may have read access."""
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts, 'Absolute system-managed path required')
    for parent in path.parents:
        st = parent.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
                'Untrusted system directory')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not st.st_mode & (0o027 if private else 0o022)
                and 0 < st.st_size <= limit, 'Untrusted system file')
        if private and st.st_mode & 0o040:
            require(st.st_gid == os.getegid(), 'Private file is readable by another group')
        data = f.read(limit + 1)
        require(len(data) <= limit, 'System file exceeds limit')
        return data


def object_json(raw):
    def pairs(items):
        obj = dict(items)
        require(len(obj) == len(items), 'Repeated JSON member')
        return obj
    doc = json.loads(raw, object_pairs_hook=pairs)
    require(isinstance(doc, dict), 'JSON object required')
    return doc


def check_runtime(config):
    # The installer switches a root-owned 'current' symlink. Follow it again at commit.
    selector = Path(config['board_env'])
    require(selector == Path('/etc/gemba-v2/board.env'), 'Use the active service environment selector')
    for node in (selector, *selector.parents):
        st = node.lstat()
        require(st.st_uid == 0 and (stat.S_ISLNK(st.st_mode) or not st.st_mode & 0o022),
                'Untrusted active generation selector')
    env = {}
    for line in root_file(selector.resolve(strict=True), private=False).decode().splitlines():
        key, _, value = line.partition('=')
        if key in {'GEMBA_V2_DATA', 'GEMBA_V2_PROJECT', 'GEMBA_V2_OPERATOR_RECEIPTS'}:
            require(key not in env, 'Ambiguous board runtime')
            env[key] = value
    expected = {'GEMBA_V2_DATA': config['data_root'], 'GEMBA_V2_PROJECT': config['primary'],
                'GEMBA_V2_OPERATOR_RECEIPTS': config['receipts']}
    require(env == expected, 'The active board is not commissioned for protected work')
