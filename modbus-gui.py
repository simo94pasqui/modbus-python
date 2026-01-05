import os
import sys
import yaml
import threading
import argparse
from PyQt5.QtWidgets import QApplication, QWidget, QVBoxLayout, QPushButton, QLabel, QGridLayout, QCheckBox, QMessageBox
from PyQt5.QtCore import Qt, QTimer
from pyqt_switch import PyQtSwitch
from pymodbus.client import ModbusTcpClient, ModbusSerialClient

# Funzione per leggere il file di configurazione YAML
def load_config(file_path):
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File di configurazione '{file_path}' non trovato.")

    with open(file_path, 'r') as f:
        return yaml.safe_load(f)

# Funzione per configurare il client Modbus in base al tipo (TCP o RTU)
def configure_modbus_client(config):
    modbus_type = config['modbus'][0]['type']
    if modbus_type == 'tcp':
        client = ModbusTcpClient(config['modbus'][0]['host'], port=config['modbus'][0]['port'])
    elif modbus_type == 'rtu':
        client = ModbusSerialClient(method='rtu', port=config['modbus'][0]['host'], baudrate=9600)
    else:
        raise ValueError("Tipo di Modbus non supportato. Usa 'tcp' o 'rtu'.")
    
    return client

# Funzione per leggere i registri Modbus
def read_register(client, address, count=1):
    try:
        response = client.read_holding_registers(address, count=count)
        if response.isError():
            return None
        return response.registers
    except pymodbus.exceptions.ConnectionException as e:
        raise ConnectionError(f"Errore di connessione durante la lettura: {e}")
    except Exception as e:
        raise RuntimeError(f"Errore durante la lettura: {e}")

# Funzione per scrivere su un registro Modbus
def write_register(client, address, value):
    try:
        response = client.write_register(address, value)
        return not response.isError()
    except pymodbus.exceptions.ConnectionException as e:
        raise ConnectionError(f"Errore di connessione durante la scrittura: {e}")
    except Exception as e:
        raise RuntimeError(f"Errore durante la scrittura: {e}")

# Classe per la GUI con PyQt5
class ModbusGUI(QWidget):
    def __init__(self, config):
        super().__init__()
        self.config = config
        self.client = None
        self.is_connected = False
        self.sensors_timers = {}
        self.initUI()

    def initUI(self):
        self.setWindowTitle('Modbus Client')
        layout = QVBoxLayout()

        self.registers = {}
        self.checkboxes = {}
        self.switches = {}

        # Sezione di connessione
        self.status_label = QLabel("Stato: Disconnesso")
        layout.addWidget(self.status_label)

        self.connect_button = QPushButton("Connetti")
        self.connect_button.clicked.connect(self.toggle_connection)
        layout.addWidget(self.connect_button)

        # Crea un layout a griglia per i registri
        grid_layout = QGridLayout()
        layout.addLayout(grid_layout)

        # Aggiungi margini e spaziatura
        grid_layout.setHorizontalSpacing(10)
        grid_layout.setVerticalSpacing(10)
        grid_layout.setContentsMargins(10, 10, 10, 10)

        # Accedi al primo dispositivo nella lista 'modbus'
        modbus_device = self.config['modbus'][0]

        max_per_row = 3 # Limite per 3 elementi per riga
        read_row = 0  # Riga per i registri di lettura

        # Aggiungi i registri di lettura (read)
        for i, reg in enumerate(modbus_device.get('sensors', [])):
            label = QLabel(reg['name'])
            grid_layout.addWidget(label, read_row, i % max_per_row * 3)

            self.registers[reg['name']] = QLabel("NaN")  # Impostiamo inizialmente NaN
            self.registers[reg['name']].setMinimumWidth(120)  # Imposta larghezza minima
            grid_layout.addWidget(self.registers[reg['name']], read_row, (i % max_per_row * 3) + 1)

            # Gestisce il cambio di riga
            if (i + 1) % max_per_row == 0:
                read_row += 1

            # Gestisci timer per ciascun sensore
            scan_interval = reg.get('scan_interval', 5)  # Default a 5 secondi se non definito
            self.setup_sensor_timer(reg, scan_interval)

        write_row = read_row + 1 # Riga per i registri di scrittura

        # Aggiungi i registri di scrittura (write)
        for i, reg in enumerate(modbus_device.get('lights', []) + modbus_device.get('switches', []) + modbus_device.get('fans', [])):
            label = QLabel(reg['name'])
            grid_layout.addWidget(label, write_row, i % max_per_row * 3)

            # Se 'command_on' e 'command_off' sono uguali crea button
            if reg['command_on'] == reg['command_off']:
                btn = QPushButton(f"Avvia")
                btn.setObjectName(reg['name'])
                btn.clicked.connect(lambda _, name=reg['name'], cmd_on=reg['command_on']: self.__clicked(name, cmd_on, btn))
                btn.setEnabled(False)
                grid_layout.addWidget(btn, write_row, (i % max_per_row * 3) + 1)
            else:
                switch = PyQtSwitch()
                switch.setObjectName(reg['name'])
                switch.toggled.connect(lambda state, name=reg['name'], cmd_on=reg['command_on'], cmd_off=reg['command_off']: self.__toggled(state, name, cmd_on, cmd_off))
                switch.setAnimation(True)
                switch.setEnabled(False)
                self.switches[reg['name']] = False
                grid_layout.addWidget(switch, write_row, (i % max_per_row * 3) + 1)
                checkbox = QCheckBox()
                checkbox.setObjectName(reg['name'])
                checkbox.setChecked(False)  # Default: non selezionato
                checkbox.setEnabled(False)
                self.checkboxes[reg['name']] = checkbox
                grid_layout.addWidget(checkbox, write_row, (i % max_per_row * 3) + 2)


            # Gestisce il cambio di riga
            if (i + 1) % max_per_row == 0:
                write_row += 1

        # Aggiungi il pulsante "Invia comandi"
        self.send_button = QPushButton("Invia comandi selezionati")
        self.send_button.clicked.connect(self.send_commands)
        self.send_button.setEnabled(False)
        layout.addWidget(self.send_button)

        self.setLayout(layout)

    def toggle_connection(self):
        """Connetti o disconnetti a seconda dello stato corrente"""
        if self.is_connected:
            self.disconnect_modbus()
        else:
            self.connect_modbus()

    def connect_modbus(self):
        """Connette al client Modbus in un thread separato"""
        self.status_label.setText("Stato: Tentando di connettersi...")
        self.connect_button.setEnabled(False)

        # Esegui la connessione in un thread separato
        thread = threading.Thread(target=self._attempt_connection)
        thread.start()

    def disconnect_modbus(self):
        """Disconnetti dal client Modbus"""
        if self.client:
            self.client.close()
            self.is_connected = False
            self.status_label.setText("Stato: Disconnesso")
            self.connect_button.setText("Connetti")
            self.enable_objects(False)
        self.connect_button.setEnabled(True)

    def _attempt_connection(self):
        try:
            self.client = configure_modbus_client(self.config)
            if self.client.connect():
                self.is_connected = True
                self.status_label.setText("Stato: Connesso")
                self.connect_button.setText("Disconnetti")
                self.enable_objects(True)  # Abilita i pulsanti
            else:
                self.is_connected = False
                self.status_label.setText("Stato: Connessione fallita")
                self.connect_button.setText("Connetti")
                self.enable_objects(False)  # Disabilita i pulsanti
        except pymodbus.exceptions.ConnectionException as e:
            self.is_connected = False
            self.status_label.setText(f"Errore di connessione: {e}")
            self.connect_button.setText("Connetti")
            self.enable_objects(False)  # Disabilita i pulsanti
        except Exception as e:
            self.is_connected = False
            self.status_label.setText(f"Errore: {e}")
            self.connect_button.setText("Connetti")
            self.enable_objects(False)  # Disabilita i pulsanti

        # Abilita il pulsante per riprovare
        self.connect_button.setEnabled(True)

    def enable_objects(self, enable):
        """Abilita o disabilita write device"""
        for i, reg in enumerate(self.config['modbus'][0].get('lights', []) + self.config['modbus'][0].get('switches', []) + self.config['modbus'][0].get('fans', [])):
            btn = self.findChild(QPushButton, reg['name'])
            if btn:
                btn.setEnabled(enable)

            checkbox = self.findChild(QCheckBox, reg['name'])
            if checkbox:
                checkbox.setEnabled(enable)

            switch = self.findChild(PyQtSwitch, reg['name'])
            if switch:
                switch.setEnabled(enable)

            self.send_button.setEnabled(enable)

    def setup_sensor_timer(self, sensor, scan_interval):
        """Crea un timer per ogni sensore e imposta l'intervallo di lettura"""
        sensor_name = sensor['name']
        timer = QTimer(self)
        timer.timeout.connect(lambda: self.update_sensor_reading(sensor))
        timer.start(scan_interval * 1000)  # Intervallo in millisecondi
        self.sensors_timers[sensor_name] = timer  # Memorizza il timer per questo sensore

    def update_sensor_reading(self, sensor):
        """Legge il valore del sensore e aggiorna la GUI"""
        if not self.is_connected:
            return

        modbus_device = self.config['modbus'][0]
        address = sensor['address']

        try:
            value = read_register(self.client, address)
            if value:
                self.registers[sensor['name']].setText(str(value[0]))
            else:
                self.registers[sensor['name']].setText("NaN")
        except ConnectionError as e:
            self.status_label.setText(f"Errore di connessione durante la lettura del sensore: {e}")
        except Exception as e:
            self.status_label.setText(f"Errore: {e}")
    
    def __toggled(self, state, name, cmd_on, cmd_off):
        if not self.is_connected:
            self.status_label.setText("Stato: Disconnesso")
            return

        modbus_device = self.config['modbus'][0]
        reg = next(r for r in modbus_device.get('lights', []) + modbus_device.get('switches', []) + modbus_device.get('fans', []) if r['name'] == name)
        address = reg['address']

        try:
            if not state:
                value = int(cmd_on)
                self.switches[name] = True
            else:
                value = int(cmd_off)
                self.switches[name] = False

            #print(f"Commutando stato: {name}, valore scritto: {value}")
            if write_register(self.client, address, value):
                self.status_label.setText(f"Dispositivo {name} {'acceso' if not state else 'spento'} con successo")
            else:
                self.status_label.setText(f"Errore durante l'accensione/spegnimento del dispositivo {name}")
        except ConnectionError as e:
            self.status_label.setText(f"Errore di connessione durante la scrittura: {e}")
        except Exception as e:
            self.status_label.setText(f"Errore: {e}")

    def __clicked(self, name, cmd_on, button):
        if not self.is_connected:
            self.status_label.setText("Stato: Disconnesso")
            return
        
        modbus_device = self.config['modbus'][0]
        reg = next(r for r in modbus_device.get('lights', []) + modbus_device.get('fans', []) + modbus_device.get('switches', []) if r['name'] == name)
        address = reg['address']

        try:
            #print(f"Commutando stato: {name}, valore scritto: {value}")
            if write_register(self.client, address, int(cmd_on)):
                self.status_label.setText(f"Dispositivo {name} avviato con successo")
            else:
                self.status_label.setText(f"Errore durante l'avvio del dispositivo {name}")
        except ConnectionError as e:
            self.status_label.setText(f"Errore di connessione durante l'avvio: {e}")
        except Exception as e:
            self.status_label.setText(f"Errore: {e}")

    def send_commands(self):
        """Invia comandi di accensione o spegnimento in base alle checkbox selezionate"""
        for name, checkbox in self.checkboxes.items():
            if checkbox.isChecked():
                # Trova il dispositivo corrispondente
                modbus_device = self.config['modbus'][0]
                reg = next(r for r in modbus_device.get('lights', []) + modbus_device.get('fans', []) + modbus_device.get('switches', []) if r['name'] == name)
                address = reg['address']
                cmd_on = reg['command_on']
                cmd_off = reg['command_off']
                
                # Invia il comando appropriato
                try:
                    value = int(cmd_on) if self.switches[name] else int(cmd_off)
                    if write_register(self.client, address, value):
                        self.status_label.setText(f"Comando per {name} inviato con successo")
                    else:
                        self.status_label.setText(f"Errore durante l'invio del comando per {name}")
                except ConnectionError as e:
                    self.status_label.setText(f"Errore di connessione durante l'invio del comando: {e}")
                except Exception as e:
                    self.status_label.setText(f"Errore: {e}")

    # Funzione per disconnettere in caso di chiusura dell'applicazione
    def closeEvent(self, event):
        if self.is_connected:
            self.disconnect_modbus()
        event.accept()

# Funzione per gestire gli argomenti da riga di comando
def parse_arguments():
    parser = argparse.ArgumentParser(description='Avvio del client Modbus con configurazione YAML.')
    parser.add_argument(
        '-c', '--config', metavar='config_file', default='config/config.yaml', 
        help='File di configurazione (default: config.yaml)'
    )
    return parser.parse_args()

if __name__ == '__main__':
    # Parso gli argomenti da riga di comando
    args = parse_arguments()
    
    # Verifica e carica il file di configurazione
    try:
        config = load_config(args.config)
    except FileNotFoundError as e:
        # Crea la finestra dell'applicazione per mostrare l'errore
        app = QApplication(sys.argv)
        msg = QMessageBox()
        msg.setIcon(QMessageBox.Critical)
        msg.setWindowTitle("Errore di configurazione")
        msg.setText(str(e))
        msg.exec_()
        sys.exit(1)

    # Crea l'applicazione Qt
    app = QApplication(sys.argv)
    gui = ModbusGUI(config)
    gui.show()
    sys.exit(app.exec_())
