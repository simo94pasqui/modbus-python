#!/usr/bin/env python3

import argparse
import os
import threading
import time
import logging

import yaml
from flask import Flask, jsonify, request, render_template_string

from pymodbus.client import ModbusTcpClient, ModbusSerialClient

# ============================================================
# Configuration
# ============================================================

DEFAULT_CONFIG = "config/config.yaml"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8502
CONNECTION_ATTEMPTS = 3
CONNECTION_RETRY_DELAY = 2

# ============================================================
# Logging
# ============================================================

logging.getLogger("werkzeug").setLevel(logging.ERROR)

logger = logging.getLogger("modbus_http_client")
logger.setLevel(logging.INFO)

console_handler = logging.StreamHandler()
console_handler.setFormatter(
    logging.Formatter(
        "[%(asctime)s] %(message)s",
        datefmt="%H:%M:%S",
    )
)

logger.addHandler(console_handler)

# ============================================================
# Global Modbus state
# ============================================================

class ModbusManager:
    def __init__(self, config):
        self.config = config
        self.client = None
        self.connected = False
        self.lock = threading.RLock()

        self.last_error = None
        self.last_operation = None
        self.last_operation_time = None

        self.sensor_values = {}
        self.sensor_errors = {}

        self.device_states = {}

        self.stop_event = threading.Event()
        self.poll_thread = None

    @property
    def device(self):
        devices = self.config.get("modbus", [])

        if not devices:
            raise ValueError("Nessun dispositivo Modbus configurato.")

        return devices[0]

    @property
    def sensors(self):
        return self.device.get("sensors", [])

    @property
    def write_devices(self):
        return (
            self.device.get("lights", [])
            + self.device.get("switches", [])
            + self.device.get("fans", [])
        )

    # --------------------------------------------------------
    # Connection
    # --------------------------------------------------------

    def create_client(self):
        device = self.device

        modbus_type = str(device.get("type", "tcp")).lower()
        host = device.get("host")
        port = int(device.get("port", 502))

        if modbus_type == "tcp":
            return ModbusTcpClient(
                host=host,
                port=port,
                timeout=3,
            )

        if modbus_type == "rtu":
            return ModbusSerialClient(
                port=host,
                baudrate=int(device.get("baudrate", 9600)),
                bytesize=int(device.get("bytesize", 8)),
                parity=device.get("parity", "N"),
                stopbits=int(device.get("stopbits", 1)),
                timeout=float(device.get("timeout", 1)),
            )

        raise ValueError(f"Tipo Modbus non supportato: {modbus_type}")

    def connect(self):
        with self.lock:
            if self.connected and self.client:
                return True

            self.last_error = None

            for attempt in range(1, CONNECTION_ATTEMPTS + 1):
                try:
                    if self.client:
                        try:
                            self.client.close()
                        except Exception:
                            pass

                    self.client = self.create_client()

                    if self.client.connect():
                        self.connected = True
                        self.last_error = None
                        self.set_operation("Connessione Modbus effettuata")
                        return True

                    self.last_error = ("Connessione Modbus fallita.")

                except Exception as exc:
                    self.connected = False
                    self.last_error = str(exc)
                    logger.error(f"Errore connessione (tentativo {attempt}): {exc}")

                if attempt < CONNECTION_ATTEMPTS:
                    time.sleep(CONNECTION_RETRY_DELAY)

            self.connected = False

            if self.client:
                try:
                    self.client.close()
                except Exception:
                    pass

            self.client = None
            self.set_operation(f"Connessione Modbus fallita dopo {CONNECTION_ATTEMPTS} tentativi")
            return False
    
    def close(self):
        with self.lock:
            self.stop_polling()

            if self.client:
                try:
                    self.client.close()
                except Exception:
                    pass

            self.client = None
            self.connected = False
            self.set_operation("Chiusura connessione Modbus effettuata")


    def handle_connection_loss(self):
        with self.lock:
            if not self.connected:
                return False

            logger.warning("Connessione Modbus persa... Avvio procedura di riconnessione.")
            self.connected = False

            if self.client:
                try:
                    self.client.close()
                except Exception:
                    pass

            self.client = None

        return self.connect()


    # --------------------------------------------------------
    # Helpers
    # --------------------------------------------------------

    def get_slave(self, item):
        return int(item.get("slave", 1))

    def ensure_connected(self):
        if not self.connected or self.client is None:
            raise RuntimeError("Client Modbus non connesso.")

    def set_operation(self, message):
        self.last_operation = message
        self.last_operation_time = time.time()
        logger.info(message)

    # --------------------------------------------------------
    # Read
    # --------------------------------------------------------

    def read_register(self, address, count=1, slave=1):
        with self.lock:
            self.ensure_connected()

            response = self.client.read_holding_registers(
                address=int(address),
                count=int(count),
                device_id=int(slave),
            )

            if response.isError():
                raise RuntimeError(str(response))

            return response.registers

    def read_sensor(self, sensor):
        name = sensor["name"]
        address = int(sensor["address"])
        slave = self.get_slave(sensor)

        try:
            registers = self.read_register(
                address=address,
                count=1,
                slave=slave,
            )

            if not registers:
                raise RuntimeError("Nessun dato ricevuto.")

            value = registers[0]

            # Optional scaling, compatible with config.yaml
            scale = sensor.get("scale", 1)

            try:
                value = value * float(scale)

                if float(scale).is_integer():
                    value = int(value)

            except Exception:
                pass

            self.sensor_values[name] = value
            self.sensor_errors.pop(name, None)

            return value

        except Exception as exc:
            self.sensor_errors[name] = str(exc)
            if self.client and not self.client.is_socket_open():
                logger.warning(f"Connessione persa durante la lettura del sensore '{name}'.")
                self.handle_connection_loss()
            return None

    # --------------------------------------------------------
    # Write
    # --------------------------------------------------------

    def write_register(self, address, value, slave=1):
        with self.lock:
            self.ensure_connected()

            response = self.client.write_register(
                address=int(address),
                value=int(value),
                device_id=int(slave),
            )

            if response.isError():
                raise RuntimeError(str(response))

            return True

    def execute_device_command(self, name, value=None):
        device = next(
            (
                item
                for item in self.write_devices
                if item.get("name") == name
            ),
            None,
        )

        if device is None:
            raise ValueError(f"Dispositivo '{name}' non trovato.")

        address = int(device["address"])
        slave = self.get_slave(device)

        if value is None:
            value = device.get("command_on")

        value = int(value)

        self.write_register(
            address=address,
            value=value,
            slave=slave,
        )
        
        if "command_on" in device and "command_off" in device:
            if value == int(device["command_on"]):
                self.device_states[name] = True
            elif value == int(device["command_off"]):
                self.device_states[name] = False
            else:
                self.device_states[name] = None

        self.set_operation(f"Scrittura {name}: registro {address} = {value}")

        return {
            "name": name,
            "address": address,
            "slave": slave,
            "value": value,
        }

    # --------------------------------------------------------
    # Polling
    # --------------------------------------------------------

    def start_polling(self):
        if self.poll_thread and self.poll_thread.is_alive():
            return

        self.stop_event.clear()

        self.poll_thread = threading.Thread(
            target=self.poll_loop,
            daemon=True,
        )

        self.poll_thread.start()

    def stop_polling(self):
        self.stop_event.set()

        if self.poll_thread and self.poll_thread.is_alive():
            self.poll_thread.join(timeout=2)

        self.poll_thread = None

    def poll_loop(self):
        next_read = {}

        while not self.stop_event.is_set():
            if not self.connected:
                time.sleep(0.2)
                continue

            now = time.time()

            for sensor in self.sensors:
                name = sensor["name"]
                interval = float(sensor.get("scan_interval", 5))

                if (name not in next_read or now >= next_read[name]):
                    self.read_sensor(sensor)
                    next_read[name] = now + interval

            time.sleep(0.05)

    # --------------------------------------------------------
    # Status
    # --------------------------------------------------------

    def status(self):
        device = self.device

        return {
            "connected": self.connected,
            "type": device.get("type", "tcp"),
            "host": device.get("host"),
            "port": device.get("port"),
            "last_error": self.last_error,
            "last_operation": self.last_operation,
            "last_operation_time": self.last_operation_time,
        }

    def data(self):
        sensors = []

        for sensor in self.sensors:
            name = sensor["name"]

            sensors.append(
                {
                    "name": name,
                    "address": sensor.get("address"),
                    "slave": self.get_slave(sensor),
                    "value": self.sensor_values.get(name),
                    "error": self.sensor_errors.get(name),
                    "scale": sensor.get("scale", 1),
                    "data_type": sensor.get(
                        "data_type",
                        "int16",
                    ),
                    "scan_interval": sensor.get(
                        "scan_interval",
                        5,
                    ),
                }
            )

        devices = []

        for item in self.write_devices:
            devices.append(
                {
                    "name": item.get("name"),
                    "address": item.get("address"),
                    "slave": self.get_slave(item),
                    "command_on": item.get("command_on"),
                    "command_off": item.get("command_off"),
                    "state": self.device_states.get(
                        item.get("name")
                    ),
                }
            )

        return {
            "sensors": sensors,
            "devices": devices,
        }


# ============================================================
# Flask
# ============================================================

app = Flask(__name__)

manager = None


# ============================================================
# HTML
# ============================================================

HTML = r"""
<!DOCTYPE html>
<html lang="it">

<head>

<meta charset="UTF-8">

<meta
    name="viewport"
    content="width=device-width, initial-scale=1.0"
>

<title>Modbus HTTP Client</title>

<style>

* {
    box-sizing: border-box;
}

body {
    margin: 0;
    padding: 0;

    font-family:
        -apple-system,
        BlinkMacSystemFont,
        "Segoe UI",
        Roboto,
        Arial,
        sans-serif;

    background: #111827;
    color: #f3f4f6;
}

.container {
    max-width: 1200px;
    margin: auto;
    padding: 20px;
}

header {
    display: flex;
    justify-content: space-between;
    align-items: center;

    gap: 20px;

    margin-bottom: 20px;
}

h1 {
    margin: 0;
    font-size: 28px;
}

h2 {
    margin-top: 0;
}

.card {
    background: #1f2937;
    border-radius: 12px;
    padding: 20px;
    margin-bottom: 20px;

    box-shadow:
        0 4px 12px rgba(0,0,0,.25);
}

.status {
    display: inline-flex;
    align-items: center;
    gap: 8px;

    padding: 8px 14px;
    border-radius: 999px;

    font-weight: 600;
}

.status.connected {
    background: #064e3b;
    color: #6ee7b7;
}

.status.disconnected {
    background: #7f1d1d;
    color: #fca5a5;
}

button {
    border: 0;
    border-radius: 8px;

    padding: 10px 16px;

    background: #2563eb;
    color: white;

    cursor: pointer;

    font-size: 15px;
}

button:hover {
    background: #1d4ed8;
}

button:disabled {
    opacity: .5;
    cursor: not-allowed;
}

button.danger {
    background: #dc2626;
}

button.secondary {
    background: #4b5563;
}

.grid {
    display: grid;

    grid-template-columns:
        repeat(auto-fit, minmax(250px, 1fr));

    gap: 15px;
}

.sensor {
    background: #111827;

    border-radius: 10px;

    padding: 15px;
}

.sensor-name {
    color: #9ca3af;
    margin-bottom: 8px;
}

.sensor-value {
    font-size: 30px;
    font-weight: bold;
}

.device {
    display: flex;

    align-items: center;
    justify-content: space-between;

    gap: 15px;

    background: #111827;

    border-radius: 10px;

    padding: 15px;
}

.device-info {
    flex: 1;
}

.device-name {
    font-weight: bold;
    font-size: 17px;
}

.device-address {
    color: #9ca3af;
    font-size: 13px;
}

.device-actions {
    display: flex;
    align-items: center;
    gap: 8px;
}

.switch {
    position: relative;

    display: inline-block;

    width: 54px;
    height: 30px;
}

.switch input {
    opacity: 0;
    width: 0;
    height: 0;
}

.slider {
    position: absolute;

    cursor: pointer;

    inset: 0;

    background: #4b5563;

    border-radius: 30px;

    transition: .2s;
}

.slider:before {
    content: "";

    position: absolute;

    width: 22px;
    height: 22px;

    left: 4px;
    top: 4px;

    background: white;

    border-radius: 50%;

    transition: .2s;
}

.switch input:checked + .slider {
    background: #16a34a;
}

.switch input:checked + .slider:before {
    transform: translateX(24px);
}

input[type="number"],
select {
    width: 100%;

    padding: 10px;

    background: #111827;

    color: white;

    border: 1px solid #374151;

    border-radius: 7px;

    margin-top: 5px;
}

.form-grid {
    display: grid;

    grid-template-columns:
        repeat(auto-fit, minmax(180px, 1fr));

    gap: 15px;

    margin-bottom: 15px;
}

label {
    color: #d1d5db;
}

.log {
    background: #030712;

    border-radius: 8px;

    padding: 15px;

    min-height: 80px;

    font-family: monospace;

    white-space: pre-wrap;

    color: #9ca3af;
}

.success {
    color: #6ee7b7;
}

.error {
    color: #fca5a5;
}

.small {
    font-size: 13px;
    color: #9ca3af;
}

.row {
    display: flex;

    gap: 10px;

    flex-wrap: wrap;

    align-items: center;
}

@media (max-width: 600px) {

    header {
        flex-direction: column;
        align-items: flex-start;
    }

    .device {
        flex-direction: column;
        align-items: stretch;
    }

    .device-actions {
        justify-content: space-between;
    }

}

</style>

</head>

<body>

<div class="container">

<header>

<div>
    <h1>Modbus HTTP Client</h1>
    <div class="small">
        Web interface per testare il server Modbus
    </div>
</div>

<div class="row">
    <span id="status" class="status disconnected">
        ● Disconnesso
    </span>

    <button id="connectButton" onclick="connectManually()" disabled>
        Connetti
    </button>
</div>

</header>


<!-- =====================================================
     CONNECTION
====================================================== -->

<div class="card">

<h2>Connessione</h2>

<div id="connectionInfo">
    Caricamento...
</div>

</div>


<!-- =====================================================
     SENSORS
====================================================== -->

<div class="card">

<h2>Sensori</h2>

<div id="sensors" class="grid">
    Nessun sensore configurato.
</div>

</div>


<!-- =====================================================
     DEVICES
====================================================== -->

<div class="card">

<h2>Comandi</h2>

<div
    id="devices"
    class="grid"
>
    Nessun dispositivo configurato.
</div>

</div>


<!-- =====================================================
     RAW MODBUS
====================================================== -->

<div class="card">

<h2>Raw Modbus</h2>

<p class="small">
    Usa questa sezione per testare direttamente i registri
    del server Modbus.
</p>

<div class="form-grid">

<div>
    <label>Slave ID</label>

    <input
        id="rawSlave"
        type="number"
        value="1"
        min="0"
        max="247"
    >
</div>

<div>
    <label>Indirizzo</label>

    <input
        id="rawAddress"
        type="number"
        value="0"
        min="0"
    >
</div>

<div>
    <label>Numero registri</label>

    <input
        id="rawCount"
        type="number"
        value="10"
        min="1"
        max="125"
    >
</div>

</div>

<div class="row">

<button onclick="rawRead()">
    Leggi Holding Registers
</button>

</div>

<br>

<div id="rawResult" class="log">
    Nessuna operazione eseguita.
</div>

</div>


<!-- =====================================================
     RAW WRITE
====================================================== -->

<div class="card">

<h2>Scrittura registro</h2>

<div class="form-grid">

<div>
    <label>Slave ID</label>

    <input
        id="writeSlave"
        type="number"
        value="1"
        min="0"
        max="247"
    >
</div>

<div>
    <label>Indirizzo</label>

    <input
        id="writeAddress"
        type="number"
        value="0"
        min="0"
    >
</div>

<div>
    <label>Valore</label>

    <input
        id="writeValue"
        type="number"
        value="0"
        min="0"
        max="65535"
    >
</div>

</div>

<button onclick="rawWrite()">
    Scrivi registro
</button>

</div>


<!-- =====================================================
     LOG
====================================================== -->

<div class="card">

<h2>Log</h2>

<div id="log" class="log">
    In attesa...
</div>

</div>

</div>


<script>

let connected = false;


/* ========================================================
   Utility
======================================================== */

function log(message, error = false) {

    const element = document.getElementById("log");

    const timestamp =
        new Date().toLocaleTimeString();

    element.innerHTML =
        `<span class="${error ? "error" : "success"}">`
        + `[${timestamp}] ${escapeHtml(message)}`
        + `</span>`;

}


function escapeHtml(value) {

    return String(value)
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#039;");

}


/* ========================================================
   Status
======================================================== */

async function updateStatus() {

    try {

        const response =
            await fetch("/api/status");

        const data =
            await response.json();

        connected = data.connected;

        const status =
            document.getElementById("status");

        const button =
            document.getElementById("connectButton");

        if (connected) {

            status.className =
                "status connected";

            status.textContent =
                "● Connesso";

            button.textContent =
                "Connesso";

            button.disabled = true;

        } else {

            status.className =
                "status disconnected";

            status.textContent =
                "● Disconnesso";

            button.textContent =
                "Connetti";

            button.disabled = false;

        }

        document.getElementById(
            "connectionInfo"
        ).innerHTML = `
            <div class="small">
                Tipo: <strong>${escapeHtml(data.type)}</strong>
                &nbsp; | &nbsp;
                Host: <strong>${escapeHtml(data.host)}</strong>
                &nbsp; | &nbsp;
                Porta: <strong>${escapeHtml(data.port)}</strong>
            </div>

            <br>

            <div class="small">
                Ultima operazione:
                ${escapeHtml(data.last_operation || "-")}
            </div>

            ${
                data.last_error
                ?
                `<div class="error">
                    ${escapeHtml(data.last_error)}
                </div>`
                :
                ""
            }
        `;

    } catch (error) {

        log(
            "Errore durante la lettura dello stato: "
            + error,
            true
        );

    }

}


/* ========================================================
   Connect / Disconnect
======================================================== */

async function connectManually() {

    const button =
        document.getElementById(
            "connectButton"
        );

    button.disabled = true;

    log("Tentativo di connessione...");

    try {

        const response =
            await fetch(
                "/api/connect",
                {
                    method: "POST"
                }
            );

        const data =
            await response.json();

        if (!response.ok) {

            throw new Error(
                data.error || "Connessione fallita"
            );

        }

        log(data.message);

        await updateStatus();

        await loadData();

    } catch (error) {

        log(
            error.message,
            true
        );

        await updateStatus();
    }
}

/* ========================================================
   Load data
======================================================== */

async function loadData() {

    try {

        const response =
            await fetch("/api/data");

        const data =
            await response.json();

        renderSensors(data.sensors);

        renderDevices(data.devices);

    } catch (error) {

        log(
            "Errore caricamento dati: "
            + error,
            true
        );

    }

}


/* ========================================================
   Sensors
======================================================== */

function renderSensors(sensors) {

    const container =
        document.getElementById("sensors");

    if (!sensors.length) {

        container.innerHTML =
            "Nessun sensore configurato.";

        return;
    }

    container.innerHTML =
        sensors.map(sensor => {

            let value =
                sensor.value === null ||
                sensor.value === undefined
                ? "NaN"
                : sensor.value;

            if (sensor.error) {

                value =
                    `<span class="error">
                        ${escapeHtml(sensor.error)}
                    </span>`;

            }

            return `
                <div class="sensor">

                    <div class="sensor-name">
                        ${escapeHtml(sensor.name)}
                    </div>

                    <div class="sensor-value">
                        ${value}
                    </div>

                    <div class="small">
                        Address:
                        ${sensor.address}
                        |
                        Slave:
                        ${sensor.slave}
                    </div>

                </div>
            `;

        }).join("");

}


/* ========================================================
   Devices
======================================================== */

function renderDevices(devices) {

    const container =
        document.getElementById("devices");

    if (!devices.length) {

        container.innerHTML =
            "Nessun dispositivo configurato.";

        return;
    }

    container.innerHTML =
        devices.map(device => {

            const momentary =
                String(device.command_on)
                === String(device.command_off);

            let controls = "";

            if (momentary) {

                controls = `
                    <button
                        onclick="executeDevice(
                            '${escapeJs(device.name)}',
                            ${Number(device.command_on)}
                        )"
                        ${connected ? "" : "disabled"}
                    >
                        Avvia
                    </button>
                `;

            } else {

                controls = `
                    <label class="switch">

                        <input
                            type="checkbox"
                            ${device.state === true ? "checked" : ""}
                            ${connected ? "" : "disabled"}
                            onchange="
                                toggleDevice(
                                    '${escapeJs(device.name)}',
                                    this.checked
                                )
                            "
                        >


                        <span class="slider"></span>

                    </label>
                `;

            }

            return `
                <div class="device">

                    <div class="device-info">

                        <div class="device-name">
                            ${escapeHtml(device.name)}
                        </div>

                        <div class="device-address">

                            Address:
                            ${device.address}

                            |
                            Slave:
                            ${device.slave}

                            |
                            ON:
                            ${device.command_on}

                            |
                            OFF:
                            ${device.command_off}

                        </div>

                    </div>

                    <div class="device-actions">

                        ${controls}

                    </div>

                </div>
            `;

        }).join("");

}


function escapeJs(value) {

    return String(value)
        .replaceAll("\\", "\\\\")
        .replaceAll("'", "\\'");

}


/* ========================================================
   Device commands
======================================================== */

async function toggleDevice(name, state) {

    const response =
        await fetch(
            "/api/device",
            {
                method: "POST",

                headers: {
                    "Content-Type":
                        "application/json"
                },

                body: JSON.stringify({
                    name: name,
                    state: state
                })
            }
        );

    const data =
        await response.json();

    if (!response.ok) {

        log(
            data.error || "Errore",
            true
        );

        return;
    }

    log(data.message);

}


async function executeDevice(name, value) {

    const response =
        await fetch(
            "/api/device",
            {
                method: "POST",

                headers: {
                    "Content-Type":
                        "application/json"
                },

                body: JSON.stringify({
                    name: name,
                    value: value
                })
            }
        );

    const data =
        await response.json();

    if (!response.ok) {

        log(
            data.error || "Errore",
            true
        );

        return;
    }

    log(data.message);

}


/* ========================================================
   Raw read
======================================================== */

async function rawRead() {

    const slave =
        Number(
            document.getElementById(
                "rawSlave"
            ).value
        );

    const address =
        Number(
            document.getElementById(
                "rawAddress"
            ).value
        );

    const count =
        Number(
            document.getElementById(
                "rawCount"
            ).value
        );

    const result =
        document.getElementById(
            "rawResult"
        );

    result.textContent =
        "Lettura in corso...";

    try {

        const response =
            await fetch(
                "/api/raw/read",
                {
                    method: "POST",

                    headers: {
                        "Content-Type":
                            "application/json"
                    },

                    body: JSON.stringify({
                        slave,
                        address,
                        count
                    })
                }
            );

        const data =
            await response.json();

        if (!response.ok) {

            throw new Error(
                data.error || "Errore Modbus"
            );

        }

        let text = "";

        data.registers.forEach(
            (value, index) => {

                const addr =
                    address + index;

                const hex =
                    "0x"
                    + Number(value)
                        .toString(16)
                        .padStart(4, "0")
                        .toUpperCase();

                text +=
                    `Address ${addr}: `
                    + `${value} `
                    + `(${hex})\n`;

            }
        );

        result.textContent = text;

        log(
            `Letti ${data.registers.length} registri`
        );

    } catch (error) {

        result.textContent =
            error.message;

        log(
            error.message,
            true
        );

    }

}


/* ========================================================
   Raw write
======================================================== */

async function rawWrite() {

    const slave =
        Number(
            document.getElementById(
                "writeSlave"
            ).value
        );

    const address =
        Number(
            document.getElementById(
                "writeAddress"
            ).value
        );

    const value =
        Number(
            document.getElementById(
                "writeValue"
            ).value
        );

    try {

        const response =
            await fetch(
                "/api/raw/write",
                {
                    method: "POST",

                    headers: {
                        "Content-Type":
                            "application/json"
                    },

                    body: JSON.stringify({
                        slave,
                        address,
                        value
                    })
                }
            );

        const data =
            await response.json();

        if (!response.ok) {

            throw new Error(
                data.error || "Errore Modbus"
            );

        }

        log(
            `Registro ${address} scritto con valore ${value}`
        );

        await loadData();

    } catch (error) {

        log(
            error.message,
            true
        );

    }

}


/* ========================================================
   Automatic refresh
======================================================== */

setInterval(
    async () => {

        await updateStatus();

        if (connected) {
            await loadSensors();
        }

    },
    1000
);

async function loadSensors() {

    try {

        const response =
            await fetch("/api/data");

        const data =
            await response.json();

        renderSensors(data.sensors);

    } catch (error) {

        log(
            "Errore caricamento sensori: "
            + error,
            true
        );

    }

}


updateStatus();
loadData();

</script>

</body>

</html>
"""


# ============================================================
# Routes
# ============================================================

@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/status")
def api_status():
    return jsonify(manager.status())


@app.route("/api/data")
def api_data():
    return jsonify(manager.data())


@app.route("/api/connect", methods=["POST"])
def api_connect():
    success = manager.connect()

    if not success:
        return jsonify(
            {
                "error": manager.last_error
                or "Connessione fallita."
            }
        ), 500

    return jsonify(
        {
            "success": True,
            "message": "Connessione Modbus effettuata.",
        }
    )

@app.route("/api/device", methods=["POST"])
def api_device():
    if not manager.connected:
        return jsonify(
            {
                "error": "Client Modbus non connesso."
            }
        ), 400

    try:
        data = request.get_json(force=True)

        name = data.get("name")

        if not name:
            raise ValueError(
                "Parametro 'name' mancante."
            )

        value = data.get("value")

        # If state is provided, translate it to
        # command_on / command_off.
        if "state" in data:

            device = next(
                (
                    item
                    for item in manager.write_devices
                    if item.get("name") == name
                ),
                None,
            )

            if device is None:
                raise ValueError(
                    f"Dispositivo '{name}' non trovato."
                )

            if bool(data["state"]):
                value = device.get("command_on")
            else:
                value = device.get("command_off")

        result = manager.execute_device_command(
            name=name,
            value=value,
        )

        return jsonify(
            {
                "success": True,
                "message":
                    f"Dispositivo {name}: "
                    f"scritto valore {result['value']}.",
                "result": result,
            }
        )

    except Exception as exc:

        manager.last_error = str(exc)

        return jsonify(
            {
                "error": str(exc)
            }
        ), 500


# ============================================================
# Raw Modbus API
# ============================================================

@app.route("/api/raw/read", methods=["POST"])
def api_raw_read():

    if not manager.connected:
        return jsonify(
            {
                "error": "Client Modbus non connesso."
            }
        ), 400

    try:

        data = request.get_json(force=True)

        slave = int(data.get("slave", 1))
        address = int(data.get("address", 0))
        count = int(data.get("count", 1))

        if count < 1 or count > 125:
            raise ValueError(
                "Count deve essere compreso tra 1 e 125."
            )

        registers = manager.read_register(
            address=address,
            count=count,
            slave=slave,
        )

        manager.set_operation(
            f"Raw read: slave={slave}, "
            f"address={address}, count={count}"
        )

        return jsonify(
            {
                "success": True,
                "slave": slave,
                "address": address,
                "count": count,
                "registers": registers,
            }
        )

    except Exception as exc:

        manager.last_error = str(exc)

        return jsonify(
            {
                "error": str(exc)
            }
        ), 500


@app.route("/api/raw/write", methods=["POST"])
def api_raw_write():

    if not manager.connected:
        return jsonify(
            {
                "error": "Client Modbus non connesso."
            }
        ), 400

    try:
        data = request.get_json(force=True)

        slave = int(data.get("slave", 1))
        address = int(data.get("address", 0))
        value = int(data.get("value", 0))

        if value < 0 or value > 65535:
            raise ValueError(
                "Il valore deve essere compreso "
                "tra 0 e 65535."
            )

        manager.write_register(
            address=address,
            value=value,
            slave=slave,
        )

        manager.set_operation(
            f"Raw write: slave={slave}, "
            f"address={address}, value={value}"
        )

        return jsonify(
            {
                "success": True,
                "message": "Scrittura effettuata.",
                "slave": slave,
                "address": address,
                "value": value,
            }
        )
    except Exception as exc:
        manager.last_error = str(exc)
        return jsonify(
            {
                "error": str(exc)
            }
        ), 500

# ============================================================
# Config
# ============================================================

def load_config(path):
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"File di configurazione '{path}' non trovato."
        )

    with open(path, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    if not config:
        raise ValueError(
            "File di configurazione vuoto."
        )

    if "modbus" not in config:
        raise ValueError(
            "Configurazione priva della sezione 'modbus'."
        )

    if not config["modbus"]:
        raise ValueError(
            "La sezione 'modbus' è vuota."
        )

    return config

# ============================================================
# Main
# ============================================================

def main():
    global manager

    parser = argparse.ArgumentParser(description="Web HTTP client per Modbus")
    parser.add_argument(
        "-c",
        "--config",
        default=DEFAULT_CONFIG,
        help=(
            "File YAML di configurazione "
            f"(default: {DEFAULT_CONFIG})"
        ),
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=(
            f"Indirizzo HTTP "
            f"(default: {DEFAULT_HOST})"
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=(
            f"Porta HTTP "
            f"(default: {DEFAULT_PORT})"
        ),
    )

    args = parser.parse_args()
    try:
        config = load_config(args.config)
        manager = ModbusManager(config)
    except Exception as exc:
        print(f"Errore configurazione: {exc}")
        raise SystemExit(1)

    manager.start_polling()
    if manager.connect():
        logger.info("Connessione Modbus iniziale riuscita.")
    else:
        logger.warning("Connessione Modbus iniziale fallita.")

    print()
    print("=" * 60)
    print(" MODBUS HTTP CLIENT")
    print("=" * 60)

    device = manager.device

    print(f" Modbus: {device.get('type', 'tcp').upper()}")
    print(f" Target: {device.get('host')}:{device.get('port', 502)}")
    print(f" Web: http://{args.host}:{args.port}")
    print("=" * 60)
    print()

    try:
        app.run(
            host=args.host,
            port=args.port,
            threaded=True,
            debug=False,
        )
    finally:
        manager.close()

if __name__ == "__main__":
    main()

