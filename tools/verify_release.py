"""Verify Kas Control release files against paired .sha256 files or SHA256SUMS."""

import argparse
import hashlib
from http.client import HTTPException
from itertools import count
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote
from urllib.request import Request, urlopen


RELEASES_URL = "https://api.github.com/repos/Startupingarage/kas-control/releases"
CHECKSUM = re.compile(r"\s*([0-9a-fA-F]{64})(?=\s|$)")
SUMS_LINE = re.compile(r"\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
SUMS_NAMES = ("SHA256SUMS", "SHA256SUMS.txt")


def read_sums(assets, open_asset):
    sums = {}
    for name in SUMS_NAMES:
        if name in assets:
            with open_asset(assets[name]) as sums_file:
                for raw in sums_file.read().decode("utf-8-sig", errors="replace").splitlines():
                    if match := SUMS_LINE.match(raw):
                        sums.setdefault(match[2], match[1].lower())
    return sums


def open_github(path, accept="application/vnd.github+json"):
    request = Request(
        f"{RELEASES_URL}/{path}",
        headers={"Accept": accept, "User-Agent": "kas-control-release-verifier"},
    )
    if token := os.environ.get("GITHUB_TOKEN"):
        # The asset endpoint can redirect to a separate download host.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return urlopen(request, timeout=60)


def github_json(path):
    with open_github(path) as response:
        return json.load(response)


def verify_assets(assets, open_asset, strict=False):
    exit_code = 0
    sums = read_sums(assets, open_asset)
    for name in sorted(assets):
        if name.endswith(".sha256") or name in SUMS_NAMES:
            continue

        checksum_name = f"{name}.sha256"
        if checksum_name in assets:
            with open_asset(assets[checksum_name]) as checksum_file:
                line = checksum_file.readline().decode("utf-8-sig", errors="replace")
            match = CHECKSUM.match(line)
            expected = match[1].lower() if match else None
        elif name in sums:
            expected = sums[name]
        else:
            print(f"no-checksum {name}")
            if strict:
                exit_code = 1
            continue

        if expected:
            with open_asset(assets[name]) as asset_file:
                digest = hashlib.file_digest(asset_file, "sha256").hexdigest()
            if digest == expected:
                print(f"ok {name}")
                continue

        print(f"mismatch {name}")
        exit_code = 1
    return exit_code


def verify_github(tag, strict=False):
    release = github_json(f"tags/{quote(tag, safe='')}")
    assets = {}
    for page in count(1):
        batch = github_json(f"{release['id']}/assets?per_page=100&page={page}")
        assets.update((asset["name"], asset["id"]) for asset in batch)
        if len(batch) < 100:
            break

    return verify_assets(
        assets, lambda asset_id: open_github(f"assets/{asset_id}", "application/octet-stream"), strict
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Set GITHUB_TOKEN for private GitHub releases. "
        "Exit codes: 0 all verified or unchecked, 1 mismatch (or unchecked with --strict), 2 error.",
    )
    parser.add_argument("tag", nargs="?", default="v4.0", help="release tag (default: v4.0)")
    parser.add_argument("--local", type=Path, metavar="DIR", help="verify files offline")
    parser.add_argument("--strict", action="store_true", help="fail when a file has no checksum")
    args = parser.parse_args(argv)

    try:
        if args.local is not None:
            files = {path.name: path for path in args.local.iterdir() if path.is_file()}
            return verify_assets(files, lambda path: path.open("rb"), args.strict)
        return verify_github(args.tag, args.strict)
    except (OSError, ValueError, KeyError, HTTPException) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
