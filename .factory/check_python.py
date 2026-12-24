# SPDX-License-Identifier: Apache-2.0
"""Check the interpreter before installation or a factory command."""
import sys


def require_python(version):
    if version[:2] < (3, 14):
        print(f"Software Factory requires Python 3.14 or later. python3 is {version[0]}.{version[1]}.", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    require_python(sys.version_info)
