#!/usr/bin/env python3
"""Pick the best available iPhone simulator UDID from `xcrun simctl list devices available -j`.

Usage: pick_simulator.py SIMCTL_JSON SDK_VERSION

Chooses an available iPhone on an iOS >= 17 runtime that is not newer than the selected
Xcode's iphonesimulator SDK (major.minor), preferring the newest runtime, then the
lexicographically greatest device name. Prints the UDID on stdout; diagnostics go to stderr.
Exits non-zero when nothing matches.
"""

from __future__ import annotations

import json
import re
import sys

RUNTIME_RE = re.compile(r"SimRuntime\.iOS-(\d+(?:-\d+)*)$")


def version(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", text)[:3])


def pick(data: dict, sdk: str) -> tuple[str, str, str] | None:
    """Return (udid, runtime, name) of the best simulator, or None."""
    sdk_v = version(sdk)
    best = None
    for runtime, devices in data.get("devices", {}).items():
        m = RUNTIME_RE.search(runtime)
        if not m:
            continue
        rt_v = version(m.group(1).replace("-", "."))
        if rt_v < (17,) or rt_v[:2] > sdk_v[:2]:
            continue
        for d in devices:
            name = d.get("name", "")
            if not d.get("isAvailable", True) or not name.startswith("iPhone") or not d.get("udid"):
                continue
            key = (rt_v, name)
            if best is None or key > best[0]:
                best = (key, d["udid"], runtime, name)
    if best is None:
        return None
    return best[1], best[2], best[3]


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} SIMCTL_JSON SDK_VERSION", file=sys.stderr)
        return 2
    path, sdk = argv[1], argv[2]
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    result = pick(data, sdk)
    if result is None:
        print(f"No available iPhone simulator on an iOS >= 17 runtime (SDK {sdk})", file=sys.stderr)
        return 1
    udid, runtime, name = result
    print(f"Selected {name} ({runtime}) {udid}", file=sys.stderr)
    print(udid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
