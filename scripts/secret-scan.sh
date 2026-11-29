#!/usr/bin/env bash
# secret-scan.sh: the pre-push guard for this public repo.
#
# 1. gitleaks scans the whole git history for keys and tokens.
# 2. A grep scans every tracked file for things that must never be public:
#    private home paths, private host and network names, IPv4 addresses,
#    and email addresses (example.* domains are allowed).
#
# The pattern strings are built from pieces, so this file does not match
# itself. Exit 0 = clean. Any other exit = do not push.
#
# Install as a hook:  scripts/install-hooks.sh
# Run by hand:        scripts/secret-scan.sh
set -euo pipefail

root="$(git rev-parse --show-toplevel)"
cd "$root"

fail=0

# --- 1. gitleaks (fail closed when it is missing) -----------------------
if gl="$(command -v gitleaks)"; then
  if ! "$gl" detect --no-banner --redact --source . ; then
    echo "secret-scan: gitleaks found a possible secret (see above)." >&2
    fail=1
  fi
else
  echo "secret-scan: gitleaks is not on PATH. Install it: https://github.com/gitleaks/gitleaks" >&2
  exit 2
fi

# --- 2. forbidden patterns over tracked files ---------------------------
h="home"; u="ubuntu"
patterns=(
  "/${h}/${u}"                       # a private home directory
  "lab""-helium"
  "dem""esne"
  "harn""essd"
  "sene""schal"
  "zig""-computer"
  "\\.""agents/"
  "\\.""local/"
  "\\.""secrets"
  "ts""\\.net"
  "tail""[0-9a-f]{6}"
  "\\bpi""co\\b"
  "\\bme""tis\\b"
  "\\baa""if\\b"
)
ipv4='\b([0-9]{1,3}\.){3}[0-9]{1,3}\b'
email='[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'

mapfile -t files < <(git ls-files)
if [ "${#files[@]}" -gt 0 ]; then
  for p in "${patterns[@]}"; do
    if hits="$(grep -n -I -i -E -- "$p" "${files[@]}")"; then
      echo "secret-scan: forbidden pattern found:" >&2
      echo "$hits" >&2
      fail=1
    fi
  done

  # IPv4: only loopback and the any-address are allowed.
  if hits="$(grep -n -I -o -E -- "$ipv4" "${files[@]}" | grep -v -E ':(127\.0\.0\.1|0\.0\.0\.0)$')"; then
    echo "secret-scan: IPv4 address found (only 127.0.0.1 and 0.0.0.0 are allowed):" >&2
    echo "$hits" >&2
    fail=1
  fi

  # Email: only example.com / example.org / example.net are allowed.
  if hits="$(grep -n -I -o -E -- "$email" "${files[@]}" | grep -v -i -E '@example\.(com|org|net)$')"; then
    echo "secret-scan: email address found (use an example.com placeholder):" >&2
    echo "$hits" >&2
    fail=1
  fi
fi

if [ "$fail" -ne 0 ]; then
  echo "secret-scan: BLOCKED." >&2
  exit 1
fi
echo "secret-scan: clean (${#files[@]} tracked files, full history scanned by gitleaks)."
