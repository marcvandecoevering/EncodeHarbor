#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import time
from pathlib import Path

SCANNER = "aquasec/trivy:0.76.1@sha256:790fd66d1697395d8693d1acaa1ea702406a20f109b6fc7bac8db623eca6c06c"

def registry_read(args):
    for attempt in range(3):
        try:
            subprocess.run(args, check=True, timeout=300)
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))

def scan(reference, local=False):
    directory = Path(os.environ["RUNNER_TEMP"]) / "weekly-scan"
    directory.mkdir(exist_ok=True)
    args = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "-v", f"{directory}:/reports", SCANNER, "image", "--cache-dir", "/reports/cache",
            "--scanners", "vuln", "--list-all-pkgs", "--format", "json", "--output", "/reports/scan.json"]
    if local:
        subprocess.run(["docker", "save", "-o", str(directory / "candidate.tar"), reference], check=True)
        args.extend(["--input", "/reports/candidate.tar"])
    else:
        args.extend(["--image-src", "remote", "--platform", "linux/amd64", reference])
    registry_read(args)
    report = json.loads((directory / "scan.json").read_text())
    if report.get("SchemaVersion") != 2 or not any(r.get("Class") == "os-pkgs" and r.get("Packages") for r in report["Results"]):
        raise RuntimeError("Incomplete vulnerability scan")
    return {(r["Type"], v["PkgName"], v["VulnerabilityID"]): bool(v.get("FixedVersion"))
            for r in report["Results"] for v in r.get("Vulnerabilities", [])}

image = "ghcr.io/" + os.environ["GITHUB_REPOSITORY"].lower() + ":latest"
if sys.argv[1] == "plan":
    registry_read(["docker", "pull", "--platform", "linux/amd64", image])
    ref = subprocess.check_output(["docker", "inspect", "--format", "{{index .RepoDigests 0}}", image], text=True).strip()
    needed = any(scan(ref).values())
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("needed=" + str(needed).lower(), file=output)
        print("baseline=" + ref, file=output)
    print("Fix available; build required." if needed else "No fixable findings; skipping build.")
elif sys.argv[1] == "prepare-python":
    import re
    findings = scan(os.environ["BASELINE"])
    affected = {pkg.lower() for (kind, pkg, _), fixed in findings.items() if kind == "python-pkg" and fixed}
    requirements = Path("requirements.txt")
    lines = []
    for line in requirements.read_text().splitlines():
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==(\d+)\.(\d+)\.(\d+)", line)
        if match and match[1].lower() in affected:
            line = f"{match[1]}>={match[2]}.{match[3]}.{match[4]},<{int(match[2]) + 1}"
        lines.append(line)
    requirements.write_text("\n".join(lines) + "\n")
else:
    before = scan(os.environ["BASELINE"])
    after = scan(sys.argv[2], local=True)
    targets = {key for key, fixed in before.items() if fixed}
    print('Remaining targets:', sorted(targets.intersection(after)), flush=True)
    print('New findings:', sorted(after.keys() - before.keys()), flush=True)
    if not targets or targets.intersection(after) or after.keys() - before.keys():
        raise RuntimeError("Candidate must resolve targeted findings without introducing new findings")
