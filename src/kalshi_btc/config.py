"""Settings for the Kalshi BTC 15-minute research bot.

Nothing here places orders. Change values here instead of hunting through the code.
"""

KALSHI_BASE = "https://external-api-read.kalshi.com/trade-api/v2"
SERIES = "KXBTC15M"
COINBASE_BASE = "https://api.exchange.coinbase.com/products/BTC-USD"

DB_PATH = "btc15m.db"

# Seconds between scans. Kalshi caches public market reads for a few seconds.
POLL_SECONDS = 10

# While a paper trade is open, check the sell price this often.
HOLD_POLL_SECONDS = 2

# Buy decisions ignore the contract price. Paper P&L still subtracts the ask
# and the estimated fee, so the score can show whether ignoring price lost money.
# Buy when the model's chance for that side is inside this band.
# Above MAX_PROB, still buy when the chart or pattern agrees and BTC is
# already on that side of the target.
MIN_PROB = 0.55
MAX_PROB = 0.69

# Retrain after windows settle. The live bot keeps the baseline formula until
# the trained model beats it on later windows that were not used to fit it.
MIN_TRAIN_WINDOWS = 24
TRAIN_HOLDOUT_WINDOWS = 8

# Do not open a paper trade in the first or last part of the window.
# The opening strike can post a little late, and the last minute is the
# settlement average, which this starter model does not handle.
MIN_MINUTES_LEFT = 1.5
MAX_MINUTES_LEFT = 14.0

# Paper trading assumes 1 contract, filled at the current ask.
PAPER_CONTRACTS = 1

# Early exit for paper trades, as a percent of the buy-in price.
# Buy at 0.50 with TAKE_PROFIT_PCT 20 sells if the bid reaches 0.60.
# The same entry with STOP_LOSS_PCT 20 sells if the bid falls to 0.40.
# Set either value to None to turn that exit off and hold to settlement.
# Starting the collector asks for these percentages.
STOP_LOSS_PCT = 20.0
TAKE_PROFIT_PCT = 20.0

# After take profit is reached, keep holding and trail a floor this far
# under the highest sell price. The floor only moves up.
RISING_FLOOR = True
FLOOR_GAP = 0.10

# Kalshi taker fee: round_up(multiplier * 0.07 * contracts * price * (1 - price)).
# KXBTC15M currently lists fee_type quadratic and fee_multiplier 1.
TAKER_FEE_RATE = 0.07
FEE_MULTIPLIER = 1.0
