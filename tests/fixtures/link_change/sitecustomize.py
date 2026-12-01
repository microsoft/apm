"""Lifecycle fixture: turn one deployed directory into a link at the command's first delete.

Active only when ``APM_LINK_CHANGE_SPEC`` holds ``{"dir": ..., "target": ...}``: the
first ``unlink``/``rmdir`` below ``dir`` (by path or relative to a directory
descriptor) first moves ``dir`` aside and puts a link to ``target`` in its place,
then runs. Models a directory that becomes a link while a command runs.
"""

import json
import os

_SPEC = os.environ.get("APM_LINK_CHANGE_SPEC")

if _SPEC:
    _spec = json.loads(_SPEC)
    _done = [False]

    def _fd_path(dir_fd):
        try:
            import fcntl

            return fcntl.fcntl(dir_fd, 50, bytes(1024)).split(b"\0", 1)[0].decode()
        except (ImportError, OSError):
            return os.readlink(f"/proc/self/fd/{dir_fd}")

    def _wrap(name):
        real = getattr(os, name)

        def changed(path, *args, dir_fd=None, **kwargs):
            if not _done[0]:
                text = os.fsdecode(path)
                if dir_fd is not None:
                    text = os.path.join(_fd_path(dir_fd), text)
                watched = _spec["dir"]
                aliases = (watched, os.path.realpath(watched))
                if any(text == a or text.startswith(a + os.sep) for a in aliases):
                    _done[0] = True
                    os.rename(watched, watched + ".before")
                    os.symlink(_spec["target"], watched, target_is_directory=True)
            return real(path, *args, dir_fd=dir_fd, **kwargs)

        if real in os.supports_dir_fd:
            os.supports_dir_fd.add(changed)
        setattr(os, name, changed)

    _wrap("unlink")
    _wrap("rmdir")
