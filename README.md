# Decentralized Landing Page — IPFS + ENS + Telegram Bot

Una landing page decentralizzata gestita tramite dominio ENS e bot Telegram.

## Architettura

```
Telegram Bot (/add /edit /remove /deploy)
      │
      ▼
products.json ──► Pinata IPFS ──► CID prodotti
      │
      ▼
index.html (template) ──► Pinata IPFS ──► CID pagina
                                              │
                                              ▼
                                    ENS contenthash record
                                    (mystore.eth → ipfs://CID)
```

## Setup rapido

### 1. Clona e installa dipendenze

```bash
git clone <repo>
cd <repo>
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configura `.env`

```bash
cp .env.example .env
# Compila tutte le variabili in .env
```

Variabili principali:

| Variabile | Descrizione |
|-----------|-------------|
| `TELEGRAM_BOT_TOKEN` | Token del bot (da @BotFather) |
| `ADMIN_TELEGRAM_IDS` | ID Telegram degli admin (separati da virgola) |
| `PINATA_JWT` | JWT Pinata per upload su IPFS |
| `ENS_DOMAIN` | Dominio ENS (es. `mystore.eth`) |
| `ETH_RPC_URL` | RPC Ethereum (Infura/Alchemy) |
| `ETH_PRIVATE_KEY` | Chiave privata wallet ENS controller |
| `SITE_NAME` | Nome del sito |

### 3. Avvia il bot

```bash
python bot.py
```

### 4. Primo deploy

Su Telegram, invia al tuo bot:
```
/deploy
```

Il bot:
1. Carica `products.json` su IPFS via Pinata
2. Renderizza e carica `index.html` su IPFS
3. Aggiorna il record `contenthash` del tuo ENS
4. Risponde con i CID e l'URL IPFS

### 5. (Opzionale) Deploy contratto on-chain

```bash
pip install py-solc-x
python scripts/deploy_contract.py
```

## Comandi bot

| Comando | Descrizione |
|---------|-------------|
| `/start` | Messaggio di benvenuto |
| `/list` | Elenca tutti i prodotti |
| `/add` | Wizard interattivo per aggiungere un prodotto |
| `/edit <id>` | Modifica un campo di un prodotto |
| `/remove <id>` | Rimuovi un prodotto |
| `/deploy` | Pubblica le modifiche su IPFS e aggiorna ENS |
| `/status` | Mostra CID attuali e stato ENS |

## Flusso di aggiornamento prodotti

```
Admin su Telegram
    │
    ├─ /add        → wizard interattivo
    ├─ /edit <id>  → sceglie campo e nuovo valore
    └─ /remove <id>
              │
              ▼
    products.json aggiornato localmente
              │
    /deploy   ▼
    ┌─────────────────────────────────────┐
    │ 1. Pin products.json → IPFS CID     │
    │ 2. Render HTML con CID embedded     │
    │ 3. Pin index.html → IPFS CID        │
    │ 4. ENS setContenthash(page CID)     │
    └─────────────────────────────────────┘
              │
              ▼
    mystore.eth → ipfs://<nuovo CID>
```

## Prerequisiti ENS

1. Possiedi il dominio `mystore.eth` su [app.ens.domains](https://app.ens.domains)
2. Il wallet in `ETH_PRIVATE_KEY` deve essere il **controller** del nome
3. Il resolver deve essere il Public Resolver di ENS (predefinito)

## Contratto `ProductManager.sol`

Contratto opzionale per tenere traccia dei prodotti anche on-chain.
Emette eventi `ProductAdded`, `ProductUpdated`, `ProductRemoved` e `ContentHashUpdated`.

Deploy:
```bash
python scripts/deploy_contract.py
```

## Stack tecnologico

- **Frontend**: HTML/CSS/JS puro (zero dipendenze)
- **Storage**: IPFS tramite [Pinata](https://pinata.cloud)
- **Dominio**: ENS (Ethereum Name Service)
- **Bot**: python-telegram-bot v21
- **Web3**: web3.py v6
- **Contratto**: Solidity 0.8.20
