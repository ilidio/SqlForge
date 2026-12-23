#!/bin/bash
cd "$(dirname "$0")/SqlForge-Backend" || exit 1
# `python -m` keeps working when the venv folder has been moved, unlike the
# venv's own scripts, which hardcode their original path.
# PYTHONPATH=. makes local modules like 'models' and 'database' importable.
PYTHONPATH=. exec venv/bin/python -m uvicorn main:app --reload --port 8000
