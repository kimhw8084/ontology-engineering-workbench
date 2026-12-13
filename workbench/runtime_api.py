"""Start the integrated local reference runtime using synthetic fixtures only."""
import argparse
import os

from .api import make_server
from .core import Invalid
from .deployment_config import preflight_reference_config
from .runtime import IntegratedRuntime
from .tri_source import read_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--workers", type=int, default=64)
    args = parser.parse_args()
    config = read_json(args.config, 2 * 1024 * 1024)
    preflight_reference_config(config, os.environ)
    tokens = {}
    for principal, env_name in config["token_env"].items():
        tokens[principal] = os.environ[env_name]
    service = IntegratedRuntime(args.state, config["projects"])
    server = make_server(service, tokens, args.port, max_workers=args.workers)
    print(f"SYNTHETIC ONLY integrated runtime http://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
