"""Command line: `python -m prtriage serve` or `python -m prtriage triage OWNER/REPO NUMBER`."""
import argparse
import logging
import os
import re
import sys

from . import server, triage
from .config import Config
from .github import GitHub


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="prtriage", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="receive GitHub webhooks")
    one = sub.add_parser("triage", help="triage one PR and print the result")
    one.add_argument("repo", help="owner/name")
    one.add_argument("number", type=int)
    one.add_argument("--apply", action="store_true",
                     help="act on GitHub; also needs DRY_RUN=false, otherwise this stays a dry run")
    args = parser.parse_args(argv)

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config.from_env()
    auth = cfg.make_auth()
    if args.command == "serve":
        server.serve(cfg, auth)
        return 0

    if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo):
        parser.error("repo must look like owner/name")
    installation = auth.installation_for(args.repo)
    gh = GitHub(cfg.api_url, lambda: auth.token(installation))
    plan, actions = triage.run(gh, args.repo, args.number, cfg, auth.login(), dry_run=cfg.dry_run or not args.apply)
    if plan:
        print(plan.comment)
    print("\n".join(actions) or "nothing to do")
    return 0


if __name__ == "__main__":
    sys.exit(main())
