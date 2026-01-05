#!/bin/bash
# Compila il programma
source modbus-venv/bin/activate
python3 -m PyInstaller --onefile --hidden-import=pymodbus modbus-server.py
deactivate

# Copia il binario nella cartella di sistema
sudo cp dist/modbus-server /usr/local/bin
sudo chmod +x /usr/local/bin/modbus-server

# Copia configurazione nella cartella di sistema
sudo mkdir /etc/modbus-server
sudo cp config/modbus-server.conf.example /etc/modbus-server/modbus-server.conf

# Crea il file di unità systemd
sudo tee /etc/systemd/system/modbus-server.service > /dev/null <<EOF
[Unit]
Description=Modbus Server Service
Requires=network.target
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/modbus-server
User=root
Group=root
Restart=on-failure
RestartSec=1
StandardOutput=journal
StandardError=journal
SyslogIdentifier=modbus-server

[Install]
WantedBy=multi-user.target
EOF

# Ricarica systemd e abilita il servizio
sudo systemctl daemon-reload
sudo systemctl enable modbus-server.service
sudo systemctl start modbus-server.service

echo "Installazione completata!"
