"""Diagnose why the Scopus/Elsevier API key is rejected, without ever printing
the full key. Loads the key exactly the way app.py does (file first, env var
fallback), reports on its shape, then fires the four test requests requested
in the bug report (A-D) and prints a summary table.

Usage:
    python scripts/dev/diagnose_scopus_key.py
"""
import os
import re
import sys
import json
import subprocess
import unicodedata

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCOPUS_API_KEY_FILE = os.path.join(ROOT, "data", "scopus_api_key.txt")
SCOPUS_API_URL = "https://api.elsevier.com/content/search/scopus"
HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def mask(key):
    if not key:
        return "(empty)"
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}...{key[-4:]}"


def _load_api_key_current(file_path, env_var):
    """Mirrors app.py's CURRENT (unpatched) _load_api_key for comparison."""
    if os.path.exists(file_path):
        with open(file_path, "r") as f:
            key = f.read().strip()
            if key:
                return key, "file (unpatched loader)"
    return os.environ.get(env_var, ""), "env var (unpatched loader)" if os.environ.get(env_var) else "none"


def clean_api_key(key):
    key = (key or "").strip()
    if len(key) >= 2 and key[0] in ("'", '"') and key[-1] == key[0]:
        key = key[1:-1].strip()
    return key


def load_api_key_patched(file_path, env_var):
    """Mirrors the PATCHED app.py _load_api_key (BOM/quote/whitespace safe)."""
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8-sig") as f:
            key = clean_api_key(f.read())
            if key:
                return key, "file"
    env_val = clean_api_key(os.environ.get(env_var, ""))
    return env_val, ("env var" if env_val else "none (key not configured anywhere)")


def analyze(raw_key):
    issues = []
    if raw_key != raw_key.strip():
        issues.append("leading/trailing whitespace")
    if "\n" in raw_key or "\r" in raw_key:
        issues.append("embedded newline (\\n/\\r)")
    if "\t" in raw_key:
        issues.append("embedded tab")
    if "'" in raw_key or '"' in raw_key:
        issues.append("quote character present")
    if "\ufeff" in raw_key:
        issues.append("BOM (\\ufeff) present")
    non_ascii = [c for c in raw_key if ord(c) > 127]
    if non_ascii:
        issues.append(f"non-ASCII chars present ({[hex(ord(c)) for c in non_ascii]})")
    stripped = raw_key.strip().strip("\ufeff").strip("'\"")
    if not HEX32_RE.match(stripped):
        issues.append(f"not 32 hex chars after cleanup (len={len(stripped)})")
    return issues


def main():
    print("=" * 70)
    print("STEP 1+2: Locate key source and inspect raw contents")
    print("=" * 70)

    env_var_name = "SCOPUS_API_KEY"
    env_raw = os.environ.get(env_var_name, "")
    file_exists = os.path.exists(SCOPUS_API_KEY_FILE)
    file_raw = ""
    if file_exists:
        with open(SCOPUS_API_KEY_FILE, "rb") as f:
            file_bytes = f.read()
        file_raw = file_bytes.decode("utf-8", errors="replace")
        print(f"File:        {SCOPUS_API_KEY_FILE}")
        print(f"  exists:    True, size={len(file_bytes)} bytes")
        print(f"  has BOM:   {file_bytes.startswith(b'\\xef\\xbb\\xbf')}")
    else:
        print(f"File:        {SCOPUS_API_KEY_FILE} (does not exist)")
    print(f"Env var:     {env_var_name} set = {bool(env_raw)}")

    unpatched_key, unpatched_source = _load_api_key_current(SCOPUS_API_KEY_FILE, env_var_name)
    patched_key, patched_source = load_api_key_patched(SCOPUS_API_KEY_FILE, env_var_name)

    print()
    print(f"Winning source (app.get_scopus_api_key() order: file > env var): {patched_source}")
    raw_winner = file_raw if (file_exists and file_raw.strip()) else env_raw

    print()
    print("Raw winning value diagnostics (masked):")
    print(f"  masked key:       {mask(raw_winner)}")
    print(f"  len(raw):         {len(raw_winner)}")
    issues = analyze(raw_winner)
    if issues:
        print(f"  issues found:     {issues}")
    else:
        print("  issues found:     none")

    print()
    print(f"Key after app's CURRENT loader:  masked={mask(unpatched_key)} len={len(unpatched_key)} hex_ok={bool(HEX32_RE.match(unpatched_key))}")
    print(f"Key after PATCHED loader:        masked={mask(patched_key)} len={len(patched_key)} hex_ok={bool(HEX32_RE.match(patched_key))}")

    key = patched_key
    if not key:
        print("\nNo key available from file or env var — aborting HTTP tests.")
        sys.exit(1)

    print()
    print("=" * 70)
    print("STEP 3: Outgoing request shape + proxy check")
    print("=" * 70)
    headers_preview = {"Accept": "application/json", "X-ELS-APIKey": mask(key)}
    print(f"URL:     {SCOPUS_API_URL}")
    print(f"Method:  GET")
    print(f"Headers: {headers_preview}")
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy"):
        val = os.environ.get(var)
        print(f"  {var}: {'SET -> ' + val if val else 'not set'}")
    print(f"  requests trust_env (reads proxy env vars automatically): {requests.Session().trust_env}")

    print()
    print("=" * 70)
    print("STEP 4: Running tests A-D")
    print("=" * 70)

    results = []

    # --- Test A: header auth, BASIC view ---
    try:
        r = requests.get(
            SCOPUS_API_URL,
            params={"query": "TITLE-ABS-KEY(test)", "count": 1, "view": "BASIC"},
            headers={"Accept": "application/json", "X-ELS-APIKey": key},
            timeout=20,
        )
        results.append(("A: header+BASIC", r.status_code, r.headers.get("x-els-status", ""), r.headers.get("x-els-reqid", "")))
    except requests.RequestException as e:
        results.append(("A: header+BASIC", f"EXC: {e}", "", ""))

    # --- Test B: query-param auth, BASIC view ---
    try:
        r = requests.get(
            SCOPUS_API_URL,
            params={"query": "TITLE-ABS-KEY(test)", "count": 1, "view": "BASIC", "apiKey": key},
            headers={"Accept": "application/json"},
            timeout=20,
        )
        results.append(("B: query-param+BASIC", r.status_code, r.headers.get("x-els-status", ""), r.headers.get("x-els-reqid", "")))
    except requests.RequestException as e:
        results.append(("B: query-param+BASIC", f"EXC: {e}", "", ""))

    # --- Test C: header auth, STANDARD view (original failing request) ---
    try:
        r = requests.get(
            SCOPUS_API_URL,
            params={"query": 'TITLE-ABS-KEY("machine learning")', "count": 1, "sort": "-coverDate", "view": "STANDARD"},
            headers={"Accept": "application/json", "X-ELS-APIKey": key},
            timeout=20,
        )
        results.append(("C: header+STANDARD", r.status_code, r.headers.get("x-els-status", ""), r.headers.get("x-els-reqid", "")))
    except requests.RequestException as e:
        results.append(("C: header+STANDARD", f"EXC: {e}", "", ""))

    # --- Test D: same test as A, via plain curl, outside app code ---
    # Key is passed through a curl config file (not argv/env) so it never
    # appears in `ps` output or shell history.
    config_path = os.path.join(ROOT, f".curl_cfg_tmp_{os.getpid()}")
    try:
        with open(config_path, "w") as f:
            f.write(f'header = "Accept: application/json"\n')
            f.write(f'header = "X-ELS-APIKey: {key}"\n')
            f.write('silent\n')
            f.write('show-error\n')
            f.write('write-out = "\\nHTTP_STATUS:%{http_code}\\n"\n')
            f.write(f'url = "{SCOPUS_API_URL}?query=TITLE-ABS-KEY(test)&count=1&view=BASIC"\n')
        os.chmod(config_path, 0o600)
        proc = subprocess.run(
            ["curl", "-K", config_path, "-D", "-"],
            capture_output=True, text=True, timeout=20,
        )
        out = proc.stdout
        status_match = re.search(r"HTTP_STATUS:(\d+)", out)
        els_status_match = re.search(r"(?i)^x-els-status:\s*(.+)$", out, re.MULTILINE)
        els_reqid_match = re.search(r"(?i)^x-els-reqid:\s*(.+)$", out, re.MULTILINE)
        results.append((
            "D: curl (same as A)",
            status_match.group(1) if status_match else "?",
            els_status_match.group(1).strip() if els_status_match else "",
            els_reqid_match.group(1).strip() if els_reqid_match else "",
        ))
    except Exception as e:
        results.append(("D: curl (same as A)", f"EXC: {e}", "", ""))
    finally:
        if os.path.exists(config_path):
            os.remove(config_path)

    print()
    print("=" * 70)
    print("SUMMARY (safe to paste into an email to Elsevier support)")
    print("=" * 70)
    print(f"{'Test':<22} {'HTTP Status':<12} {'x-els-status':<35} {'x-els-reqid'}")
    for name, status, els_status, reqid in results:
        print(f"{name:<22} {str(status):<12} {els_status:<35} {reqid}")

    print()
    print("=" * 70)
    print("STEP 5: Interpretation")
    print("=" * 70)
    a_status = results[0][1]
    b_status = results[1][1]
    c_status = results[2][1]
    d_status = results[3][1]
    if a_status != 200 and d_status == 200:
        print("A fails but D (curl) works -> bug in how the app loads/sends the key.")
    elif b_status == 200 and a_status != 200:
        print("B works but A fails -> header is being stripped (proxy/library) between app and Elsevier.")
    elif all(s != 200 for s in (a_status, b_status, c_status, d_status)):
        print("All tests fail -> the key itself is rejected by Elsevier (needs Elsevier to check/regenerate).")
    elif a_status == 200 and b_status == 200 and c_status != 200:
        print("BASIC works but STANDARD fails -> likely institutional IP/entitlement issue, not the key itself.")
    else:
        print("Mixed results — see table above for per-test status/x-els-status.")


if __name__ == "__main__":
    main()
