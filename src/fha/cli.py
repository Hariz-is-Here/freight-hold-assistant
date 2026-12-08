import argparse
import sys

from fha import settings


def cmd_profile(args) -> int:
    from fha import profiling

    config = settings.load()
    out_dir = config.work_dir / "profile"
    if args.what == "headers":
        print(profiling.profile_headers(config.data_dir, out_dir))
    elif args.what == "reference":
        print(profiling.profile_reference(config.data_dir, out_dir))
    else:
        for path in profiling.profile_full(config.data_dir, out_dir):
            print(path)
    return 0


def cmd_check_data(args) -> int:
    from fha import datacheck

    for line in datacheck.check(settings.load()):
        print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fha", description="Freight hold assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    profile = sub.add_parser("profile", help="describe the data files by shape only, with no personal data")
    profile.add_argument("what", choices=["headers", "full", "reference"])
    profile.set_defaults(func=cmd_profile)

    check = sub.add_parser("check-data", help="read every export and company file and report counts and problems")
    check.set_defaults(func=cmd_check_data)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
