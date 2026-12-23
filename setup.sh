#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "Setting up backend..."
python3 -m venv SqlForge-Backend/venv
SqlForge-Backend/venv/bin/python -m pip install --upgrade pip
SqlForge-Backend/venv/bin/python -m pip install -r SqlForge-Backend/requirements.txt

echo "Setting up frontend..."
(cd SqlForge && npm install)

echo "Setup complete. Run ./run_backend.sh and ./run_frontend.sh, or 'cd SqlForge && npm run electron-dev'."
