#!/usr/bin/env bash
# NEXUS Agent Runtime uninstaller.
#
# What is removed:
#   * the virtual environment under $NEXUS_PREFIX
#   * the `nexus` and `nexus-verify-offline` links in $NEXUS_BIN_DIR
#
# What is kept unless you ask for it:
#   * your tasks, memories and settings (the data directory)
#
# Usage:
#   ./uninstall.sh              remove the program, keep your data
#   ./uninstall.sh --purge      remove the program and the data directory
#   ./uninstall.sh --dry-run    say what would happen, touch nothing

set -u

PREFIX="${NEXUS_PREFIX:-$HOME/.local/share/nexus-agent-runtime}"
BIN_DIR="${NEXUS_BIN_DIR:-$HOME/.local/bin}"
DATA_DIR="${NEXUS_HOME:-$PREFIX}"

PURGE=0
DRY=0
for arg in "$@"; do
    case "$arg" in
        --purge) PURGE=1 ;;
        --dry-run) DRY=1 ;;
        -h|--help) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) printf 'error: unknown option %s\n' "$arg" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
run() {
    if [ "$DRY" -eq 1 ]; then
        say "  would: $*"
    else
        "$@" || return 1
    fi
}

say "NEXUS uninstall"
say "  program : $PREFIX"
say "  links   : $BIN_DIR"

for tool in nexus nexus-verify-offline nexus-eval-agent; do
    if [ -L "$BIN_DIR/$tool" ] || [ -f "$BIN_DIR/$tool" ]; then
        if [ "$DRY" -eq 1 ]; then
            run rm -f "$BIN_DIR/$tool"
        else
            run rm -f "$BIN_DIR/$tool" && say "  removed link  $BIN_DIR/$tool"
        fi
    fi
done

if [ -d "$PREFIX" ]; then
    if [ "$PURGE" -eq 1 ] || [ "$DATA_DIR" != "$PREFIX" ]; then
        if [ "$DRY" -eq 1 ]; then
            run rm -rf "$PREFIX"
        else
            run rm -rf "$PREFIX" && say "  removed       $PREFIX"
        fi
    else
        # The program and the data share one directory: drop the program parts
        # and keep everything a user would miss.
        for part in venv bin lib lib64 pyvenv.cfg; do
            [ -e "$PREFIX/$part" ] && run rm -rf "$PREFIX/$part"
        done
        if [ "$DRY" -eq 1 ]; then
            say "  would remove program files under $PREFIX (data kept)"
        else
            say "  removed program files under $PREFIX (data kept)"
        fi
    fi
else
    say "  nothing to remove at $PREFIX"
fi

if [ "$PURGE" -eq 1 ]; then
    if [ -d "$DATA_DIR" ]; then
        if [ "$DRY" -eq 1 ]; then
            run rm -rf "$DATA_DIR"
        else
            run rm -rf "$DATA_DIR" && say "  removed data  $DATA_DIR"
        fi
    fi
elif [ -d "$DATA_DIR" ]; then
    say ""
    say "Your tasks, memories and settings are still in:"
    say "  $DATA_DIR"
    say "Remove them too with: $0 --purge"
fi

say ""
say "Done."
