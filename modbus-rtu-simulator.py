import socket
import threading
import struct
import random
import argparse
import time
import yaml

SERIALPORT = "/dev/pts/3"

# Optional: for RTU serial support, install pyserial
try:
    import serial
except ImportError:
    serial = None

# CRC16 (Modbus) implementation
def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 0x0001:
                crc >>= 1
                crc ^= 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF

# Pack values for coils or registers
def pack_value(val, dtype, order=None):
    if dtype == 'Boolean':
        return 1 if val else 0
    if 'float' in dtype.lower():
        raw = struct.pack('>f', val)
        b = list(raw)
        if order == '1234': return [(b[0]<<8)|b[1], (b[2]<<8)|b[3]]
        if order == '2143': return [(b[1]<<8)|b[0], (b[3]<<8)|b[2]]
        if order == '3412': return [(b[2]<<8)|b[3], (b[0]<<8)|b[1]]
        if order == '4321': return [(b[3]<<8)|b[2], (b[1]<<8)|b[0]]
        raise ValueError(f"Unknown byte order: {order}")
    if 'signed' in dtype.lower():
        i = int(val) & 0xFFFF
        return [i]
    if 'unsigned' in dtype.lower():
        return [int(val) & 0xFFFF]
    raise ValueError(f"Unsupported data type: {dtype}")

# Simulation engine
def simulate(entries, func, start, count):
    results = []
    for i in range(count):
        addr = start + i
        entry = next((e for e in entries if e['func'] == func and addr >= e['offset'] and addr < e['offset'] + e.get('num', 1)), None)
        if entry:
            if entry['dtype'] == 'Boolean':
                results.append(random.choice([0, 1]))
            else:
                val = random.uniform(entry['vmin'], entry['vmax'])
                words = pack_value(val, entry['dtype'], entry['order'])
                results.append(words[addr - entry['offset']])
        else:
            results.append(0)
    return results

# Modbus RTU handler
def handle_rtu(frame, ser, entries, unit_id):
    if frame[0] != unit_id:
        return
    func = frame[1]
    start, qty = struct.unpack('>HH', frame[2:6])
    print(f"Command received: id {unit_id}, func {func}, start {start}, qty {qty}")
    
    if func in (1, 2):
        bits = simulate(entries, f"{func:02d}", start, qty)
        bc = (qty + 7) // 8
        data = bytearray(bc)
        for i, b in enumerate(bits):
            if b:
                data[i // 8] |= 1 << (i % 8)
        resp = bytearray([unit_id, func, bc]) + data
        print(f"Response: func {func}, data: {data.hex()}")
    elif func in (3, 4):
        regs = simulate(entries, f"{func:02d}", start, qty)
        resp = bytearray([unit_id, func, len(regs) * 2])
        for r in regs:
            resp += struct.pack('>H', r)
        print(f"Response: func {func}, regs: {regs}")
    else:
        print(f"Command not supported: func {func}")
        return
    c = crc16(resp)
    resp += struct.pack('<H', c)
    ser.write(resp)
    print(f"Response sent: {resp.hex()}")

# Modbus RTU server
def rtu_server(port, baud, entries, unit_id=1, running_flag=None):
    if not serial:
        print('Error: pyserial not installed')
        return
    ser = serial.Serial(port, baudrate=baud, timeout=0.1)
    buf = bytearray()
    while running_flag and running_flag.is_set():
        b = ser.read(1)
        if not b:
            continue
        buf += b
        if len(buf) < 8:
            continue
        for i in range(8, len(buf) + 1):
            frame = bytes(buf[:i])
            rc = frame[-2] | (frame[-1] << 8)
            if crc16(frame[:-2]) == rc:
                handle_rtu(frame, ser, entries, unit_id)
                buf = buf[i:]
                break
    ser.close()

# Load Modbus configuration from a YAML file
def load_modbus_config(yaml_path):
    with open(yaml_path, 'r') as file:
        config = yaml.safe_load(file)

    return config

# Convert the YAML data into Modbus register entries
def convert_yaml_to_entries(config):
    entries = []
    
    # Coils
    for i, value in enumerate(config.get('coils', {}).get('values', [])):
        entries.append({
            'func': '01',
            'offset': i,
            'dtype': 'Boolean',
            'order': '1234',
            'num': 1,
            'vmin': value,
            'vmax': value
        })
    
    # Discrete Inputs
    for i, value in enumerate(config.get('discrete_inputs', {}).get('values', [])):
        entries.append({
            'func': '02',
            'offset': i,
            'dtype': 'Boolean',
            'order': '1234',
            'num': 1,
            'vmin': value,
            'vmax': value
        })
    
    # Holding Registers
    for i, value in enumerate(config.get('holding_registers', {}).get('values', [])):
        entries.append({
            'func': '03',
            'offset': i,
            'dtype': '16-bit signed integer',
            'order': '1234',
            'num': 1,
            'vmin': value,
            'vmax': value
        })
    
    # Input Registers
    for i, value in enumerate(config.get('input_registers', {}).get('values', [])):
        entries.append({
            'func': '04',
            'offset': i,
            'dtype': '16-bit signed integer',
            'order': '1234',
            'num': 1,
            'vmin': value,
            'vmax': value
        })

    return entries

# Main function to start the RTU simulator
def start_rtu_simulator(port, baud, config_path):
    config = load_modbus_config(config_path)
    entries = convert_yaml_to_entries(config)
    slave_id = config.get('slave_id', 1)
    
    running_flag = threading.Event()
    running_flag.set()  # Start the server

    # Start RTU server in a separate thread
    threading.Thread(target=rtu_server, args=(port, baud, entries, slave_id, running_flag), daemon=True).start()

    print(f"Modbus RTU Simulator running on {port}, baudrate {baud} and slave_id {slave_id} ... Press Ctrl+C to stop.")
    try:
        while running_flag.is_set():
            time.sleep(1)  # Main loop keeps the server running
    except KeyboardInterrupt:
        print("Stopping the Modbus RTU Simulator.")
        running_flag.clear()

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Modbus RTU Simulator')
    parser.add_argument('--serial-port', default=SERIALPORT, help='Serial port to listen on')
    parser.add_argument('--baudrate', type=int, default=9600, help='Baudrate for serial communication')
    parser.add_argument('--config', default="config/registers.yaml", help='Path to the register YAML configuration file')
    args = parser.parse_args()

    # Start the Modbus RTU Simulator with the provided configuration and serial port
    start_rtu_simulator(args.serial_port, args.baudrate, args.config)
