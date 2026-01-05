# MODBUS PYTHON

- [Configurazione ambiente virtuale](#configurazione-ambiente-virtuale)
- [Modbus Server](#modbus-server)
- [Modbus Gui](#modbus-gui)
- [Modbus RTU-Simulator](#modbus-rtu-simulator)

## Configurazione ambiente virtuale

#### 1) Creazione ambiente virtuale
```
python3 -m venv modbus-venv
```

#### 2) Avvio ambiente virtuale
```
source modbus-venv/bin/activate
```

#### 3) Installazione pacchetti
```
sudo apt install socat
pip3 install pymodbus==3.11.3
pip3 install pyyaml pyserial PyQt5 pyqt-switch PyInstaller
```

## Modbus Server

Questo programma implementa un server Modbus TCP e un client Modbus RTU che si sincronizzano per leggere e scrivere registri su dispositivi Modbus.

#### Funzionalità

- **Server Modbus TCP**: Espone i dati in modalità TCP/IP per altri dispositivi o applicazioni che supportano il protocollo Modbus.
- **Client Modbus RTU**: Si connette a dispositivi RTU tramite seriale e gestisce la lettura e scrittura dei registri.
- **Sincronizzazione automatica**: I registri tra il client RTU e il server TCP vengono sincronizzati automaticamente a intervalli regolari.

#### Configurazione
##### File di configurazione (/etc/modbus-server/modbus-server.conf)

Il programma legge la configurazione da un file CONF. Ecco un esempio di struttura del file di configurazione:

```
[CONFIG]

# modbus_tcp
TCP_IP = 192.168.1.100
TCP_PORT = 502

# modbus_rtu
SERIAL_PORT = /dev/ttyUSB0
FRAMER = rtu
BAUDRATE = 9600
BYTESIZE = 8
PARITY = E
STOPBITS = 1
TIMEOUT = 0.3
RETRIES = 3

# topology
ELEMENT_SIZE = 8
MAX_ELEMENTS = 5
FIRST_SLAVE_ID = 1
SLAVE_IDS = 1,2,3,4,5

# addressing
MODBUS_BYTE_LENGTH = 2
MODBUS_ID_MIN = 0
MODBUS_ID_MAX = 10
MODBUS_READ_START_ADDR = 0
MODBUS_REGISTERS_TO_READ = 10
MODBUS_WRITE_START_ADDR = 0
MODBUS_WRITE_CMD_OFFSET = 2

# registers
READ_REGISTERS = 0,1,2
WRITE_REGISTERS = 0,3

# timing
SYNC_INTERVAL_SEC = 1.0
```

##### Parametri principali:
- modbus_tcp:
  - TCP_IP: Indirizzo IP del server Modbus TCP.
  - TCP_PORT: Porta TCP (di default 502).

- modbus_rtu:
  - SERIAL_PORT: Porta seriale del dispositivo RTU (es. /dev/ttyUSB0 o COM1).
  - FRAMER: Tipo di framer, di solito "rtu".
  - BAUDRATE: Velocità di trasmissione dati (es. 9600, 19200, 115200).
  - BYTESIZE: Numero di bit di dati (es. 8).
  - PARITY: Parità ("N" per nessuna parità, "E" per pari, "O" per dispari).
  - STOPBITS: Numero di bit di stop (di solito 1).
  - TIMEOUT: Timeout in secondi per le comunicazioni seriali.
  - RETRIES: Numero di tentativi di riconnessione in caso di errore.

- topology:
  - ELEMENT_SIZE: La dimensione di ciascun elemento (in byte).
  - MAX_ELEMENTS: Numero massimo di dispositivi slave.
  - FIRST_SLAVE_ID: ID del primo dispositivo slave.
  - SLAVE_IDS: Lista degli ID dei dispositivi slave.

- addressing:
  - MODBUS_BYTE_LENGTH: Lunghezza del byte Modbus.
  - MODBUS_ID_MIN, MODBUS_ID_MAX: Intervallo degli ID Modbus da leggere.
  - MODBUS_READ_START_ADDR: Indirizzo di partenza per la lettura dei registri.
  - MODBUS_REGISTERS_TO_READ: Numero di registri da leggere.
  - MODBUS_WRITE_START_ADDR: Indirizzo di partenza per la scrittura dei registri.
  - MODBUS_WRITE_CMD_OFFSET: Offset per il comando di scrittura.

- registers:
  - READ_REGISTERS: Lista degli indirizzi dei registri da leggere.
  - WRITE_REGISTERS: Lista degli indirizzi dei registri da scrivere.

- timing:
  - SYNC_INTERVAL_SEC: Intervallo di sincronizzazione in secondi.

#### Avvio del programma

Modificare il file `config.ini` secondo le esigenze del tuo sistema.

1. Con `systemd`
  
    Lanciare l'installer
    ```
    ./install-server.sh
    ```

    Consente di avere l'eseguibile in `/usr/local/bin`.

    ```
    # Rilanciare i servizi
    sudo systemctl daemon-reload
    sudo systemctl restart modbus-server.service

    # Abilitazione del servizio
    sudo systemctl enable modbus-server.service

    # Verifica dello stato del servizio
    sudo systemctl status modbus-server.service

    # Controllo degli log del servizio
    sudo journalctl -u modbus-server.service -f
    ```

2. Senza `systemd`

    Avvia il programma:

    ```
    sudo modbus-venv/bin/python3 modbus-server.py
    ```
    oppure se hai l'eseguibile

    ```
    sudo ./modbus-server
    ```

Questo avvierà sia il server Modbus TCP che il client Modbus RTU. Il client RTU si connetterà al dispositivo via seriale e inizierà la lettura/scrittura dei registri, mentre il server Modbus TCP esporrà questi dati su IP e porta configurati.

## Modbus Gui

E' un programma grafico che consente di leggere/scrivere su TCP modbus.

#### Avvio del Programma
```
python3 modbus-gui.py -c config/config_test.yaml
```
Si può passare un file di configurazione `"-c"` oppure userà un `"config/config.yaml"` di default. Nel caso non trova un file di configurazione il programma non partirà.

#### Creazione eseguibile
```
python3 -m PyInstaller --onefile --hidden-import=pymodbus --hidden-import=pyyaml --hidden-import=PyQt5 modbus-gui.py
```

## Modbus RTU-Simulator

E' un simulatore RTU modbus che utilizza una seriale virtuale.

Serve prima avviare la seriale virtuale e poi si può avviare il simulatore.

#### Seriale Virtuale
```
socat -d -d pty,raw,echo=0 pty,raw,echo=0
```

###### Esempio
```
user@pc:~/Projects/modbus/modbus-python$ socat -d -d pty,raw,echo=0 pty,raw,echo=0
2025/12/26 08:34:58 socat[5184] N PTY is /dev/pts/2
2025/12/26 08:34:58 socat[5184] N PTY is /dev/pts/3
2025/12/26 08:34:58 socat[5184] N starting data transfer loop with FDs [5,5] and [7,7]
```

Il comando di "socat" apre 2 porte seriali virtuali. Le porte possono variare ogni volta che si lancia il comando. In questo caso sono state aperte `"/dev/pts/2"`che verrà usata per il master (modbus-server) e `"/dev/pts/3"` che verrà usata per lo slave (modbus-rtu-simulator).

#### Esecuzione
```
python3 modbus-rtu-simulator.py
```

Il simulatore ha bisogno di `"config/registers.yaml"` per essere configurato come un dispositivo RTU modbus.

Cambiare `"SERIALPORT"` la porta virtuale che è stata aperta con `socat`.