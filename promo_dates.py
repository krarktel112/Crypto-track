import argparse
from datetime import datetime, timedelta
import json
import os
import time
import requests

try:
  from coinbase.rest import RESTClient
except ImportError:
  RESTClient = None

# Fleet & Promo Config
FLEET_DAILY_SATS = 440.17
PROMO_DAILY_SATS = 9.974535307
SCREEN_WIDTH = 40

# Match cb_monitor credentials & shared JSON files
API_KEY_NAME = os.environ.get(
    "COINBASE_API_KEY_NAME", "your_api_key_name_here"
)
API_SECRET_KEY = os.environ.get(
    "COINBASE_API_SECRET", "your_api_secret_key_here"
)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "portfolio_state.json")
WALLET_FILE = os.path.join(BASE_DIR, "wallet_balances.json")
PROMO_LOG_FILE = os.path.join(BASE_DIR, "promo_purchases.json")
CB_REFRESH_SECONDS = 60

SPEED_WALLET_SATS = 0
PENDING_APPS = {
    "btc_cloud_mining": {"balance": 0, "fee": 5},
}

SATS_PER_BTC = 100_000_000
FALLBACK_BTC_PRICE = 60240.68

client = None
if (
    RESTClient is not None
    and API_KEY_NAME
    and "your_api_key" not in API_KEY_NAME
):
  try:
    client = RESTClient(api_key=API_KEY_NAME, api_secret=API_SECRET_KEY)
  except Exception:
    client = None

_last_cb_fetch_ts = 0.0
_cached_cb_sats = 0
_cached_cb_status = "Init"


def load_promo_log() -> list[dict]:
  """Loads promo purchases sorted chronologically by acquisition date."""
  for path in (PROMO_LOG_FILE, "promo_purchases.json"):
    if os.path.exists(path):
      try:
        with open(path, "r", encoding="utf-8") as f:
          data = json.load(f)
        purchases = data.get("purchases", []) if isinstance(data, dict) else data
        if isinstance(purchases, list):
          return sorted(
              purchases,
              key=lambda x: (str(x.get("date", "")), int(x.get("seq", 0))),
          )
      except Exception:
        pass
  return []


def save_promo_log(purchases: list[dict]) -> None:
  """Saves promo purchases in sequence to promo_purchases.json."""
  ordered = sorted(
      purchases,
      key=lambda x: (str(x.get("date", "")), int(x.get("seq", 0))),
  )
  for idx, entry in enumerate(ordered, start=1):
    entry["seq"] = idx
  with open(PROMO_LOG_FILE, "w", encoding="utf-8") as f:
    json.dump({"purchases": ordered}, f, indent=2)


def add_promo_purchase(
    date_str: str,
    count: int = 1,
    note: str = "",
    duration_days: int | None = None,
) -> list[dict]:
  """Appends one or more promo purchases for a given YYYY-MM-DD date."""
  datetime.strptime(date_str, "%Y-%m-%d")
  purchases = load_promo_log()
  next_seq = (max((int(p.get("seq", 0)) for p in purchases), default=0)) + 1
  for i in range(max(1, count)):
    purchases.append({
        "seq": next_seq + i,
        "date": date_str,
        "sats_per_day": PROMO_DAILY_SATS,
        "duration_days": duration_days,
        "note": note,
    })
  save_promo_log(purchases)
  return load_promo_log()


def get_active_promo_stats(
    purchases: list[dict], as_of: datetime | None = None
) -> tuple[int, float]:
  """Returns (active_promo_count, total_bonus_sats_per_day) as of `as_of`."""
  ref = (as_of or datetime.now()).date()
  active_count = 0
  bonus_rate = 0.0

  for p in purchases:
    try:
      acq_date = datetime.strptime(str(p.get("date", "")), "%Y-%m-%d").date()
    except ValueError:
      continue
    if acq_date > ref:
      continue
    duration = p.get("duration_days")
    if duration is not None:
      expires_on = acq_date + timedelta(days=int(duration))
      if ref >= expires_on:
        continue
    rate = float(p.get("sats_per_day", PROMO_DAILY_SATS))
    active_count += 1
    bonus_rate += rate

  return active_count, bonus_rate


def get_live_btc_price() -> tuple[float, str]:
  """Fetches live BTC-USD spot price via Coinbase SDK with public API fallback."""
  if client is not None:
    try:
      product = client.get_product(product_id="BTC-USD")
      if hasattr(product, "price") and float(product.price) > 0:
        return float(product.price), "CB SDK"
      if isinstance(product, dict) and float(product.get("price", 0)) > 0:
        return float(product["price"]), "CB SDK"
    except Exception:
      pass

  try:
    resp = requests.get(
        "https://api.coinbase.com/v2/prices/BTC-USD/spot",
        timeout=10,
    )
    resp.raise_for_status()
    price = float(resp.json()["data"]["amount"])
    return price, "CB Live"
  except Exception:
    return FALLBACK_BTC_PRICE, "Fallback"


def print_promo_dates_list(
    purchases: list[dict],
    btc_price: float,
    price_source: str,
    max_rows: int = 18,
) -> None:
  """Prints a compact S25-fit list of promo dates and running daily total."""
  now = datetime.now()
  active_count, bonus_rate = get_active_promo_stats(purchases, as_of=now)
  total_rate = FLEET_DAILY_SATS + bonus_rate

  print("=" * SCREEN_WIDTH)
  print("PROMO DATES")
  print("=" * SCREEN_WIDTH)
  print(f"BTC: ${btc_price:,.0f} ({price_source})")
  print(f"Active: {active_count}/{len(purchases)} | +{bonus_rate:.2f}/d")
  print(f"Total:  {total_rate:.2f} sats/day")
  print("-" * SCREEN_WIDTH)

  if not purchases:
    print("No promo dates logged yet.")
    print("=" * SCREEN_WIDTH)
    return

  running = FLEET_DAILY_SATS
  entries = []
  for idx, p in enumerate(purchases, start=1):
    dt_str = str(p.get("date", ""))
    rate = float(p.get("sats_per_day", PROMO_DAILY_SATS))
    running += rate
    entries.append((idx, dt_str, running))

  hidden = max(0, len(entries) - max_rows)
  if hidden:
    print(f"... {hidden} earlier dates ...")

  for idx, dt_str, running in entries[-max_rows:]:
    print(f"#{idx:<2} {dt_str:<10} -> {running:>7.2f}/d")
  print("=" * SCREEN_WIDTH)


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="List sequential promo dates.")
  parser.add_argument(
      "--add",
      metavar="YYYY-MM-DD",
      help="Log a promo purchase acquired on this date.",
  )
  parser.add_argument(
      "-n",
      "--count",
      type=int,
      default=1,
      help="Number of promos purchased on --add date (default: 1).",
  )
  parser.add_argument(
      "--duration",
      type=int,
      default=None,
      help="Optional contract duration in days (omit for permanent).",
  )
  parser.add_argument(
      "--note",
      default="",
      help="Optional note for the logged promo.",
  )
  parser.add_argument(
      "--remove",
      type=int,
      metavar="SEQ",
      help="Remove a logged promo by sequence number.",
  )
  parser.add_argument(
      "--rows",
      type=int,
      default=18,
      help="Max date lines to display on S25 screen (default: 18).",
  )
  parser.add_argument(
      "--once",
      action="store_true",
      help="Print once and exit.",
  )
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()

  if args.add:
    add_promo_purchase(
        args.add,
        count=args.count,
        note=args.note,
        duration_days=args.duration,
    )

  if args.remove is not None:
    remaining = [
        p for p in load_promo_log() if int(p.get("seq", -1)) != args.remove
    ]
    save_promo_log(remaining)

  while True:
    try:
      purchases = load_promo_log()
      btc_price, price_source = get_live_btc_price()
      print_promo_dates_list(
          purchases, btc_price, price_source, max_rows=args.rows
      )
      if args.once:
        break
      time.sleep(30)
      os.system("clear")
    except Exception as exc:
      print(f"restarting ({type(exc).__name__})")
      if args.once:
        break
      time.sleep(30)
      os.system("clear")
