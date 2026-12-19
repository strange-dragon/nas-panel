"""Seed only the private disposable R09 user database from the Authelia CLI."""
import json
import os
from pathlib import Path
import re
import stat
import sys


_DIGEST = re.compile(r"\$argon2id\$v=\d+\$m=\d+,t=\d+,p=\d+\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+")


FIXTURES = {
    "member": ("r09-member", "r09-members"),
    "admin": ("r09-admin", "nas-admins"),
}


def seed(
    path: Path, cli_output: str, password_path: Path | None = None, role: str = "member",
) -> None:
    digests = [line.removeprefix("Digest:").strip()
               for line in cli_output.splitlines() if line.startswith("Digest:")]
    if len(digests) != 1 or not _DIGEST.fullmatch(digests[0]):
        raise ValueError("Unexpected Authelia CLI digest output")
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
        raise ValueError("Expected a private, regular smoke user database")

    if password_path is not None:
        passwords = [line.removeprefix("Random Password:").strip()
                     for line in cli_output.splitlines() if line.startswith("Random Password:")]
        if len(passwords) != 1 or not re.fullmatch(r"[!-~]{16,256}", passwords[0]):
            raise ValueError("Unexpected Authelia CLI password output")
        if role not in FIXTURES:
            raise ValueError("Unexpected fixture role")
        username, group = FIXTURES[role]
        users = {} if role == "member" else json.loads(path.read_text(encoding="utf-8"))["users"]
        if role == "admin":
            member, member_group = FIXTURES["member"]
            if (set(users) != {member} or users[member].get("groups") != [member_group]
                    or users[member].get("password") == digests[0]):
                raise ValueError("Expected the independent disposable member fixture")
        users[username] = {
            "displayname": f"R09 Fixture {role.title()}",
            "email": f"{username}@example.invalid",
            "groups": [group],
            "password": digests[0],
        }
        with open(password_path, "x", encoding="utf-8", opener=_private_open) as output:
            output.write(passwords[0])
        path.write_text(json.dumps({"users": users}) + "\n", encoding="utf-8")
        return

    # Default readiness smoke never creates a login-capable account.
    path.write_text(json.dumps({"users": {"r09-disabled": {
        "displayname": "R09 Disabled Fixture",
        "disabled": True,
        "password": digests[0],
    }}}) + "\n", encoding="utf-8")


def _private_open(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


if __name__ == "__main__":
    try:
        output = sys.stdin.read(8193)
        if len(sys.argv) not in (2, 4) or len(output) > 8192:
            raise ValueError
        seed(Path(sys.argv[1]), output, *(
            (Path(sys.argv[2]), sys.argv[3]) if len(sys.argv) == 4 else ()
        ))
    except (OSError, ValueError, TypeError, KeyError):
        sys.exit("Could not prepare the private R09 fixture user.")
