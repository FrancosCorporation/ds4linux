#!/bin/sh
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"
PYTHON="${DS4LINUX_PYTHON:-$SCRIPT_DIR/venv/bin/python}"
# The venv can disappear (cleanup, Python upgrade). Without it the system
# python usually lacks evdev/PySide6 and the controller silently stops
# working, so rebuild the venv instead of falling back blindly.
if [ -z "$DS4LINUX_PYTHON" ] && ! "$PYTHON" -c "import evdev, PySide6, pyudev" >/dev/null 2>&1; then
    echo "DS4Linux: venv ausente ou incompleto; recriando em $SCRIPT_DIR/venv" >&2
    python3 -m venv "$SCRIPT_DIR/venv" && "$SCRIPT_DIR/venv/bin/pip" install -q -r "$SCRIPT_DIR/requirements.txt" >&2
fi
if [ ! -x "$PYTHON" ]; then
    PYTHON=python3
fi
exec "$PYTHON" -m src.main "$@"
