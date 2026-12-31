import calendar
from datetime import datetime, timedelta
import json
import math
import os
import time
import requests

try:
  from coinbase.rest import RESTClient
except ImportError:
  RESTClient = None

# Monthly Expenses (USD)
EXPENSES = {
    "Rent": 863,
    "Utilities": 36.76,
    "Electric": 133.00,
    "Food": 121.08,
    "Personal / A": 80.00,
    "Netflix": 17.99,
    "Adderall": 15.00,
    "Zyprexa": 10.85,
    "Crunchyroll": 9.99,
    "HiDive": 6.99,
    "Insurance": 6.50,
    "Celexa": 2.47,
    "Promo": 2.13,
}

# Fleet & March 2027 Cash Ramp Config
FLEET_DAILY_SATS = 440.17
MARCH_RAMP_START = datetime(2027, 3, 1)
MARCH_MONTHLY_SATS_BOOST = 419.00  # 25 CloudMineX (+9.97/d) + 25 Zoxni (+6.79/d)

# Screen width tuned for Samsung Galaxy S25 (Termux portrait)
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
CB_REFRESH_SECONDS = 60

SPEED_WALLET_SATS = 0
PENDING_APPS = {
    "btc_cloud_mining": {"balance": 0, "fee": 5},
}

SATS_PER_BTC = 100_000_000
FALLBACK_BTC_PRICE = 49049.64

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


def usd_to_sats(usd_amount: float, btc_price: float) -> int:
  if btc_price <= 0:
    return 0
  return round((usd_amount / btc_price) * SATS_PER_BTC)


def get_current_stack_sats(
    coinbase_sats: int,
    speed_wallet_sats: int = SPEED_WALLET_SATS,
    pending_apps: dict[str, dict[str, int]] | None = None,
) -> int:
  """Computes total net sats currently held across CB, Speed Wallet, and apps."""
  pending_apps = pending_apps if pending_apps is not None else PENDING_APPS
  net_pending = 0
  for info in pending_apps.values():
    bal = int(info.get("balance", 0))
    fee = int(info.get("fee", 0))
    net_pending += max(0, bal - fee)
  return coinbase_sats + speed_wallet_sats + net_pending


def days_to_reach_sats(
    target_sats: int,
    current_sats: int,
    daily_rate_sats: float,
    now: datetime | None = None,
    include_march_ramp: bool = False,
) -> float:
  """Calculates days from `now` to accumulate `target_sats` from `current_sats`."""
  if target_sats <= current_sats:
    return 0.0
  if daily_rate_sats <= 0:
    return float("inf")

  start_dt = now or datetime.now()
  remaining = target_sats - current_sats

  if not include_march_ramp:
    return remaining / daily_rate_sats

  max_days = 3650
  acc = 0.0
  current_rate = daily_rate_sats
  for day_idx in range(1, max_days + 1):
    sim_dt = start_dt + timedelta(days=day_idx)
    if sim_dt >= MARCH_RAMP_START:
      days_since_march = (sim_dt - MARCH_RAMP_START).days
      if days_since_march > 0 and days_since_march % 30 == 0:
        current_rate += MARCH_MONTHLY_SATS_BOOST
    acc += current_rate
    if acc >= remaining:
      return float(day_idx)

  return float(max_days)


def get_monthly_earned_sats(
    days_in_month: int,
    daily_rate_sats: float,
    now: datetime,
    include_march_ramp: bool = False,
) -> float:
  """Computes total sats earned over `days_in_month` days starting from `now`."""
  if not include_march_ramp:
    return daily_rate_sats * days_in_month

  total = 0.0
  current_rate = daily_rate_sats
  for day_idx in range(1, days_in_month + 1):
    sim_dt = now + timedelta(days=day_idx)
    if sim_dt >= MARCH_RAMP_START:
      days_since_march = (sim_dt - MARCH_RAMP_START).days
      if days_since_march > 0 and days_since_march % 30 == 0:
        current_rate += MARCH_MONTHLY_SATS_BOOST
    total += current_rate
  return total


def get_combined_covered_items(
    expenses: dict[str, float],
    btc_price: float,
    available_sats: float,
) -> tuple[set[str], float]:
  """Selects the largest set of expenses (cheapest first) covered combined."""
  covered: set[str] = set()
  used_sats = 0.0
  covered_usd = 0.0

  for name, cost in sorted(expenses.items(), key=lambda x: x[1]):
    item_sats = usd_to_sats(cost, btc_price)
    if used_sats + item_sats <= available_sats:
      covered.add(name)
      used_sats += item_sats
      covered_usd += cost

  return covered, covered_usd


def format_eta_short(days_needed: float, now: datetime | None = None) -> str:
  if math.isinf(days_needed):
    return "Never"
  if days_needed <= 0:
    return "NOW"
  eta_dt = (now or datetime.now()) + timedelta(days=days_needed)
  return eta_dt.strftime("%m/%d/%y")


def print_row(
    name: str,
    usd_val: float,
    d_needed: float,
    now: datetime,
    is_marked: bool = False,
) -> None:
  """Formats a single row within 40 chars with '*' if in the combined set."""
  marker = "*" if is_marked else " "
  short_name = name[:12]
  eta_str = format_eta_short(d_needed, now=now)
  days_str = (
      "0.0d"
      if d_needed <= 0
      else f"{d_needed:,.0f}d"
      if d_needed >= 100
      else f"{d_needed:.1f}d"
  )
  print(f"{marker}{short_name:<12} ${usd_val:>6.2f} {eta_str:>8} {days_str:>7}")


def print_expense_milestone_dates(
    btc_price: float | None = None,
    price_source: str | None = None,
    current_sats: int = 0,
    daily_rate_sats: float = FLEET_DAILY_SATS,
    include_march_ramp: bool = False,
) -> None:
  now = datetime.now()
  days_in_month = calendar.monthrange(now.year, now.month)[1]
  current_day = now.day
  days_remaining = days_in_month - current_day

  if btc_price is None or price_source is None:
    btc_price, price_source = get_live_btc_price()

  total_monthly_usd = sum(EXPENSES.values())
  daily_usd_needed = total_monthly_usd / days_in_month
  mtd_usd_target = daily_usd_needed * current_day

  monthly_earned_sats = get_monthly_earned_sats(
      days_in_month, daily_rate_sats, now, include_march_ramp
  )
  monthly_capacity_sats = current_sats + monthly_earned_sats
  covered_items, covered_usd = get_combined_covered_items(
      EXPENSES, btc_price, monthly_capacity_sats
  )

  mode_label = "MAR RAMP" if include_march_ramp else "FLEET ONLY"

  print("=" * SCREEN_WIDTH)
  print(f" EXPENSE MILESTONES ({now.strftime('%b %Y').upper()})")
  print("=" * SCREEN_WIDTH)
  print(f"BTC:   ${btc_price:,.2f} ({price_source})")
  print(f"Rate:  {daily_rate_sats:,.2f}/d ({mode_label})")
  print(f"Stack: {current_sats:,} sats")
  print(f"Month: Day {current_day}/{days_in_month} ({days_remaining}d left)")
  print("-" * SCREEN_WIDTH)
  print(f" {'ITEM':<12} {'USD':>7} {'ETA':>8} {'DAYS':>7}")
  print("-" * SCREEN_WIDTH)

  for name, cost in sorted(EXPENSES.items(), key=lambda x: x[1], reverse=True):
    item_sats = usd_to_sats(cost, btc_price)
    d_needed = days_to_reach_sats(
        item_sats,
        current_sats=current_sats,
        daily_rate_sats=daily_rate_sats,
        now=now,
        include_march_ramp=include_march_ramp,
    )
    print_row(
        name,
        cost,
        d_needed,
        now,
        is_marked=(name in covered_items),
    )

  print("-" * SCREEN_WIDTH)
  summary_targets = [
      (f"Day {current_day} Tgt", mtd_usd_target),
      ("Daily Goal", daily_usd_needed),
      ("Month Total", total_monthly_usd),
  ]
  for label, usd_val in summary_targets:
    target_sats = usd_to_sats(usd_val, btc_price)
    d_needed = days_to_reach_sats(
        target_sats,
        current_sats=current_sats,
        daily_rate_sats=daily_rate_sats,
        now=now,
        include_march_ramp=include_march_ramp,
    )
    print_row(label, usd_val, d_needed, now, is_marked=False)

  print("-" * SCREEN_WIDTH)
  print(
      f"* = Combined in {days_in_month}d: "
      f"{len(covered_items)} items (${covered_usd:.2f})"
  )
  print("=" * SCREEN_WIDTH)


if __name__ == "__main__":
  while True:
    try:
      btc_price, price_source = get_live_btc_price()
      cb_sats, _ = get_coinbase_btc_sats()
      sw_sats, apps_bal = load_wallet_balances()
      total_sats = get_current_stack_sats(cb_sats, sw_sats, apps_bal)

      print_expense_milestone_dates(
          btc_price=btc_price,
          price_source=price_source,
          current_sats=total_sats,
          daily_rate_sats=FLEET_DAILY_SATS,
          include_march_ramp=False,
      )
      time.sleep(30)
      os.system("clear")
    except Exception as exc:
      print(f"restarting ({type(exc).__name__})")
      time.sleep(30)
      os.system("clear")
