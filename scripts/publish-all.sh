#!/bin/bash
set -e
cd "$(dirname "$0")/.."

echo "Building frontend..."
(cd SqlForge && npm run build)

echo "Publishing complete. Frontend build is in SqlForge/dist."
