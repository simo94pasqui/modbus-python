#!/bin/bash

# Compila il programma
source modbus-venv/bin/activate
python3 -m PyInstaller --onefile --hidden-import=pymodbus modbus-http.py
deactivate

# Copia il binario nella cartella di sistema
sudo cp dist/modbus-http /usr/local/bin
sudo chmod +x /usr/local/bin/modbus-http

# Copia la configurazione nella cartella di sistema
sudo mkdir -p /etc/modbus-http
sudo cp config/config.yaml /etc/modbus-http/config.yaml

# Crea il file di unità systemd
sudo tee /etc/systemd/system/modbus-http.service > /dev/null <<EOF
[Unit]
Description=Modbus HTTP Service
Requires=network.target
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/modbus-http -c /etc/modbus-http/config.yaml
User=root
Group=root
Restart=on-failure
RestartSec=1
StandardOutput=journal
StandardError=journal
SyslogIdentifier=modbus-http

[Install]
WantedBy=multi-user.target
EOF

# Ricarica systemd e abilita il servizio
sudo systemctl daemon-reload
sudo systemctl enable modbus-http.service
sudo systemctl start modbus-http.service

echo "Installazione modbus-http completata!"