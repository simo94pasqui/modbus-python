#!/bin/bash

set -e

echo "Installazione dipendenze di sistema..."
sudo apt update
sudo apt install -y socat

echo "Versione Python:"
python3 --version

PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')

echo "Python rilevato: $PYTHON_VERSION"

if ! python3 -c 'import sys; exit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "ERRORE: questo progetto richiede Python 3.10 o superiore."
    exit 1
fi

echo "Creazione ambiente virtuale..."
python3 -m venv modbus-venv

echo "Installazione pacchetti Python..."
modbus-venv/bin/python -m pip install --upgrade pip
modbus-venv/bin/python -m pip install -r requirements.txt

echo ""
echo "======================================"
echo " Ambiente configurato correttamente!"
echo "======================================"
echo ""
echo "Per attivarlo:"
echo "source modbus-venv/bin/activate"