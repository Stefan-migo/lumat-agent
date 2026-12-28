"""CLI for gateway provisioning, owner transfer and passphrase recovery.

Passphrases are read from stdin only (never argv, environment or logs). The
state file stores only a bcrypt hash; no plaintext is written anywhere.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from app.backup_gateway.state import StateError, StateStore
from app.backup_gateway.tickets import DownloadLimiter, RateLimitExceeded


def _state_dir(args: argparse.Namespace) -> Path:
    raw = getattr(args, "state_dir", None)
    if raw is None:
        raw = os.environ.get("BACKUP_GATEWAY_STATE_DIR", "/state")
    if not raw.strip():
        raise SystemExit("backup_gateway: state directory must not be empty")
    return Path(raw)


def _bcrypt_rounds() -> int:
    raw = os.environ.get("BACKUP_GATEWAY_BCRYPT_ROUNDS", "12")
    try:
        rounds = int(raw)
    except ValueError:
        return 12
    return max(4, min(31, rounds))


def _clear_download_limits(store: StateStore) -> None:
    """Clear persisted quotas after a committed owner or passphrase change.

    The committed state is never rolled back, so a cleanup failure is reported
    as a warning instead of failing an operation that already succeeded.
    """
    limiter = DownloadLimiter(lambda: 0.0, state_dir=store.state_dir)
    try:
        limiter.clear_all()
    except RateLimitExceeded:
        print(
            "backup_gateway: state updated but download limits could not be cleared",
            file=sys.stderr,
        )


def _read_passphrase() -> str:
    line = sys.stdin.readline()
    return line.rstrip("\r\n")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.backup_gateway.cli",
        description="LUMAT backup gateway state management",
    )
    parser.add_argument(
        "--state-dir",
        default=None,
        help="gateway state directory (default: BACKUP_GATEWAY_STATE_DIR or /state)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    provision = sub.add_parser("provision", help="initialize gateway owner and passphrase")
    provision.add_argument("--username", required=True)
    provision.add_argument("--state-dir", dest="sub_state_dir", default=None)

    transfer = sub.add_parser(
        "transfer-owner",
        help="transfer gateway owner and rotate the passphrase reading it from stdin",
    )
    transfer.add_argument("--username", required=True)
    transfer.add_argument("--state-dir", dest="sub_state_dir", default=None)

    recover = sub.add_parser(
        "recover-passphrase", help="reset gateway passphrase reading it from stdin"
    )
    recover.add_argument("--username", required=True)
    recover.add_argument("--state-dir", dest="sub_state_dir", default=None)

    status = sub.add_parser("status", help="show non-secret gateway metadata")
    status.add_argument("--state-dir", dest="sub_state_dir", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if getattr(args, "sub_state_dir", None) is not None:
        args.state_dir = args.sub_state_dir
    store = StateStore(_state_dir(args))
    try:
        if args.command == "provision":
            passphrase = _read_passphrase()
            store.provision(
                args.username,
                passphrase,
                bcrypt_rounds=_bcrypt_rounds(),
            )
            print(f"provisioned gateway owner {args.username}")
            return 0
        if args.command == "transfer-owner":
            passphrase = _read_passphrase()
            store.check_owner_change(args.username, passphrase, match_owner=False)
            state = store.transfer_owner(
                args.username,
                passphrase,
                bcrypt_rounds=_bcrypt_rounds(),
            )
            _clear_download_limits(store)
            print(f"gateway owner transferred to {state.owner_username}")
            return 0
        if args.command == "recover-passphrase":
            passphrase = _read_passphrase()
            store.check_owner_change(args.username, passphrase, match_owner=True)
            state = store.recover_passphrase(
                args.username,
                passphrase,
                bcrypt_rounds=_bcrypt_rounds(),
            )
            _clear_download_limits(store)
            print(f"gateway passphrase recovered for {state.owner_username}")
            return 0
        if args.command == "status":
            state = store.load()
            print(
                json.dumps(
                    {
                        "owner_username": state.owner_username,
                        **state.key_metadata(),
                    },
                    separators=(",", ":"),
                )
            )
            return 0
    except StateError as exc:
        print(f"backup_gateway: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
