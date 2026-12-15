"""Fake CTS command line (local tests only).

  python -m fake_cts_api serve   --db work/fake-cts.db [--port 9315] [--user dps-service] [--password ...]
  python -m fake_cts_api add-job --db work/fake-cts.db --file <document> --cp CP-1001 --type ONBOARDING
  python -m fake_cts_api show    --db work/fake-cts.db [--job <job_id>]

serve: the CTS gateway on http://127.0.0.1:<port> (login, intermediate-covenants, and the two proposed endpoints).
The login user and password come from --user / --password, else CTS_API_USER / CTS_API_PASSWORD, else dps-service /
dps-local. Point DPS at it with CTS_API_BASE=http://127.0.0.1:<port> and CTS_DB_URL=sqlite:///<the --db file>.
add-job: what Core does on an upload (cov_document_upload row + cov_document_job row with status PENDING).
show: the jobs (status, error_message) or one job's saved covenants and figures.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from pathlib import Path

from fake_cts_api import fake_cts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fake_cts_api", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the fake CTS gateway")
    s.add_argument("--db", type=Path, required=True)
    s.add_argument("--port", type=int, default=9315)
    s.add_argument("--user", default=os.environ.get("CTS_API_USER") or "dps-service")
    s.add_argument("--password", default=os.environ.get("CTS_API_PASSWORD") or "dps-local")
    a = sub.add_parser("add-job", help="upload a document and create its job (status PENDING)")
    a.add_argument("--db", type=Path, required=True)
    a.add_argument("--file", type=Path, required=True)
    a.add_argument("--cp", required=True)
    a.add_argument("--type", default="ONBOARDING", help="ONBOARDING, AMENDMENT or MONITORING")
    n = sub.add_parser("pending", help="print how many jobs are PENDING or IN_PROGRESS (0 when there is no database)")
    n.add_argument("--db", type=Path, required=True)
    w = sub.add_parser("show", help="list the jobs, or one job's saved rows")
    w.add_argument("--db", type=Path, required=True)
    w.add_argument("--job")
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        args.db.parent.mkdir(parents=True, exist_ok=True)
        # the fixed token is random and never printed: DPS must log in, as against the real CTS
        _srv, url = fake_cts.serve(args.db, os.urandom(16).hex(), args.port, user=args.user, password=args.password)
        print(f"fake CTS at {url} (database {args.db.resolve()}; login user {args.user}). Stop with Ctrl+C.",
              flush=True)  # fmt: skip
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            return 0
    if args.cmd == "pending":
        if not args.db.is_file():
            print(0)
            return 0
        with fake_cts.connect(args.db) as c:
            print(c.execute("SELECT COUNT(*) FROM cov_document_job WHERE status IN ('PENDING', 'IN_PROGRESS')")
                  .fetchone()[0])  # fmt: skip
        return 0
    if args.cmd == "add-job":
        if not args.file.is_file():
            print(f"no such file: {args.file}", file=sys.stderr)
            return 2
        args.db.parent.mkdir(parents=True, exist_ok=True)
        fake_cts.connect(args.db).close()
        doc = fake_cts.add_document(args.db, args.file, args.cp)
        print(fake_cts.add_job(args.db, doc, args.cp, args.type))
        return 0
    if args.job:
        out = {"job": fake_cts.job(args.db, args.job), "covenants": fake_cts.covenants(args.db, args.job),
               "staging_values": fake_cts.staging_values(args.db, args.job)}  # fmt: skip
    else:
        with fake_cts.connect(args.db) as c:
            out = [dict(r) for r in c.execute(
                "SELECT job_id, cp_id, type_of_job, status, error_message, updated_at FROM cov_document_job"
                " ORDER BY created_at")]  # fmt: skip
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
