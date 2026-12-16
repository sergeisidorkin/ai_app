#!/usr/bin/env python3
"""Replace floated Cordis packages with the set DSH 0.1.5-rc.3 can boot.

``npm install @deepseek-ai/dsh@0.1.5-rc.1`` has no lockfile, so a later
rebuild resolves ``^`` ranges to newer prereleases. That pulled Cordis
4.2.0, cordis-plugin-include 1.2.0 and cordis-plugin-loader 1.2.0. Presets
0.1.5-rc.3 import ``entryListSchema`` from include 1.0.7, and their Cordis
peer is 4.0.2. On 4.2.0 the web UI dies during startup, so nginx returns
502. Cordis 4.0.2 stores the service fiber on ``impl.fiber``.

The script unpacks the published tarballs over every installed copy. It
does not use ``npm install`` inside the tree: that install fails peer
resolution against the floated 4.2 packages.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

PINS = {
    "@deepseek-ai/cordis": "4.0.2",
    "@deepseek-ai/cordis-plugin-loader": "1.0.3",
    "@deepseek-ai/cordis-plugin-include": "1.0.7",
}


def installed_copies(modules: Path, package_name: str) -> list[Path]:
    """Return package directories under ``modules`` named ``package_name``."""
    scope, short = package_name.split("/", 1)
    found = []
    if not modules.is_dir():
        return found
    for package_json in modules.rglob("package.json"):
        package = package_json.parent
        if package.name != short or package.parent.name != scope:
            continue
        if not package_json.is_file():
            continue
        try:
            meta = json.loads(package_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if meta.get("name") == package_name:
            found.append(package)
    return found


def replace_package(target: Path, extracted: Path) -> None:
    """Replace ``target`` with the unpacked npm package in ``extracted``."""
    staging = target.with_name(target.name + ".pin-new")
    if staging.exists():
        shutil.rmtree(staging)
    shutil.copytree(extracted, staging)
    shutil.rmtree(target)
    staging.rename(target)


def extract_npm_tarball(tarball: Path) -> Path:
    destination = tarball.parent / f"{tarball.name}.extracted"
    destination.mkdir()
    with tarfile.open(tarball) as archive:
        kwargs = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
        archive.extractall(destination, **kwargs)
    extracted = destination / "package"
    if not (extracted / "package.json").is_file():
        raise SystemExit(f"{tarball} did not contain a package directory")
    return extracted


def fetch_pinned_package(package_name: str, version: str, work: Path) -> Path:
    spec = f"{package_name}@{version}"
    work.mkdir(parents=True, exist_ok=True)
    subprocess.check_call(
        ["npm", "pack", spec, "--pack-destination", str(work)],
        cwd=work,
    )
    matches = sorted(work.glob("*.tgz"))
    if len(matches) != 1:
        raise SystemExit(f"npm pack {spec} produced {len(matches)} tarballs")
    extracted = extract_npm_tarball(matches[0])
    meta = json.loads((extracted / "package.json").read_text(encoding="utf-8"))
    if meta.get("name") != package_name or meta.get("version") != version:
        raise SystemExit(f"npm pack {spec} unpacked {meta.get('name')}@{meta.get('version')}")
    return extracted


def pin_cordis_packages(modules: Path, extracted_by_name: dict[str, Path]) -> dict[str, int]:
    """Overwrite installed copies. Returns how many directories each pin replaced."""
    replaced: dict[str, int] = {}
    for package_name in PINS:
        extracted = extracted_by_name[package_name]
        copies = installed_copies(modules, package_name)
        if not copies:
            raise SystemExit(f"{package_name} is not installed under {modules}")
        for copy in copies:
            replace_package(copy, extracted)
        replaced[package_name] = len(copies)
    return replaced


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: dsh-pin-cordis NODE_MODULES", file=sys.stderr)
        return 2
    modules = Path(argv[1])
    with tempfile.TemporaryDirectory() as raw:
        work = Path(raw)
        extracted = {
            package_name: fetch_pinned_package(package_name, version, work / package_name.split("/")[-1])
            for package_name, version in PINS.items()
        }
        # fetch creates the tarball inside work / short, so each pack dir must exist
        replaced = pin_cordis_packages(modules, extracted)
    for package_name, count in replaced.items():
        print(f"pinned {package_name}@{PINS[package_name]} ({count} copies)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
