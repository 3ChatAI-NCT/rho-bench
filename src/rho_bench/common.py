import hashlib
import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Distinct producers may update a shared progress snapshot concurrently.
    # A fixed .tmp name lets one writer rename another's incomplete file.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
    ) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class EventLog:
    def __init__(self, directory=None):
        self.events = []
        self.directory = Path(directory) if directory else None

    def add(self, kind, turn, **data):
        row = dict(id=f"E{len(self.events) + 1:04}", kind=kind, turn=turn, **data)
        self.events.append(row)
        if self.directory:
            with (self.directory / "events.jsonl").open("a") as f:
                f.write(dumps(row) + "\n")
        return row
