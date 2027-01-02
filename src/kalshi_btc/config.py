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

# The live paper buy uses the scored high-chance rule with the highest win
# rate, then the most profit. BTC must be on that side of the target.
# SAFE_CHANCE is the floor used when a scan does not name a stricter rule.
# The old band and the cheap-side price test stay available for review
# and for the reverse mode.
MIN_PROB = 0.55
MAX_PROB = 0.69
EDGE_MARGIN = 0.05
SAFE_CHANCE = 0.80
SAFE_EARLY_CHANCE = 0.95
# No rule pays more than this. Above it, a win returns only pennies while a
# loss still costs the whole buy-in.
MAX_BUY_ASK = 0.95
SAFE_MAX_MINUTES_LEFT = 8.0
# Candidate only. Early in the window the same 5% edge is less settled, so
# this larger margin is scored on later trades before it can go live.
EARLY_MINUTES_LEFT = 10.0
EARLY_EDGE_MARGIN = 0.08
MAX_SPREAD = 0.04
# A $5 buy can lose almost $5. The daily stop has to sit above two of those
# losses, or the desk would halt before the $3 losing-streak size can trade.
PAPER_DAILY_LOSS = 20.00

# Retrain after windows settle. The live bot keeps the baseline formula until
# the trained model beats it on later windows that were not used to fit it.
MIN_TRAIN_WINDOWS = 24
# Eight windows let luck switch the model on and off several times a day.
TRAIN_HOLDOUT_WINDOWS = 100
# Refit this often inside the holdout test, to keep retraining quick.
TRAIN_REFIT_EVERY = 10

# Do not open a paper trade in the first or last part of the window.
# The opening strike can post a little late, and the last minute is the
# settlement average, which this starter model does not handle.
MIN_MINUTES_LEFT = 1.5
MAX_MINUTES_LEFT = 14.0

# Paper buys spend this many dollars, including the fee, filled at the ask.
PAPER_BUY_IN = 5.00
PAPER_STREAK_BUY_IN = 3.00
PAPER_STREAK_LOSSES = 2
# Fee helper default. Live paper buys pass the sized contract count.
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
