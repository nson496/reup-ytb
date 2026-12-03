"""Create a reasonably fast, reproducible ZIP of a staged Windows package."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path


def main() -> int:
    source = Path(sys.argv[1]).resolve()
    destination = Path(sys.argv[2]).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(source).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
