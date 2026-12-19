#!/usr/bin/env bash
# NEXUS Agent Runtime installer for Linux and macOS.
#
# Creates a virtual environment, installs NEXUS into it, and prints the next
# step. It does not touch the system Python, does not need root, and works with
# no network access as long as python3 (3.10+) is already present.

set -u

PREFIX="${NEXUS_PREFIX:-$HOME/.local/share/nexus-agent-runtime}"
PYTHON="${PYTHON:-python3}"

say() { printf '%s\n' "$*"; }
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }

command -v "$PYTHON" >/dev/null 2>&1 || fail "python3 was not found on PATH"

"$PYTHON" - <<'EOF' || fail "Python 3.10 or newer is required"
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
EOF

say "Installing NEXUS Agent Runtime into $PREFIX"

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$PREFIX" || fail "cannot create $PREFIX"

if [ ! -d "$PREFIX/venv" ]; then
    say "Creating a virtual environment..."
    "$PYTHON" -m venv "$PREFIX/venv" || fail "could not create a virtual environment"
fi

VENV_PY="$PREFIX/venv/bin/python"

install_with_pip() {
    "$VENV_PY" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
    # A wheel shipped in the release needs no build backend and no network,
    # and installs a copy of the code: the unpacked folder can be deleted
    # afterwards. Try it before the source tree, whose build can fail offline.
    local wheel
    for wheel in "$SRC_DIR"/dist/*.whl; do
        [ -f "$wheel" ] || continue
        if "$VENV_PY" -m pip install --quiet --no-deps --no-index \
                --no-build-isolation "$wheel" >/dev/null 2>&1; then
            return 0
        fi
    done
    # --no-build-isolation keeps this working with no network, as long as the
    # venv already has a build backend.
    "$VENV_PY" -m pip install --quiet --no-build-isolation "$SRC_DIR" >/dev/null 2>&1
}

install_from_source() {
    # Fallback for a machine with no network and a venv without setuptools
    # (Python 3.12 no longer ships it). A .pth file puts the source tree on the
    # interpreter's path, which is all the package needs: it is pure Python with
    # no dependencies.
    local site
    site="$("$VENV_PY" -c 'import site; print(site.getsitepackages()[0])')" || return 1
    printf '%s\n' "$SRC_DIR" > "$site/nexus-agent-runtime.pth" || return 1
    cat > "$PREFIX/venv/bin/nexus" <<EOF || return 1
#!$VENV_PY
import sys
from nexus.__main__ import main
sys.exit(main())
EOF
    chmod +x "$PREFIX/venv/bin/nexus" || return 1
    cat > "$PREFIX/venv/bin/nexus-verify-offline" <<EOF || return 1
#!$VENV_PY
import sys
from nexus.packaging.verify_offline import main
sys.exit(main())
EOF
    chmod +x "$PREFIX/venv/bin/nexus-verify-offline" || return 1
    cat > "$PREFIX/venv/bin/nexus-eval-agent" <<EOF || return 1
#!$VENV_PY
import sys
from nexus.evaluation.layers import main
sys.exit(main())
EOF
    chmod +x "$PREFIX/venv/bin/nexus-eval-agent" || return 1
}

say "Installing the package..."
if install_with_pip; then
    say "  installed with pip"
else
    say "  pip could not build the package offline; linking the source tree"
    install_from_source || fail "installation failed"
    say "  linked from $SRC_DIR"
fi

"$VENV_PY" -c 'import nexus; print("  verified: NEXUS", nexus.__version__)' \
    || fail "the installed package could not be imported"

BIN_DIR="${NEXUS_BIN_DIR:-$HOME/.local/bin}"
mkdir -p "$BIN_DIR"
for tool in nexus nexus-verify-offline nexus-eval-agent; do
    [ -x "$PREFIX/venv/bin/$tool" ] \
        && ln -sf "$PREFIX/venv/bin/$tool" "$BIN_DIR/$tool" 2>/dev/null
done

# Ask the product where it will actually keep its data: the layout is
# portable (next to the program) with a per-user fallback, so guessing here
# would send the user to the wrong folder.
DATA_DIR="$("$VENV_PY" -c 'from nexus.core.paths import paths; print(paths().base)' 2>/dev/null)"

say ""
say "NEXUS Agent Runtime is installed."
say "  command : $BIN_DIR/nexus"
say "  data    : ${NEXUS_HOME:-${DATA_DIR:-$PREFIX}}"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) say "  note    : add $BIN_DIR to your PATH to run 'nexus' directly" ;;
esac
say ""
say "Next:"
say "  1. install a model engine (Ollama) and start it:  ollama serve"
say "  2. pull a small model:                            ollama pull qwen2.5:0.5b"
say "  3. check everything:                              nexus doctor"
say "  4. run it:                                        nexus"
