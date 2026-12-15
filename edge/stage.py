#!/usr/bin/env python3
"""Stage fixture packages and HttpRouter entities for a local Edge node.

For each selected suite case this links the case's package.webc into
$STATE/webc as wasmopticon--<slug>@0.0.0-s<sha8>.webc, links every WebC in
the case's offline registries as <ns>--<name>@<version>.webc, and writes a
"deployed as written" router to $STATE/routers/<slug>.yaml from the case's
.anybuild/wasmer/app.yaml. $STATE/index.json maps WebC SHA-256 to the package
identity Edge will see; the wasmer-edge shim reads it.

Every Edge.js case (a package that depends on wasmer/edgejs-quickjs) also gets
an external-engine package derived into $STATE/derived/: the same package with
the dependency and command module switched to wasmer/edgejs, as Anybuild's
`edgejs_engine = "external"` builds it. It is linked as
wasmopticon--<slug>-external@0.0.0-s<sha8>.webc, and index.json maps the
QuickJS package's SHA-256 to it under "external".

Edge reads the WebC directory only at startup, so restart the node after
staging (edge/node.sh restart).
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
spec = importlib.util.spec_from_file_location("wasix_suite", ROOT / "wasix-suite.py")
suite = importlib.util.module_from_spec(spec)
spec.loader.exec_module(suite)

# Offline registries the fixtures pass to `wasmer run --include-webc`,
# relative to the fixture directory, plus the shared ones.
CASE_REGISTRIES = (".suite/registry", ".anybuild/suite/registry", ".anybuild/registry")
SHARED_REGISTRIES = (ROOT / "python/wasix-suite-support/.anybuild/registry",)


def slug(label):
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def digest(path, cache={}):
    path = Path(path).resolve()
    key = (path, path.stat().st_mtime_ns, path.stat().st_size)
    if key not in cache:
        with path.open("rb") as handle:
            cache[key] = hashlib.file_digest(handle, "sha256").hexdigest()
    # Edge (wasmer's WebcHash::for_file) caches the hash in <name>.sha256 next
    # to the real file and trusts it unchecked; drop one left from before a rebuild.
    sidecar = path.with_name(path.name + ".sha256")
    if sidecar.is_file() and sidecar.read_bytes().hex() != cache[key]:
        sidecar.unlink()
    return cache[key]


def registry_webcs(directory):
    """Yield (namespace, name, version, path) for an ns/name/version.webc tree."""
    directory = Path(directory)
    if not directory.is_dir():
        return
    for path in sorted(directory.glob("*/*/*.webc")):
        namespace, name = path.parent.parent.name, path.parent.name
        yield namespace, name, path.stem, path


def derive_external(package, sha, derived, wasmer):
    """Rebuild a QuickJS Edge.js package for the external engine; return its path, or None if not Edge.js.

    Unpacks the package, points the dependency and the command module at
    wasmer/edgejs (main-args, runner and cwd stay), drops the `atom`
    annotation that `wasmer package build` rejects, and rebuilds. The result
    is kept per QuickJS SHA-256, so a restage without --clean reuses it.
    """
    out = derived / f"{sha}.webc"
    if out.is_file():
        return out
    if not suite.edgejs_quickjs(package):
        return None
    if not wasmer:
        raise SystemExit("deriving external Edge.js packages needs --wasmer or WASMER_V2")
    # An unpacked package needs up to ~300 MB; derive one at a time next to the output.
    with tempfile.TemporaryDirectory(dir=derived, prefix="unpack.") as tmp:
        unpacked = Path(tmp) / "pkg"
        subprocess.run([wasmer, "package", "unpack", str(package), "--out-dir", str(unpacked)], check=True, stdout=subprocess.DEVNULL)
        manifest = unpacked / "wasmer.toml"
        text = manifest.read_text()
        if not re.search(r'^"wasmer/edgejs-quickjs" = ', text, re.M):
            return None
        text = re.sub(r'^"wasmer/edgejs-quickjs" = ', '"wasmer/edgejs" = ', text, flags=re.M)
        text = re.sub(r'^module = "wasmer/edgejs-quickjs:', 'module = "wasmer/edgejs:', text, flags=re.M)
        text = re.sub(r"^atom = .*\n", "", text, flags=re.M)
        manifest.write_text(text)
        partial = Path(tmp) / "external.webc"
        subprocess.run([wasmer, "package", "build", str(manifest), "--out", str(partial)], check=True, stdout=subprocess.DEVNULL)
        partial.replace(out)
    return out


def app_yaml(case_dir, package):
    for candidate in (package.parent.parent / "wasmer/app.yaml", case_dir / ".anybuild/wasmer/app.yaml"):
        if candidate.is_file():
            return candidate, yaml.safe_load(candidate.read_text()) or {}
    return None, {}


def router(name, package_id, app, env=None, command=None, args=None, memory=None):
    env_vars = {**{k: str(v) for k, v in (app.get("env") or {}).items()}, **(env or {})}
    wasi = {}
    if env_vars:
        wasi["env_vars"] = [{"name": k, "value": v} for k, v in env_vars.items()]
    if args:
        wasi["cli_args"] = list(args)
    capabilities = {"web_gateway": {"expose_detailed_errors": True}}
    if wasi:
        capabilities["wasi"] = wasi
    limit = memory or ((app.get("capabilities") or {}).get("memory") or {}).get("limit")
    if limit:
        capabilities["memory"] = {"limit": limit}
    spawn = {"source": package_id, "capabilities": capabilities}
    if command:
        spawn["command"] = command
    return {
        "kind": "wasmer.io/HttpRouter.v1alpha1",
        "meta": {"name": name},
        "spec": {"domains": [f"{name}.edge.localhost"], "routes": [{"handler": {"spawn": spawn}}]},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path(os.environ.get("EDGE_STATE", "")) or None, required="EDGE_STATE" not in os.environ)
    parser.add_argument("--filter", action="append", default=[])
    parser.add_argument("--registry-dir", type=Path, default=os.environ.get("REGISTRY_DIR"), help="shared Edge.js offline registry")
    parser.add_argument("--clean", action="store_true", help="remove previously staged links, routers and derived packages first")
    parser.add_argument("--wasmer", default=os.environ.get("WASMER_V2"), help="wasmer CLI that rebuilds external Edge.js packages [$WASMER_V2]")
    args = parser.parse_args()

    state = args.state.resolve()
    webc_dir, routers_dir, derived = state / "webc", state / "routers", state / "derived"
    for directory in (webc_dir, routers_dir, derived):
        directory.mkdir(parents=True, exist_ok=True)
    if args.clean:
        for item in [*webc_dir.glob("*.webc"), *routers_dir.glob("*.yaml")]:
            item.unlink()
        shutil.rmtree(derived)
        derived.mkdir()

    index_path = state / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() and not args.clean else {"webc": {}, "cases": {}}
    index.setdefault("external", {})
    staged = {}  # file name -> sha256
    for link in webc_dir.glob("*.webc"):
        staged[link.name] = digest(link)

    def link(target, file_name):
        sha = digest(target)
        if staged.get(file_name, sha) != sha:
            raise SystemExit(f"conflicting WebC for {file_name}: {target} differs from the staged copy")
        destination = webc_dir / file_name
        if not destination.exists():
            destination.symlink_to(target.resolve())
        staged[file_name] = sha
        identity = file_name.removesuffix(".webc").replace("--", "/", 1)
        index["webc"][sha] = identity
        return sha, identity

    configs = suite.tomllib.loads((ROOT / "wasix-suite.toml").read_text())["fixtures"]
    shared = [d for d in (*SHARED_REGISTRIES, args.registry_dir) if d]
    count = 0
    missing = []
    for name in suite.discover():
        config = configs.get(name, {})
        if config.get("skip"):
            continue
        for label, package_path, _, profile_env in suite.cases(name, config):
            if args.filter and not any(p in label or fnmatchcase(label, p) for p in args.filter):
                continue
            case_dir = ROOT / name
            package = case_dir / package_path
            if not package.is_file():
                missing.append(label)
                continue
            for registry in [*(case_dir / r for r in CASE_REGISTRIES), *shared]:
                for namespace, pkg, version, path in registry_webcs(registry):
                    link(path, f"{namespace}--{pkg}@{version}.webc")
            sha = digest(package)
            case_slug = slug(label)
            _, identity = link(package, f"wasmopticon--{package_slug(name, package_path)}@0.0.0-s{sha[:8]}.webc")
            external_id = None
            if external := derive_external(package, sha, derived, args.wasmer):
                external_sha = digest(external)
                _, external_id = link(external, f"wasmopticon--{package_slug(name, package_path)}-external@0.0.0-s{external_sha[:8]}.webc")
                index["external"][sha] = external_id
            app_path, app = app_yaml(case_dir, package)
            entity = router(case_slug, identity, app)
            (routers_dir / f"{case_slug}.yaml").write_text(yaml.safe_dump(entity, sort_keys=False))
            index["cases"][label] = {
                "slug": case_slug,
                "package": str(package),
                "package_sha256": sha,
                "package_id": identity,
                "external_package_id": external_id,
                "app_yaml": str(app_path) if app_path else None,
                "app_env": {k: str(v) for k, v in (app.get("env") or {}).items()},
                "app_extra": sorted(set(app) - {"kind", "package", "annotations", "env"}),
                "profile_env": profile_env,
            }
            count += 1
    index_path.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n")
    print(f"staged {count} cases ({len(index['external'])} with an external Edge.js package), {len(staged)} WebC links in {webc_dir}")
    if missing:
        print("missing package.webc (run wasix-suite.py --build): " + ", ".join(missing), file=sys.stderr)
    print("restart the node to load new WebCs: edge/node.sh restart")


def package_slug(name, package_path):
    """One package identity per WebC: the fixture plus its variant, never the profile."""
    variant = package_path.split("/")[1] if package_path.startswith(".suite/") and package_path.count("/") > 2 else None
    return slug(f"{name}-{variant}" if variant else name)


if __name__ == "__main__":
    main()
