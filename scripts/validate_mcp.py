"""Check tool registration without connecting to SOLIDWORKS."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import policy  # noqa: E402

REQUIRED_TOOLS = policy.registered_names()


def main() -> None:
    import server
    from gate import DISCOVERY_TOOLS

    actual = set(server.mcp._tool_manager._tools) - set(DISCOVERY_TOOLS)
    if actual != REQUIRED_TOOLS:
        raise SystemExit(f"Review missing or unclassified tools: {sorted(REQUIRED_TOOLS ^ actual)}")
    if server._automation_loaded:
        raise SystemExit("Startup loaded the CAD automation modules.")
    print(f"Registered {len(actual)} classified tools. CAD automation is inactive.")


if __name__ == "__main__":
    main()
