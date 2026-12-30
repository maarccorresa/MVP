import argparse
import json
import os
from pathlib import Path

from .worker import watch, import_file, import_options
from .store import connect, initialize

def main():
    parser = argparse.ArgumentParser(description="MVP: migración local de clientes")
    parser.add_argument("command", choices=["serve", "watch", "import"])
    parser.add_argument("path", nargs="?")
    args = parser.parse_args()
    if args.command == "serve":
        from .web import serve
        serve()
    elif args.command == "watch":
        watch()
    else:
        if not args.path:
            parser.error("Indica un archivo")
        # CLI import must not share a write worker.
        import fcntl
        db = Path(os.environ.get("MVP_DB", "data/clients.sqlite3"))
        conn = connect(db)
        with db.with_suffix(".worker.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            initialize(conn)
            mapping, banks = import_options(Path(args.path))
            result = import_file(conn, args.path, mapping, banks, os.environ.get("MVP_REGION", "ES"))
            print(json.dumps({k: v for k, v in result.items() if k != "fingerprint"}, ensure_ascii=False))
            if result["status"] != "done":
                raise SystemExit(1)

if __name__ == "__main__":
    main()
