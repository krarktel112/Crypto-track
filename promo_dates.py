import argparse
from datetime import datetime, timedelta
import json
import math
import os
import shutil
import time
import requests

try:
  from coinbase.rest import RESTClient
except ImportError:
  RESTClient = None

# Next Package Tracker Config ($1.99 promo + 7% tax = $2.13)
NEXT_PACKAGE_USD = 2.13
SPREAD_BUFFER = 0.08
FLEET_DAILY_SATS = 440.17
PROMO_DAILY_SATS = 9.974535307
APP_CAP_SATS = 2500
DEFAULT_WIDTH = 40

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

# Default fallback values if wallet_balances.json is missing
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


def get_term_size() -> tuple[int, int]:
  size = shutil.get_terminal_size(fallback=(DEFAULT_WIDTH, 44))
  width = max(34, min(size.columns, 46))
  lines = max(24, size.lines)
  return width, lines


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


def load_wallet_balances() -> tuple[int, dict[str, dict[str, int]]]:
  """Reads Speed Wallet and pending app balances from wallet_balances.json."""
  for path in (WALLET_FILE, "wallet_balances.json"):
    if os.path.exists(path):
      try:
        with open(path, "r", encoding="utf-8") as f:
          data = json.load(f)
        sw = int(data.get("speed_wallet_sats", SPEED_WALLET_SATS))
        apps = data.get("pending_apps", PENDING_APPS)
        return sw, apps
      except Exception:
        pass
  return SPEED_WALLET_SATS, PENDING_APPS


def load_btc_from_portfolio_state() -> int:
  """Reads BTC balance from cb_monitor's portfolio_state.json as fallback."""
  for path in (STATE_FILE, "portfolio_state.json"):
    if os.path.exists(path):
      try:
        with open(path, "r", encoding="utf-8") as f:
          data = json.load(f)
        if (
            "assets" in data
            and isinstance(data["assets"], dict)
            and "BTC" in data["assets"]
        ):
          btc_val = float(data["assets"]["BTC"].get("balance", 0.0))
          return round(btc_val * SATS_PER_BTC)
        if (
            "BTC" in data
            and isinstance(data["BTC"], dict)
            and "balance" in data["BTC"]
        ):
          btc_val = float(data["BTC"].get("balance", 0.0))
          return round(btc_val * SATS_PER_BTC)
      except Exception:
        pass
  return 0


def get_coinbase_btc_sats(force: bool = False) -> tuple[int, str]:
  """Fetches available + held BTC in sats using cb_monitor's exact SDK pattern."""
  global _last_cb_fetch_ts, _cached_cb_sats, _cached_cb_status

  now_ts = time.time()
  if (
      not force
      and _last_cb_fetch_ts > 0
      and (now_ts - _last_cb_fetch_ts) < CB_REFRESH_SECONDS
  ):
    return _cached_cb_sats, _cached_cb_status

  fallback_sats = load_btc_from_portfolio_state()

  if client is None:
    _last_cb_fetch_ts = now_ts
    _cached_cb_sats = fallback_sats
    _cached_cb_status = "State JSON" if fallback_sats > 0 else "No Key/SDK"
    return _cached_cb_sats, _cached_cb_status

  try:
    response = client.get_accounts(limit=250)
    data = (
        response.to_dict()
        if hasattr(response, "to_dict")
        else (response if isinstance(response, dict) else {})
    )
    accounts = data.get("accounts", [])

    liquid_btc = 0.0
    for acc in accounts:
      if str(acc.get("currency", "")).upper().strip() == "BTC":
        try:
          available = float(acc.get("available_balance", {}).get("value", "0"))
          held = float(acc.get("hold", {}).get("value", "0"))
          liquid_btc += available + held
        except Exception:
          pass

    cb_sats = round(liquid_btc * SATS_PER_BTC)
    _last_cb_fetch_ts = now_ts
    _cached_cb_sats = cb_sats
    _cached_cb_status = "CB Live"
    return cb_sats, "CB Live"

  except Exception as exc:
    _last_cb_fetch_ts = now_ts
    _cached_cb_sats = fallback_sats
    _cached_cb_status = (
        f"JSON({type(exc).__name__[:8]})"
        if fallback_sats > 0
        else f"Err:{type(exc).__name__[:10]}"
    )
    return _cached_cb_sats, _cached_cb_status


def get_live_btc_price() -> tuple[float, str]:
  """Fetches live BTC-USD spot price via Coinbase SDK with public API fallback."""
  if client is not None:
    try:
      product = client.get_product(product_id="BTC-USD")
      if hasattr(product, "price") and float(product.price) > 0:
        return float(product.price), "Coinbase SDK"
      if isinstance(product, dict) and float(product.get("price", 0)) > 0:
        return float(product["price"]), "Coinbase SDK"
    except Exception:
      pass

  try:
    resp = requests.get(
        "https://api.coinbase.com/v2/prices/BTC-USD/spot",
        timeout=10,
    )
    resp.raise_for_status()
    price = float(resp.json()["data"]["amount"])
    return price, "Coinbase Live"
  except Exception:
    return FALLBACK_BTC_PRICE, "Fallback Reference"


def project_future_promo_dates(
    now: datetime,
    btc_price: float,
    total_net_sats: int,
    base_daily_rate: float,
    logged_count: int,
    package_usd: float,
    spread_buffer: float,
    count: int,
) -> list[tuple[int, datetime, float, float]]:
  """Projects dates for the next `count` promos after current stack/rate."""
  sats_per_usd = SATS_PER_BTC / btc_price if btc_price > 0 else 0
  cost_per_promo = math.ceil(package_usd * sats_per_usd * (1 + spread_buffer))
  if cost_per_promo <= 0:
    return []

  # First promo uses current stack; subsequent promos assume net stack resets
  # after spending `cost_per_promo` on each purchase.
  simulated_stack = float(total_net_sats)
  sim_date = now
  current_rate = base_daily_rate
  projections: list[tuple[int, datetime, float, float]] = []

  for step in range(1, count + 1):
    need = max(0.0, cost_per_promo - simulated_stack)
    days_needed = (need / current_rate) if current_rate > 0 else 9999.0
    eta = sim_date + timedelta(days=days_needed)
    current_rate += PROMO_DAILY_SATS
    projections.append((logged_count + step, eta, days_needed, current_rate))
    sim_date = eta
    simulated_stack = 0.0

  return projections


def render_dashboard(
    btc_price: float,
    coinbase_sats: int,
    cb_status: str,
    speed_wallet_sats: int,
    pending_apps: dict[str, dict[str, int]],
    purchases: list[dict],
    future_count: int = 12,
) -> None:
  width, term_lines = get_term_size()
  now = datetime.now()

  net_pending = 0
  alerts = []
  for app_name, info in pending_apps.items():
    bal = int(info.get("balance", 0))
    fee = int(info.get("fee", 0))
    net_pending += max(0, bal - fee)
    if bal >= APP_CAP_SATS * 0.85:
      alerts.append(f"{app_name}: {bal}/{APP_CAP_SATS} near cap!")
    elif fee > 0 and bal > 0 and (fee / bal) > 0.01:
      alerts.append(f"{app_name}: {bal} ({fee}s fee = {fee/bal*100:.1f}%)")

  total_net_sats = coinbase_sats + speed_wallet_sats + net_pending
  active_promos, bonus_rate = get_active_promo_stats(purchases, as_of=now)
  daily_rate_sats = FLEET_DAILY_SATS + bonus_rate

  sats_per_usd = SATS_PER_BTC / btc_price if btc_price > 0 else 0
  target_spot = math.ceil(NEXT_PACKAGE_USD * sats_per_usd)
  target_buf = math.ceil(target_spot * (1 + SPREAD_BUFFER))

  need_spot = max(0, target_spot - total_net_sats)
  need_buf = max(0, target_buf - total_net_sats)

  days_spot = need_spot / daily_rate_sats if daily_rate_sats > 0 else 0.0
  days_buf = need_buf / daily_rate_sats if daily_rate_sats > 0 else 0.0

  eta_spot = now + timedelta(days=days_spot)
  eta_buf = now + timedelta(days=days_buf)

  pct = min(100.0, (total_net_sats / target_spot) * 100) if target_spot else 0.0
  bar_len = max(12, width - 20)
  filled = int(round(bar_len * (pct / 100)))
  bar = "#" * filled + "-" * (bar_len - filled)

  lines: list[str] = []
  lines.append("=" * width)
  lines.append(f"  NEXT PACKAGE (${NEXT_PACKAGE_USD:.2f} W/ TAX)")
  lines.append("=" * width)
  lines.append(f"BTC Spot:   ${btc_price:,.2f}")
  lines.append(
      f"Fleet Rate: {daily_rate_sats:.2f}/d"
      f" (base {FLEET_DAILY_SATS:.2f} +{bonus_rate:.2f})"
  )
  lines.append(f"Promos:     {active_promos} active / {len(purchases)} logged")
  lines.append(f"Coinbase:   {coinbase_sats:,} sats ({cb_status[:12]})")
  lines.append(
      f"Net Stack:  {total_net_sats:,} sats"
      f" (SW:{speed_wallet_sats:,} P:{net_pending:,})"
  )
  lines.append(f"Progress:   [{bar}] {pct:5.1f}%")
  lines.append("-" * width)
  lines.append(f"Spot Goal:  {target_spot:,} sats")
  lines.append(f"Remaining:  {need_spot:,} sats (~{days_spot:.1f}d)")
  lines.append(f"ETA Spot:   {eta_spot.strftime('%b %d %I:%M%p')}")
  lines.append("-" * width)
  lines.append(f"Buf (+{int(SPREAD_BUFFER*100)}%): {target_buf:,} sats")
  lines.append(f"Remaining:  {need_buf:,} sats (~{days_buf:.1f}d)")
  lines.append(f"ETA Buf:    {eta_buf.strftime('%b %d %I:%M%p')}")

  if alerts:
    lines.append("-" * width)
    lines.append("ALERTS:")
    for alert in alerts:
      lines.append(f"! {alert[:width - 3]}")

  lines.append("-" * width)
  lines.append("NEXT PROMO DATES (PROJECTED)")
  lines.append("-" * width)

  projections = project_future_promo_dates(
      now=now,
      btc_price=btc_price,
      total_net_sats=total_net_sats,
      base_daily_rate=daily_rate_sats,
      logged_count=len(purchases),
      package_usd=NEXT_PACKAGE_USD,
      spread_buffer=SPREAD_BUFFER,
      count=future_count,
  )

  # Reserve 2 lines for bottom border/footer so the full list fills the viewport
  reserved_bottom = 2
  avail_rows = max(4, term_lines - len(lines) - reserved_bottom)
  for seq_num, eta_dt, d_needed, new_rate in projections[:avail_rows]:
    lines.append(
        f"#{seq_num:<2} {eta_dt.strftime('%m/%d/%y')}"
        f" ({d_needed:>4.0f}d) -> {new_rate:>6.1f}/d"
    )

  lines.append("=" * width)
  print("\n".join(lines))


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(
      description="Promo tracker + projected sequential promo dates."
  )
  parser.add_argument("--add", metavar="YYYY-MM-DD", help="Log promo date.")
  parser.add_argument("-n", "--count", type=int, default=1, help="Promo count.")
  parser.add_argument("--duration", type=int, default=None, help="Days.")
  parser.add_argument("--note", default="", help="Optional note.")
  parser.add_argument("--remove", type=int, metavar="SEQ", help="Remove seq.")
  parser.add_argument(
      "--future",
      type=int,
      default=24,
      help="Max projected future promos to compute (default: 24).",
  )
  parser.add_argument("--once", action="store_true", help="Run once.")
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
      btc_price, _ = get_live_btc_price()
      cb_sats, cb_status = get_coinbase_btc_sats()
      sw_sats, apps_bal = load_wallet_balances()
      purchases = load_promo_log()

      render_dashboard(
          btc_price=btc_price,
          coinbase_sats=cb_sats,
          cb_status=cb_status,
          speed_wallet_sats=sw_sats,
          pending_apps=apps_bal,
          purchases=purchases,
          future_count=args.future,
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
