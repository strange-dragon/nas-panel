"""Seed only the private disposable R09 user database from the Authelia CLI."""
import json
from pathlib import Path
import re
import stat
import sys


_DIGEST = re.compile(r"\$argon2id\$v=\d+\$m=\d+,t=\d+,p=\d+\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+")


def seed(path: Path, cli_output: str) -> None:
    digests = [line.removeprefix("Digest:").strip()
               for line in cli_output.splitlines() if line.startswith("Digest:")]
    if len(digests) != 1 or not _DIGEST.fullmatch(digests[0]):
        raise ValueError("Unexpected Authelia CLI digest output")
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
        raise ValueError("Expected a private, regular smoke user database")

    # JSON is also valid YAML. Persist only the fresh encoded digest, not the
    # random cleartext from the CLI, and grant the fixture no groups.
    path.write_text(json.dumps({"users": {"r09-disabled": {
        "displayname": "R09 Disabled Fixture",
        "disabled": True,
        "password": digests[0],
    }}}) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        output = sys.stdin.read(8193)
        if len(sys.argv) != 2 or len(output) > 8192:
            raise ValueError
        seed(Path(sys.argv[1]), output)
    except (OSError, ValueError):
        sys.exit("Could not prepare the private disabled R09 fixture user.")
