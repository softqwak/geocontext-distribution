#!/usr/bin/env sh
# Установка и запуск локального узла и агента на Linux/macOS: ./start.sh
set -eu
cd "$(dirname "$0")"
PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  PYTHON=python
fi
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Не найден Python 3.11+. Установите python3 и повторите запуск." >&2
  exit 1
fi
if [ -f .local/state.json ]; then
  "$PYTHON" scripts/node.py start
else
  "$PYTHON" scripts/node.py install --auto
fi
"$PYTHON" scripts/node.py trust
echo
echo "Готово. Локальный Геоконтекст: https://geo-alpha.localhost:9443"
if command -v xdg-open >/dev/null 2>&1; then
  xdg-open https://geo-alpha.localhost:9443 >/dev/null 2>&1 || true
elif command -v open >/dev/null 2>&1; then
  open https://geo-alpha.localhost:9443 >/dev/null 2>&1 || true
fi
