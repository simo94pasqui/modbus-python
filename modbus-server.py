import os
import asyncio
import threading
import argparse
import configparser
import logging
import logging.handlers

import pymodbus.client as ModbusClient
from pymodbus.server import StartTcpServer
from pymodbus.datastore import ModbusServerContext, ModbusSequentialDataBlock

class NullHandler(logging.Handler):
    def emit(self, record):
        pass

# --- Logging ---
logger = logging.getLogger("modbus")
logger.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s %(levelname)s %(message)s')

syslog_handler = logging.handlers.SysLogHandler(address='/dev/log')
syslog_handler.setLevel(logging.INFO)
syslog_handler.setFormatter(formatter)
logger.addHandler(syslog_handler)

console_handler = logging.StreamHandler()
console_handler.setLevel(logging.DEBUG)
console_handler.setFormatter(formatter)
logger.addHandler(console_handler)

logging.getLogger("pymodbus").addHandler(NullHandler())
logging.getLogger("pymodbus.client").addHandler(NullHandler())
logging.getLogger("pymodbus.server").addHandler(NullHandler())
logging.getLogger("pymodbus.transaction").addHandler(NullHandler())
logging.getLogger("pymodbus.framer").addHandler(NullHandler())
logging.getLogger("pymodbus.device").addHandler(NullHandler())

# --- Config Helper ---
def get_int(cfg, sec, key): return cfg.getint(sec, key)
def get_float(cfg, sec, key): return cfg.getfloat(sec, key)
def get_str(cfg, sec, key): return cfg.get(sec, key)
def get_int_list(cfg, sec, key):
    return [int(x.strip()) for x in cfg.get(sec, key).split(",")]

# --- Classe per rappresentare il sistema Modbus ---
class ModbusSystem:
    def __init__(self):
        # Configurazione Server Modbus TCP
        self.tcp_ip = "0.0.0.0"
        self.tcp_port = 502

        # Configurazione Device Modbus RTU
        self.serial_port = ""
        self.framer = "rtu"
        self.baudrate = 9600
        self.bytesize = 8
        self.parity = "E"
        self.stopbits = 1
        self.timeout = 0.3
        self.retries = 0

        # Configurazione Topologia
        self.element_size = 0
        self.max_elements = 0
        self.first_slave_id = 0
        self.slave_ids = []

        # Configurazione Indirizzamento
        self.modbus_byte_length = 32
        self.modbus_id_min = 0
        self.modbus_id_max = 0
        self.modbus_read_start_addr = 0
        self.modbus_registers_to_read = 60
        self.modbus_write_start_addr = 0
        self.modbus_write_cmd_offset = 0

        # Configurazione Registri
        self.read_registers = []
        self.write_registers = []

        # Configurazione Timing
        self.sync_interval = 1.0

        # Tabelle runtime
        self.table = []
        self.table_shadow = []

        # Coda scritture
        self.queue_size = 10
        self.queue_addr = [0] * self.queue_size
        self.queue_val = [0] * self.queue_size
        self.queue_in = 0
        self.queue_out = 0

        # Tabelle dati
        self.queue_size = 10
        self.queue_addr = [0] * self.queue_size
        self.queue_val = [0] * self.queue_size
        self.queue_in = 0
        self.queue_out = 0

# --- Lettura della configurazione ---
def load_config(path: str, system: ModbusSystem):
    if not os.path.exists(path):
        raise FileNotFoundError(f"File di configurazione '{path}' non trovato.")

    cfg = configparser.ConfigParser()
    cfg.read(path)

    # Configurazione Server Modbus TCP
    system.tcp_ip = get_str(cfg, "CONFIG", "TCP_IP")
    system.tcp_port = get_int(cfg, "CONFIG", "TCP_PORT")

    # Configurazione Device Modbus RTU
    system.serial_port = get_str(cfg, "CONFIG", "SERIAL_PORT")
    system.framer = get_str(cfg, "CONFIG", "FRAMER")
    system.baudrate = get_int(cfg, "CONFIG", "BAUDRATE")
    system.bytesize = get_int(cfg, "CONFIG", "BYTESIZE")
    system.parity = get_str(cfg, "CONFIG", "PARITY")
    system.stopbits = get_int(cfg, "CONFIG", "STOPBITS")
    system.timeout = get_float(cfg, "CONFIG", "TIMEOUT")
    system.retries = get_int(cfg, "CONFIG", "RETRIES")

    # Configurazione Topologia
    system.element_size = get_int(cfg, "CONFIG", "ELEMENT_SIZE")
    system.max_elements = get_int(cfg, "CONFIG", "MAX_ELEMENTS")
    system.first_slave_id = get_int(cfg, "CONFIG", "FIRST_SLAVE_ID")
    system.slave_ids = get_int_list(cfg, "CONFIG", "SLAVE_IDS")

    # Configurazione Indirizzamento
    system.modbus_byte_length = int(cfg.get('CONFIG', 'MODBUS_BYTE_LENGTH'))
    system.modbus_id_min = int(cfg.get('CONFIG', 'MODBUS_ID_MIN'))
    system.modbus_id_max = int(cfg.get('CONFIG', 'MODBUS_ID_MAX'))
    system.modbus_read_start_addr = int(cfg.get('CONFIG', 'MODBUS_READ_START_ADDR'))
    system.modbus_registers_to_read = int(cfg.get('CONFIG', 'MODBUS_REGISTERS_TO_READ'))
    system.modbus_write_start_addr = int(cfg.get('CONFIG', 'MODBUS_WRITE_START_ADDR'))
    system.modbus_write_cmd_offset = int(cfg.get('CONFIG', 'MODBUS_WRITE_CMD_OFFSET'))

    # Configurazione Registri
    system.read_registers = get_int_list(cfg, "CONFIG", "READ_REGISTERS")
    system.write_registers = get_int_list(cfg, "CONFIG", "WRITE_REGISTERS")

    # Configurazione Timing
    system.sync_interval = get_float(cfg, "CONFIG", "SYNC_INTERVAL_SEC")

    system.table = [0] * (system.max_elements * system.element_size)
    system.table_shadow = [0] * (system.max_elements * system.element_size)
    system.queue_size = 10
    system.queue_addr = [0] * system.queue_size
    system.queue_val = [0] * system.queue_size
    system.queue_in = 0
    system.queue_out = 0
    
    logger.debug("Configurazione caricata!")

# --- Client Modbus RTU asincrono ---
async def get_rtu_client(system: ModbusSystem):
    try:
        client = ModbusClient.AsyncModbusSerialClient(
            port=system.serial_port,
            framer=system.framer,
            baudrate=system.baudrate,
            bytesize=system.bytesize,
            parity=system.parity,
            stopbits=system.stopbits,
            timeout=system.timeout,
            retries=system.retries
        )
        await client.connect()
        return client

    except Exception as e:
        logger.error(f"Errore durante la connessione al dispositivo RTU: {e}")
        return None

# --- Lettura dei registri da un dispositivo Modbus RTU ---
async def read_rtu_modbus(client, start, length, system: ModbusSystem):
    elemento = start // system.element_size
    if system.slave_ids[elemento] == 0:
        return [0] * length

    try:
        response = await client.read_holding_registers(system.modbus_read_start_addr + system.modbus_byte_length, count=system.modbus_registers_to_read, device_id=(system.first_slave_id + elemento))
        if response.isError():
            logger.error(f"Errore durante la lettura del registro (elemento {elemento}): {response}")
            return [0] * length

        results = [0] * system.modbus_byte_length
        for reg in response.registers:
            results.append(reg >> 8)
            results.append(reg & 0xFF)

        # Elaborazione dei registri letti
        for i in system.read_registers:
            if i + 1 < len(results):
                results[i] += results[i+1] * system.modbus_read_start_addr
        return results[system.modbus_byte_length:]

    except Exception as e:
        logger.error(f"Errore Modbus RTU (elemento {elemento}): {e}")
        return [0] * length

# --- Scrittura sui registri di un dispositivo Modbus RTU ---
async def write_rtu_modbus(client, address, value, system: ModbusSystem):
    elemento = address // system.element_size
    registro = address % system.element_size
    if system.slave_ids[elemento] == 0 or registro < system.modbus_byte_length:
        return

    try:
        if registro in system.write_registers:
            high = (value >> 8) & 0xFF
            low = value & 0xFF
            response = await client.write_registers((system.modbus_write_start_addr + registro), [high, low], device_id=(system.first_slave_id + elemento))
        else:
            response = await client.write_registers((system.modbus_write_start_addr + registro), [value], device_id=(system.first_slave_id + elemento))

        if response.isError():
            logger.error(f"Errore scrittura Modbus (elemento {elemento} - address {address})")

    except Exception as e:
        logger.error(f"Errore scrittura Modbus (elemento {elemento} - address {address}): {e}")

# --- Sincronizzazione dei registri tra client e server ---
async def sync_loop(client, system: ModbusSystem):
    length = system.modbus_id_max - system.modbus_id_min

    for ele in range(1, system.max_elements):
        if system.queue_out != system.queue_in and system.slave_ids[ele] > 0:
            await write_rtu_modbus(client, system.queue_addr[system.queue_out], system.queue_val[system.queue_out], system)
            system.queue_out = (system.queue_out + 1) % system.queue_size

        startaddress = ele * system.element_size + system.modbus_id_min
        rtu_values = await read_rtu_modbus(client, startaddress, length, system)
        for i, id in enumerate(range(system.modbus_id_min, system.modbus_id_max)):
            idx = ele * system.element_size + id
            if system.table[idx] == system.table_shadow[idx]:
                system.table[idx] = rtu_values[i]
                system.table_shadow[idx] = rtu_values[i]
            else:
                logger.debug(f"Scrittura MB registro {idx} con valore {system.table[idx]}")
                await write_rtu_modbus(client, idx, system.table[idx])
                system.table_shadow[idx] = system.table[idx]

# --- Classe per gestire il blocco dei dati Modbus ---
class MirrorDataBlock(ModbusSequentialDataBlock):
    def __init__(self, system):
        super().__init__(0, system.table)
        self.system = system

    def setValues(self, address, value, **kwargs):
        for offset, v in enumerate(value):
            logger.debug(f"Scrittura indirizzo {address + offset} valori {v}")
            addr = address + offset
            if (address + offset) % self.system.element_size == self.system.modbus_write_cmd_offset:
                self.system.queue_val[self.system.queue_in] = v
                self.system.queue_addr[self.system.queue_in] = addr
                self.system.queue_in = (self.system.queue_in+1) % self.system.queue_size
            else:
                self.system.table[addr] = v
        return super().setValues(address, value, **kwargs)

    def getValues(self, address, count=1, **kwargs):
        logger.debug(f"Lettura indirizzo {address} count {count}")
        return self.system.table[address:address + count]

    async def async_getValues(self, function_code, address, count, **kwargs):
        logger.debug(f"Async lettura fc={function_code} indirizzo {address} count {count}")
        return self.system.table[address:address + count]

    async def async_setValues(self, *args, **kwargs):
        if len(args) == 3:
            code, address, value = args
        elif len(args) == 2:
            address, value = args
        else:
            raise TypeError(f"async_setValues riceve {len(args)} argomenti imprevisti")

        for offset, v in enumerate(value):
            logger.debug(f"Async scrittura indirizzo {code} {address + offset} valori {v}")
            addr = address + offset
            if (address + offset) % self.system.element_size == self.system.modbus_write_cmd_offset:
                self.system.queue_val[self.system.queue_in] = v
                self.system.queue_addr[self.system.queue_in] = addr
                self.system.queue_in = (self.system.queue_in+1) % self.system.queue_size
            else:
                self.system.table[addr] = v

# --- Avvio del server Modbus TCP ---
def start_server_tcp_modbus(system: ModbusSystem):
    block = MirrorDataBlock(system)
    context = ModbusServerContext(block, single=True)
    StartTcpServer(context, address=(system.tcp_ip, system.tcp_port))

# --- Main asincrono ---
async def main():
    # Parser parametri in ingresso
    parser = argparse.ArgumentParser(description="Modbus Server")
    parser.add_argument('-c', '--config', type=str, default='/etc/modbus-server/modbus-server.conf', help='Percorso del file di configurazione')
    args = parser.parse_args()

    try:
        # Carica la configurazione
        system = ModbusSystem()
        load_config(args.config, system)

        client = None
        try:
            client = await get_rtu_client(system)
            if client is None:
                logger.error("Connessione Modbus RTU fallita. Programma interrotto.")
                return

            # Avvia il server Modbus TCP in un thread separato
            threading.Thread(target=start_server_tcp_modbus, args=(system,), daemon=True).start()

            logger.info("Server avviato.")

            try:
                while True:
                    starttime = asyncio.get_event_loop().time()
                    await sync_loop(client, system)
                    elapsed = asyncio.get_event_loop().time() - starttime
                    sleeptime = system.sync_interval - elapsed
                    logger.debug(f"time {sleeptime}")
                    if sleeptime > 0:
                        await asyncio.sleep(sleeptime)

            except asyncio.CancelledError:
                logger.info("Asyncio loop cancellato.")
            
        finally:
            if client:
                try:
                    await client.close()
                except Exception as e:
                    logger.error(f"Errore durante la chiusura del client: {e}")

    except FileNotFoundError as e:
        logger.error("Caricamento della configurazione fallita. Programma interrotto.")
        return

if __name__ == '__main__':
    asyncio.run(main())
    logger.info("Programma interrotto.")
