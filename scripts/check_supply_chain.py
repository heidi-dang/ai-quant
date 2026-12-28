#!/usr/bin/env python3
"""Offline candidate inventory for committed source and explicitly reviewed locks."""
import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
WHEELS = {
    "coverage": {
        "version": "7.10.7", "artifact": "coverage-7.10.7-py3-none-any.whl",
        "sha256": "f7941f6f2fe6dd6807a1208737b8a0cbcf1cc6d7b07d24998ad2d63590868260",
        "license": "Apache-2.0", "license_sha256": "0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594",
        "metadata_sha256": "1e6290e4c591bef7847b3919885a42e0fe27ec10fedca4a130ef7ef571cafd46",
        "lock": "requirements/coverage.txt", "scope": "optional-development",
        "marker": None, "requires": [],
    },
    "psycopg": {
        "version": "3.3.11", "artifact": "psycopg-3.3.11-py3-none-any.whl",
        "sha256": "df7bcaeacddfe33dd05bf8d83b1ea575af3a1f79346f6a675f5f78d32eccc94e",
        "license": "LGPL-3.0-only", "license_sha256": "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118",
        "metadata_sha256": "b28f5b0d98f269aa25c565d5f47ed9707af16d3caa72b8c2781e8fe7697a504b",
        "lock": "requirements/paper-postgres.txt", "scope": "optional-paper-linux",
        "marker": None, "requires": ["typing-extensions>=4.6; python_version < '3.13'", "system libpq"],
    },
    "typing-extensions": {
        "version": "4.16.0", "artifact": "typing_extensions-4.16.0-py3-none-any.whl",
        "sha256": "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
        "license": "PSF-2.0", "license_sha256": "3b2f81fe21d181c499c59a256c8e1968455d6689d269aa85373bfb6af41da3bf",
        "metadata_sha256": "b05084ca1d50879865178d9fff9fabeab61bdfb1f361bfbde95421ffc8f9be46",
        "lock": "requirements/paper-postgres.txt", "scope": "optional-paper-linux",
        "marker": "python_version < '3.13'", "requires": [],
    },
}
DEBS = {
    "postgresql-16": "bf1f4e1f6b755ce4da092cfb0abe4ff997d3e72083f8232b6eaa1e20b1ad792c",
    "postgresql-client-16": "035f46ef7c74e717ee1136f6483640ddd7295b516086d5c1df9bf5f840044587",
}
DEB_VERSION = "16.16-0ubuntu0.24.04.1"
PIN = re.compile(r"([a-z0-9-]+)==([0-9]+(?:\.[0-9]+)+)(?:\s*;\s*([^;]+?))?\s+--hash=sha256:([a-f0-9]{64})")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(manifest):
    return (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode()


def parse_lock(path, text):
    entries = []
    seen = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = PIN.fullmatch(line)
        if not match:
            raise ValueError("unsupported or unpinned lock entry")
        name, version, marker, sha256 = match.groups()
        row = WHEELS.get(name)
        if (row is None or name in seen or (version, marker, sha256, path) !=
                (row["version"], row["marker"], row["sha256"], row["lock"])):
            raise ValueError("unreviewed wheel pin, scope, marker or duplicate")
        seen.add(name)
        entries.append(dict(row, name=name, kind="python-wheel",
                            metadata_url=f"https://pypi.org/pypi/{name}/{version}/json",
                            integrity="reviewed SHA256 lock, not a signature"))
    return entries


def parse_actions(text):
    result = {}
    for line in text.splitlines():
        if not re.search(r"\buses\s*:", line):
            continue
        match = re.fullmatch(r"\s*(?:-\s*)?uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@([a-f0-9]{40})(?:\s+#.*)?\s*", line)
        if not match:
            raise ValueError("unsupported or unpinned workflow action")
        name, commit = match.groups()
        result[(name, commit)] = {"kind": "github-action", "name": name, "commit": commit,
                                  "source": f"https://github.com/{name}/commit/{commit}",
                                  "scope": "ci", "license": "NOASSERTION",
                                  "integrity": "exact Git commit pin; artifact/transitive closure unverified"}
    return list(result.values())


def parse_debs(text):
    # This deliberately recognizes the reviewed workflow acquisition pattern only.
    versions = re.findall(r"^\s*version=([^\s]+)\s*$", text, re.M)
    pins = re.findall(r"^\s*(postgresql(?:-client)?-16)\)\s+digest=([a-f0-9]{64})\s*;;\s*$", text, re.M)
    if versions != [DEB_VERSION] or len(pins) != len(DEBS) or dict(pins) != DEBS:
        raise ValueError("PostgreSQL fixture package lock changed or missing")
    return [{"kind": "ubuntu-deb", "name": name, "version": DEB_VERSION,
             "sha256": sha, "artifact": f"{name}_{DEB_VERSION}_amd64.deb",
             "scope": "ci-paper-fixture-linux-amd64", "license": "NOASSERTION",
             "upstream_license": "PostgreSQL",
             "integrity": "CI APT metadata + SHA256 lock, distro closure unverified"}
            for name, sha in sorted(DEBS.items())]


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args],
                                   stderr=subprocess.DEVNULL)


def tree_inventory(root, revision):
    if revision != "HEAD" and re.fullmatch(r"[a-f0-9]{40}", revision) is None:
        raise ValueError("revision must be HEAD or full commit SHA")
    commit = git(root, "rev-parse", "--verify", revision + "^{commit}").decode().strip()
    tree = git(root, "rev-parse", commit + "^{tree}").decode().strip()
    files = []
    contents = {}
    for entry in git(root, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if not entry:
            continue
        info, path_bytes = entry.split(b"\t", 1)
        mode, kind, oid = info.decode().split()
        path = path_bytes.decode("utf-8")
        pure = PurePosixPath(path)
        if (kind != "blob" or mode not in ("100644", "100755") or pure.is_absolute()
                or ".." in pure.parts or any(ord(c) < 32 for c in path) or path in contents):
            raise ValueError("unsupported Git tree entry")
        data = git(root, "cat-file", "blob", oid)
        blob_hash = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if blob_hash != oid:
            raise ValueError("Git blob identity mismatch")
        contents[path] = data
        files.append({"path": path, "mode": mode, "git_blob": oid,
                      "bytes": len(data), "sha256": digest(data)})
    if not files:
        raise ValueError("empty source inventory")
    return commit, tree, sorted(files, key=lambda row: row["path"]), contents


def import_inventory(contents):
    # Static absolute imports only. Dynamic imports, native linkage and shell
    # executables require separate evidence.
    occurrences = {}
    for path, data in contents.items():
        if not path.endswith(".py"):
            continue
        for node in ast.walk(ast.parse(data, filename=path)):
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots = [node.module.split(".")[0]]
            else:
                roots = []
            for name in roots:
                occurrences.setdefault(name, set()).add(path)
    local = {"ai_quant", "scripts", "tests"}
    wheel_imports = {"coverage": "coverage", "psycopg": "psycopg",
                     "typing_extensions": "typing-extensions"}
    records = []
    for name, paths in sorted(occurrences.items()):
        if name in local:
            kind = "project"
        elif name in sys.stdlib_module_names:
            kind = "stdlib"
        elif name in wheel_imports:
            kind = "locked-wheel"
        else:
            raise ValueError("unreviewed absolute import; dependency review required")
        records.append({"module": name, "kind": kind, "files": sorted(paths)})
    return records


def build(root, revision="HEAD"):
    commit, tree, files, contents = tree_inventory(root, revision)
    project = tomllib.loads(contents["pyproject.toml"].decode())["project"]
    if project.get("dependencies") != [] or project.get("optional-dependencies"):
        raise ValueError("runtime manifest changed; inventory review required")
    locks = sorted(path for path in contents if path.startswith("requirements/"))
    if set(locks) != {row["lock"] for row in WHEELS.values()}:
        raise ValueError("unexpected or missing requirement lock")
    deps = [row for path in locks for row in parse_lock(path, contents[path].decode())]
    if {row["name"] for row in deps} != set(WHEELS):
        raise ValueError("incomplete reviewed wheel inventory")
    workflows = sorted(path for path in contents if path.startswith(".github/workflows/"))
    if workflows != [".github/workflows/ci.yml"]:
        raise ValueError("workflow inventory changed; review required")
    ci = contents[workflows[0]].decode()
    actions = parse_actions(ci)
    if not actions:
        raise ValueError("no action pins found")
    deps.extend(actions)
    deps.extend(parse_debs(ci))
    return {
        "schema": "ai-quant-source-dependency-inventory-v1",
        "source": {"commit": commit, "tree": tree, "project": project["name"],
                   "version": project["version"], "python_range": project["requires-python"],
                   "license": "NOASSERTION", "files": files,
                   "static_imports": import_inventory(contents)},
        "dependencies": sorted(deps, key=lambda row: (row["kind"], row["name"], row.get("commit", ""))),
        "limitations": {
            "vulnerability_scan": "NOT_RUN", "signature_verification": "NOT_RUN",
            "system_dependency_closure": "UNKNOWN",
            "runtime_external_requirements": ["CPython 3.12/3.13 patch not fully pinned",
                                               "libpq", "libseccomp", "glibc", "OS runtime libraries"],
            "action_transitive_dependencies": "UNKNOWN", "runner_image": "FLOATING",
            "project_license": "NOASSERTION", "g19_qualified": False,
        },
    }


def verify_file(path, expected_sha):
    if path.is_symlink() or not path.is_file():
        raise ValueError("required artifact missing or not a regular file")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected_sha:
        raise ValueError("artifact checksum mismatch")


def verify_artifacts(manifest, wheel_dir=None, deb_dir=None):
    verified = []
    for row in manifest["dependencies"]:
        directory = wheel_dir if row["kind"] == "python-wheel" else deb_dir if row["kind"] == "ubuntu-deb" else None
        if directory is not None:
            verify_file(directory / row["artifact"], row["sha256"])
            verified.append(row["artifact"])
    return verified


def validate_manifest(data, expected):
    # Require exact canonical bytes; no duplicate JSON keys, hidden fields or
    # alternate encodings can pass by round-tripping through a permissive parser.
    if data != encode(expected):
        raise ValueError("inventory does not match exact committed candidate and reviewed locks")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--verify", type=Path, help="verify canonical inventory JSON")
    parser.add_argument("--wheel-dir", type=Path, help="verify all reviewed wheel artifacts by SHA256")
    parser.add_argument("--deb-dir", type=Path, help="verify both reviewed Debian fixture artifacts by SHA256")
    args = parser.parse_args()
    manifest = build(ROOT, args.revision)
    verified = verify_artifacts(manifest, args.wheel_dir, args.deb_dir)
    if args.verify:
        validate_manifest(args.verify.read_bytes(), manifest)
        print(f"Inventory matches committed candidate; {len(verified)} requested artifacts verified. G19 unqualified.")
    else:
        print(encode(manifest).decode(), end="")


if __name__ == "__main__":
    main()
