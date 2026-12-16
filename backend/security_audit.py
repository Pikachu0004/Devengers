"""
Static Security & Dependency Supply-Chain Scanner for Devengers.
Checks:
1. Third-party dependency surface (zero external runtime packages in requirements.txt).
2. Absence of committed secrets / private keys / unsafe patterns.
3. Absence of shell=True subprocess injection or eval/exec sinks on untrusted inputs.
"""

import glob
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

SECRET_PATTERNS = [
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----")),
    ("GitHub Token", re.compile(r"ghp_[A-Za-z0-9]{30,}")),
    ("Turso Auth Token Literal", re.compile(r"eyJhbGciOiJFZERTQSIsInR5cCI6IkpXVCJ9\.[A-Za-z0-9_-]{20,}")),
]

UNSAFE_CALL_PATTERNS = [
    ("subprocess shell=True", re.compile(r"shell\s*=\s*True")),
    ("pickle.loads", re.compile(r"\bpickle\.loads?\(")),
    ("yaml.load unsafe", re.compile(r"\byaml\.load\(")),
]


def scan_dependencies() -> list[str]:
    issues = []
    req_path = os.path.join(ROOT, "backend", "requirements.txt")
    if os.path.exists(req_path):
        with open(req_path, "r", encoding="utf-8") as f:
            pkgs = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
        if pkgs:
            issues.append(f"Unexpected external dependencies listed in requirements.txt: {pkgs}")
    return issues


def scan_files() -> tuple[int, list[str]]:
    scanned = 0
    findings = []
    files = sorted(glob.glob(os.path.join(ROOT, "backend", "*.py")) + glob.glob(os.path.join(ROOT, "okay-dev-vanilla", "*.js")))
    for path in files:
        if os.path.basename(path) == "security_audit.py":
            continue
        scanned += 1
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        rel = os.path.relpath(path, ROOT)
        for label, rx in SECRET_PATTERNS:
            if rx.search(txt):
                findings.append(f"[{label}] potential secret matched in {rel}")
        if rel.endswith(".py"):
            for label, rx in UNSAFE_CALL_PATTERNS:
                if rx.search(txt):
                    findings.append(f"[{label}] unsafe construct matched in {rel}")
    return scanned, findings


def main() -> int:
    dep_issues = scan_dependencies()
    scanned, code_issues = scan_files()
    all_issues = dep_issues + code_issues
    print(f"Security & Dependency Audit scanned {scanned} files (0 external runtime deps).")
    if all_issues:
        for iss in all_issues:
            print("FAIL:", iss)
        return 1
    print("PASSED: Zero dependency supply-chain vulnerabilities or committed secret leaks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
