"""R-198u chain probe: log whether each unlink/rmdir ran relative to a pinned dir fd.

Active only when ``APM_DIRFD_PROBE_LOG`` names a file; one JSON line per call.
"""

import json
import os

_LOG = os.environ.get("APM_DIRFD_PROBE_LOG")

if _LOG:

    def _wrap(name):
        real = getattr(os, name)

        def probe(path, *args, dir_fd=None, **kwargs):
            with open(_LOG, "a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {"op": name, "path": os.fsdecode(path), "dir_fd": dir_fd is not None}
                    )
                    + "\n"
                )
            return real(path, *args, dir_fd=dir_fd, **kwargs)

        if real in os.supports_dir_fd:
            os.supports_dir_fd.add(probe)
        setattr(os, name, probe)

    _wrap("unlink")
    _wrap("rmdir")
