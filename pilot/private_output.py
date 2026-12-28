"""Create an output file atomically without replacing an existing path."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


@contextmanager
def private_text(path, *, encoding="utf-8", newline=None):
    output = tempfile.NamedTemporaryFile(mode="w", encoding=encoding, newline=newline,
            prefix=f".{path.name}.", dir=path.parent, delete=False)
    temp = Path(output.name)
    try:
        with output:
            yield output
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)
