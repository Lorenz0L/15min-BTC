"""Settings for the Kalshi BTC 15-minute research bot.

Nothing here places orders. Change values here instead of hunting through the code.
"""

KALSHI_BASE = "https://external-api-read.kalshi.com/trade-api/v2"
SERIES = "KXBTC15M"
COINBASE_BASE = "https://api.exchange.coinbase.com/products/BTC-USD"

DB_PATH = "btc15m.db"

# Seconds between scans. Kalshi caches public market reads for a few seconds.
POLL_SECONDS = 20

# Require the model to beat the ask by this much after the estimated taker fee.
MIN_EDGE = 0.05

# Do not open a paper trade in the first or last part of the window.
# The opening strike can post a little late, and the last minute is the
# settlement average, which this starter model does not handle.
MIN_MINUTES_LEFT = 1.5
MAX_MINUTES_LEFT = 14.0

# Paper trading assumes 1 contract, filled at the current ask.
PAPER_CONTRACTS = 1

# Kalshi taker fee: round_up(multiplier * 0.07 * contracts * price * (1 - price)).
# KXBTC15M currently lists fee_type quadratic and fee_multiplier 1.
TAKER_FEE_RATE = 0.07
FEE_MULTIPLIER = 1.0
