import os

# ---- Credentials (hardcoded as requested; env vars override if set) ----
OWNER_ID = int(os.getenv("OWNER_ID", "8978984075"))
BOT_TOKEN = os.getenv("BOT_TOKEN", "9061722989:AAH7jXBDRY9_VmCs1KL0lesF6H4X9ab8ymc")

# Log bot: a second bot that posts events/errors to the owner and to users with /access
LOG_BOT_TOKEN = os.getenv("LOG_BOT_TOKEN", "9157904616:AAH-ypBTW-CgesTWBs1D2Bn_XTOGBaKp8k8")

# ---- Behaviour ----
DEFAULT_DELAY = 0.1      # seconds between replies
MIN_DELAY = 0.0
SEND_WORKERS = 3         # parallel senders for !swipe / !attack (higher = faster, riskier)
MSG_LIMIT = 1800         # Discord allows 2000 per message; keep a real margin
BOX_LIMIT = 1200         # same, for blockquote parts (every line gains a "> " prefix)
NAME_LIMIT = 100         # Discord channel name limit
READY_TIMEOUT = 60       # seconds to wait for the gateway after a login
TG_LIMIT = 3500          # Telegram allows 4096; split below it, on line breaks

# Where state/session live. On Railway/Docker point this at a persistent volume.
DATA_DIR = os.getenv("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
os.makedirs(DATA_DIR, exist_ok=True)
STATE_FILE = os.path.join(DATA_DIR, "state.json")
ACCOUNTS_DIR = os.path.join(DATA_DIR, "accounts")
os.makedirs(ACCOUNTS_DIR, exist_ok=True)