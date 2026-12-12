"""Write the git submodules under one folder as an OSV-Scanner custom lockfile.

Used by .github/workflows/osv.yml to check the calls library's C submodules
(native/domovoi-calls/third_party: libsodium, opus, libuv, libudx) against
OSV's commit-level advisories. The commits come from the tree itself (the
gitlinks, `git ls-tree`), so the submodules don't need to be checked out,
and the repository URLs from .gitmodules. The output is the custom lockfile
format OSV-Scanner documents ("results" -> "packages" -> "package" with a
name and a commit), read with `-L osv-scanner:<file>`.

Usage: python3 scripts/dev/osv_submodules.py <folder>  (JSON on stdout)

Exits 1, printing why, when the folder holds no submodule or one has no
URL in .gitmodules: a scan of nothing must not pass as a clean scan.
"""

from __future__ import annotations

import json
import subprocess
import sys


def gitlinks(ls_tree: str) -> dict[str, str]:
    """path -> commit for every submodule entry (mode 160000) of `git ls-tree` output."""
    found = {}
    for line in ls_tree.splitlines():
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[0] == "160000" and parts[1] == "commit":
            found[path] = parts[2]
    return found


def urls(config: str) -> dict[str, str]:
    """path -> url from `git config -f .gitmodules --get-regexp` output."""
    paths, links = {}, {}
    for line in config.splitlines():
        key, _, value = line.partition(" ")
        name, dot, field = key.rpartition(".")
        if not dot or not name.startswith("submodule."):
            continue
        name = name[len("submodule."):]
        if field == "path":
            paths[name] = value
        elif field == "url":
            links[name] = value
    return {paths[n]: links[n] for n in paths if n in links}


def package_name(url: str) -> str:
    """https://github.com/org/repo(.git) -> github.com/org/repo, as the docs' example names it."""
    name = url.split("://", 1)[-1]
    return name[:-4] if name.endswith(".git") else name


def lockfile(folder: str, ls_tree: str, config: str) -> dict:
    links = gitlinks(ls_tree)
    if not links:
        raise SystemExit(f"no submodule under {folder}: nothing to scan")
    where = urls(config)
    missing = sorted(p for p in links if p not in where)
    if missing:
        raise SystemExit(f"no URL in .gitmodules for: {', '.join(missing)}")
    packages = [{"package": {"name": package_name(where[p]), "commit": links[p]}}
                for p in sorted(links)]
    return {"results": [{"packages": packages}]}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    folder = argv[1].rstrip("/")
    ls_tree = subprocess.run(["git", "ls-tree", "HEAD", folder + "/"],
                             check=True, capture_output=True, text=True).stdout
    config = subprocess.run(["git", "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\."],
                            check=True, capture_output=True, text=True).stdout
    doc = lockfile(folder, ls_tree, config)
    for p in doc["results"][0]["packages"]:
        print(f"{p['package']['name']} @ {p['package']['commit']}", file=sys.stderr)
    json.dump(doc, sys.stdout, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
