"""Maintain only the MSAL lower bound in the two independent sample manifests."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen

from packaging.specifiers import SpecifierSet
from packaging.version import Version


MANIFESTS = tuple(name + "/requirements.txt" for name in (
    "1-Call-MsGraph-WithSecret", "2-Call-MsGraph-WithCertificate"))
FLOOR = re.compile(rb"^msal>=([0-9]+(?:\.[0-9]+){1,2}),<2(?=\r?$)", re.M)
SOURCE = "AzureAD/microsoft-authentication-library-for-python"
PYTHONS = tuple("3." + str(minor) for minor in range(7, 15))


def discover(root):
    found = sorted(p.relative_to(root).as_posix() for p in root.glob("*/requirements.txt"))
    if found != list(MANIFESTS):
        raise ValueError("Unexpected manifest inventory; review scope")
    values = {}
    for path in found:
        body = (root / path).read_bytes()
        lines = re.findall(rb"(?im)^\s*msal\b[^\n]*", body)
        matches = FLOOR.findall(body)
        if len(lines) != 1 or len(matches) != 1:
            raise ValueError("Unsupported MSAL declaration in " + path)
        values[path] = matches[0].decode()
    return values


def decide(current, latest, requires_python, overlaps):
    target = Version(latest)
    if not re.fullmatch(r"1\.\d+\.\d+", latest) or not requires_python:
        raise ValueError("Unreviewed version policy or missing runtime metadata")
    result = {}
    for path, floor in current.items():
        if target < Version(floor):
            raise ValueError("Feed version below manifest floor")
        if target == Version(floor):
            result[path] = "current"
        elif path in overlaps:
            result[path] = "overlap"
        elif not all(v in SpecifierSet(requires_python) for v in PYTHONS):
            raise ValueError("Runtime migration review required: " + requires_python)
        else:
            result[path] = "update"
    return result


def gh(endpoint, pages=False):
    args = ["gh", "api", endpoint]
    if pages:
        args += ["--paginate", "--slurp"]
    return json.loads(subprocess.check_output(args))


def evidence(historical=False):
    with urlopen("https://pypi.org/pypi/msal/json", timeout=30) as response:
        package = json.load(response)
    stable = [Version(v) for v, files in package["releases"].items()
              if not Version(v).is_prerelease and not Version(v).is_devrelease
              and any(not f["yanked"] for f in files)]
    # Fork-only historical feed horizon, never an arbitrary version or URL.
    version = str(max(v for v in stable if not historical or v <= Version("1.29.0")))
    with urlopen("https://pypi.org/pypi/msal/{}/json".format(version), timeout=30) as response:
        release = json.load(response)
    info = release["info"]
    if info["name"].lower() != "msal" or info["version"] != version:
        raise ValueError("PyPI release mismatch")
    tag = version if historical else "v" + version
    upstream = gh("repos/{}/releases/tags/{}".format(SOURCE, tag))
    commit = gh("repos/{}/commits/{}".format(SOURCE, tag))["sha"]
    if (upstream["draft"] or upstream["prerelease"] or upstream["tag_name"] != tag
            or not re.fullmatch("[0-9a-f]{40}", commit)):
        raise ValueError("Unverified stable source release")
    return dict(version=version, python=info["requires_python"], source=commit,
                release=upstream["html_url"], feed="https://pypi.org/project/msal/{}/".format(version))


def plan(repo, base):
    if repo not in ("Azure-Samples/ms-identity-python-daemon", "hossnrabbit/ms-identity-python-daemon"):
        raise ValueError("Repository not allowlisted")
    metadata = gh("repos/" + repo)
    if metadata["fork"] != repo.startswith("hossnrabbit/"):
        raise ValueError("Repository trust boundary mismatch")
    branch = metadata["default_branch"]
    if gh("repos/{}/commits/{}".format(repo, branch))["sha"] != base:
        raise ValueError("Default branch moved; dispatch again")
    overlaps = set()
    for page in gh("repos/{}/pulls?state=open&per_page=100".format(repo), pages=True):
        for pr in page:
            files = [f for batch in gh("repos/{}/pulls/{}/files?per_page=100".format(
                repo, pr["number"]), pages=True) for f in batch]
            if len(files) >= 3000:
                raise ValueError("Incomplete PR file evidence")
            for f in files:
                overlaps.update((f["filename"], f.get("previous_filename")))
    ev = evidence(repo == "hossnrabbit/ms-identity-python-daemon"
                  and os.environ.get("FORK_HISTORICAL") == "enabled")
    print(json.dumps(ev), flush=True)
    current = discover(Path.cwd())
    return dict(base=base, evidence=ev, current=current,
                decisions=decide(current, ev["version"], ev["python"], overlaps))


def implement(root, candidate):
    current = discover(root)
    if current != candidate["current"] or set(candidate["decisions"]) != set(current):
        raise ValueError("Stale or incomplete candidate")
    version = candidate["evidence"]["version"]
    if not re.fullmatch(r"1\.\d+\.\d+", version):
        raise ValueError("Invalid replacement")
    for path, decision in candidate["decisions"].items():
        if decision in ("current", "overlap"):
            continue
        if decision != "update" or Version(version) <= Version(current[path]):
            raise ValueError("Invalid candidate decision")
        file = root / path
        file.write_bytes(FLOOR.sub(("msal>=" + version + ",<2").encode(), file.read_bytes()))


def validate(candidate):
    expected = {p for p, d in candidate["decisions"].items() if d == "update"}
    changed = set(subprocess.check_output(["git", "diff", "--name-only", "HEAD"], text=True).splitlines())
    if changed != expected:
        raise ValueError("Candidate changed paths outside the plan")
    for path in expected:
        before = subprocess.check_output(["git", "show", "HEAD:" + path])
        old = "msal>=" + candidate["current"][path] + ",<2"
        new = "msal>=" + candidate["evidence"]["version"] + ",<2"
        if Path(path).read_bytes() != before.replace(old.encode(), new.encode(), 1):
            raise ValueError("Unexpected manifest diff: " + path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["plan", "candidate", "publish-check"])
    args = parser.parse_args()
    candidate = plan(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"])
    print(json.dumps(candidate, indent=2))
    fingerprint = hashlib.sha256(json.dumps(candidate, sort_keys=True).encode()).hexdigest()
    if args.action != "plan":
        if fingerprint != os.environ["EXPECTED_PLAN"]:
            raise ValueError("Plan, source or open PRs changed")
        implement(Path.cwd(), candidate)
        validate(candidate)
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("fingerprint=" + fingerprint, file=output)
        print("version=" + candidate["evidence"]["version"], file=output)
        print("update=" + str("update" in candidate["decisions"].values()).lower(), file=output)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit("BLOCKED: " + str(error))
