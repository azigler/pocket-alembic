#!/usr/bin/env bash
# Install scripts/secret-scan.sh as this clone's pre-push hook.
# Run once in every clone (your laptop and the Sprite).
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
hook="$root/.git/hooks/pre-push"
cat > "$hook" <<'EOF'
#!/usr/bin/env bash
# pre-push: refuse the push unless the secret scan is clean.
exec "$(git rev-parse --show-toplevel)/scripts/secret-scan.sh"
EOF
chmod +x "$hook"
echo "installed: .git/hooks/pre-push -> scripts/secret-scan.sh"
