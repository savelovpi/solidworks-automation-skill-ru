"""Dispatch only registered native workflow cases."""
import argparse
import importlib
from golden_workflow_support import CASE_REGISTRY


def main(argv=None):
    """Preserve the selected case's terminal state, evidence and exit code requirements."""
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("--case", choices=sorted(CASE_REGISTRY), required=True)
    args, remaining = parser.parse_known_args(argv)
    return importlib.import_module(CASE_REGISTRY[args.case]["module"]).main(remaining)


if __name__ == "__main__":
    raise SystemExit(main())
