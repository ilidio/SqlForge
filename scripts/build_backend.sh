#!/bin/bash

# build_backend.sh
# This script builds the Python backend into a single executable using PyInstaller.

# TARGET_OS can be passed as the first argument (optional)
TARGET_OS=$1

echo "Building backend executable for target: ${TARGET_OS:-host}..."

# Navigate to the SqlForge-Backend directory
pushd SqlForge-Backend > /dev/null

# Call PyInstaller through an interpreter: a moved venv's own scripts and
# activation point at its old path and would silently pick up another Python.
if [ -z "$PYTHON" ]; then
  if [ -x "venv/bin/python" ]; then
    PYTHON=venv/bin/python
  elif [ -x ".venv/bin/python" ]; then
    PYTHON=.venv/bin/python
  else
    PYTHON=python
  fi
fi

# Build the executable
# --onefile: Create a single executable file
# --name: The name of the executable
# --distpath: The directory to place the final executable in
# --workpath: The directory for temporary build files
# --clean: Clean PyInstaller cache and remove temporary files before building
# --noconsole: Prevents the console window from appearing on Windows
"$PYTHON" -m PyInstaller main.py \
    --name sqlforge-backend \
    --onefile \
    --distpath ../SqlForge/resources/bin \
    --workpath build \
    --clean \
    --noconsole \
    --collect-all pymssql \
    --collect-all pymysql \
    --collect-all oracledb \
    --collect-all cryptography \
    --collect-all duckdb

BUILD_EXIT_CODE=$?

# If we are cross-compiling or building for Windows from macOS,
# rename the output to .exe so the installer can find it.
# Note: This file won't RUN on Windows if built on macOS, but it will be "found" by the installer.
if [ "$TARGET_OS" == "win" ]; then
  if [ -f "../SqlForge/resources/bin/sqlforge-backend" ]; then
    echo "Renaming backend to sqlforge-backend.exe for Windows installer..."
    mv "../SqlForge/resources/bin/sqlforge-backend" "../SqlForge/resources/bin/sqlforge-backend.exe"
  fi
fi

# --noconsole on macOS also emits an .app bundle that would be packaged twice
rm -rf ../SqlForge/resources/bin/sqlforge-backend.app

popd > /dev/null

if [ $BUILD_EXIT_CODE -ne 0 ]; then
  echo "PyInstaller build failed with exit code $BUILD_EXIT_CODE."
  exit $BUILD_EXIT_CODE
fi

echo "Backend executable successfully built."
