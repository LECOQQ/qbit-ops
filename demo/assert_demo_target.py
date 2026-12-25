"""Exit non-zero unless `qbit-ops`, run from here, would talk to the demo
seeder.

`make demo-tui` and `guard.tape` run it before anything that could change
a library. It reads the configuration as `qbit-ops` does and contacts
nothing.
"""

from __future__ import annotations

import sys

from _demo_support import SeedError, assert_demo_host
from seed_instance import EXPECTED_PORT

from qbit_ops.config import ConfigError, load_qbit_config


def main() -> int:
    try:
        host = load_qbit_config(apply_settings=False).host
        assert_demo_host(host, expected_port=EXPECTED_PORT)
    except (ConfigError, SeedError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
