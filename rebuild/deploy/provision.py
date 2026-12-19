"""Provision both empty rebuild journals under a new private Linux directory."""

import argparse
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
from uuid import uuid4


def provision(binaries: Path, root: Path, *, initialized: bool = True):
    user = pwd.getpwuid(os.getuid()).pw_name
    if (sys.platform != "linux" or not os.getuid() or not re.fullmatch(r"[a-z_][a-z0-9_-]*", user)
            or not root.is_absolute() or root.resolve() != root or not binaries.is_absolute()
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(root)) or len(str(root)) > 78
            or root.parent.stat().st_uid != os.getuid() or root.parent.stat().st_mode & 0o022):
        raise ValueError("Use a short new path under a private directory as an unprivileged user")
    env = dict(PATH="/usr/bin:/bin", HOME=str(root), LC_ALL="C")
    data = root / "data"
    sock = root / "socket"

    def pg(tool, *args):
        return subprocess.run([binaries / tool, *args], check=True, env=env, capture_output=True)

    if not pg("postgres", "--version").stdout.startswith(b"postgres (PostgreSQL) 16."):
        raise ValueError("Require PostgreSQL 16")
    root.mkdir(mode=0o700)
    sock.mkdir(mode=0o700)
    (root / "captures" / "reviews").mkdir(mode=0o700, parents=True)
    pg("initdb", "-D", data, "-U", "rc1_owner", "-E", "UTF8", "--locale=C",
       "--auth-local=peer", "--auth-host=reject", "--data-checksums")
    with (data / "postgresql.conf").open("a") as f:
        f.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{sock}'\nunix_socket_permissions = 0700\n")
        # PostgreSQL truncates an existing slot only on a time-based rotation.
        f.write("""
logging_collector = on
log_file_mode = 0600
log_directory = 'log'
log_timezone = 'UTC'
log_filename = 'rc1-%w-%H.log'
log_rotation_age = '1h'
log_rotation_size = 0
log_truncate_on_rotation = on
""")
    names = {"postgres": "rc1_owner", "planning": "rc1_shadow", "paper": "rc1_paper"}
    (data / "pg_ident.conf").write_text("".join(f"rc1 {user} {role}\n" for role in names.values()))
    (data / "pg_hba.conf").write_text("".join(
        f"local {db} {role} peer map=rc1\n" for db, role in names.items()))

    def url(db):
        return f"postgresql://{names[db]}@/{db}?host={sock}"

    def init(command, variables):
        subprocess.run([sys.executable, "-B", "-m", "stocker_batch", command],
                       cwd=Path(__file__).resolve().parents[1], env=env | variables, check=True, capture_output=True)

    pg("pg_ctl", "-D", data, "-l", root / "postgres.log", "-w", "start")
    try:
        for name in ("planning", "paper"):
            role = names[name]
            pg("psql", "-X", "-d", url("postgres"), "-v", "ON_ERROR_STOP=1",
               "-c", f"CREATE ROLE {role} LOGIN",
               "-c", f"CREATE DATABASE {name} OWNER {role}",
               "-c", f"REVOKE ALL ON DATABASE {name} FROM PUBLIC")
        shadow = dict(STOCKER_PLANNING_DSN=url("planning"), STOCKER_RC1_SHADOW_ACCOUNT=str(uuid4()),
                      STOCKER_RC1_DIRECTORY=str(root / "captures"))
        paper = dict(STOCKER_PAPER_DSN=url("paper"), STOCKER_PAPER_COORDINATOR_DSN=url("paper"))
        init("init-db", shadow)
        init("init-paper-db", paper)
        for name, variables in (("shadow", shadow), ("paper", paper)):
            with (root / f"{name}.env").open("x") as f:
                os.fchmod(f.fileno(), 0o600)
                for key, value in variables.items():
                    f.write(f"{key}='{value}'\n")
    finally:
        pg("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")
    if initialized:
        (root / "initialized").touch(mode=0o600, exist_ok=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    provision(args.binaries, args.destination)
    print("Initialized and stopped the private cluster. No services enabled.")
