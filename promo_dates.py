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

# GitHub Background Sync Config
GITHUB_STATE_URL = os.environ.get(
    "FLEET_STATE_GITHUB_URL",
    "https://raw.githubusercontent.com/<YOUR_USER>/<YOUR_REPO>/main/fleet_state.json",
)
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_REFRESH_SECONDS = 300

# Next Package Tracker Config ($1.99 promo + 7% tax = $2.13)
NEXT_PACKAGE_USD = 2.13
SPREAD_BUFFER = 0.08
APP_CAP_SATS = 2500.0
DEFAULT_WIDTH = 40
DEFAULT_HEIGHT = 48

# Sheet20 Fleet Overview Defaults (with Lunahash at $2.13 / 0.374 TH/s)
DEFAULT_FLEET_STATE = {
    "cap_sats_per_day": APP_CAP_SATS,
    "apps": {
        "cloudminex": {
            "label": "CloudMineX-Mining",
            "base_th": 8.228,
            "base_sats_day": 219.44,
            "sats_per_th_day": 26.67,
            "min_usd": 2.13,
            "th_per_purchase": 0.374,
            "sats_per_purchase": 9.974535307,
            "cooldown_hours": 24,
            "priority_tier": 1,
        },
        "lunahash": {
            "label": "Lunahash",
            "base_th": 0.187,
            "base_sats_day": 8.13,
            "sats_per_th_day": 43.48,
            "min_usd": 2.13,
            "th_per_purchase": 0.374,
            "sats_per_purchase": 16.26152,
            "cooldown_hours": 24,
            "priority_tier": 1,
        },
        "zoxni": {
            "label": "zoxni",
            "base_th": 3.57,
            "base_sats_day": 71.28,
            "sats_per_th_day": 19.97,
            "min_usd": 2.13,
            "th_per_purchase": 0.34,
            "sats_per_purchase": 6.7881,
            "cooldown_hours": 24,
            "priority_tier": 1,
        },
        "vtrx": {
            "label": "vtrx",
            "base_th": 2.89,
            "base_sats_day": 53.97,
            "sats_per_th_day": 18.67,
            "min_usd": 2.13,
            "th_per_purchase": 0.34,
            "sats_per_purchase": 6.3492,
            "cooldown_hours": 24,
            "priority_tier": 1,
        },
        "btc_cloud_mining": {
            "label": "btc cloud mining",
            "base_th": 0.7429,
            "base_sats_day": 37.14,
            "sats_per_th_day": 50.0,
            "min_usd": 9.99,
            "th_per_purchase": 0.2,
            "sats_per_purchase": 200.0,
            "cooldown_hours": 0,
            "priority_tier": 2,
        },
        "blockmining": {
            "label": "blockmining",
            "base_th": 1.4,
            "base_sats_day": 28.67,
            "sats_per_th_day": 20.48,
            "min_usd": 2.13,
            "th_per_purchase": 0.0,
            "sats_per_purchase": 0.0,
            "cooldown_hours": 24,
            "priority_tier": 3,
        },
        "bitcoin_ocean": {
            "label": "Bitcoin Ocean",
            "base_th": 3.75,
            "base_sats_day": 14.74,
            "sats_per_th_day": 3.93,
            "min_usd": 2.13,
            "th_per_purchase": 0.0,
            "sats_per_purchase": 0.0,
            "cooldown_hours": 24,
            "priority_tier": 3,
        },
        "bitcoin_turbo": {
            "label": "Bitcoin Turbo Mining",
            "base_th": 3.33,
            "base_sats_day": 6.81,
            "sats_per_th_day": 2.04,
            "min_usd": 2.13,
            "th_per_purchase": 0.0,
            "sats_per_purchase": 0.0,
            "cooldown_hours": 24,
            "priority_tier": 3,
        },
    },
    "purchases": [],
}

# Coinbase credentials & shared local JSON files
API_KEY_NAME = os.environ.get(
    "COINBASE_API_KEY_NAME", "your_api_key_name_here"
)
API_SECRET_KEY = os.environ.get(
    "COINBASE_API_SECRET", "your_api_secret_key_here"
)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "portfolio_state.json")
WALLET_FILE = os.path.join(BASE_DIR, "wallet_balances.json")
FLEET_CACHE_FILE = os.path.join(BASE_DIR, "fleet_state.json")
CB_REFRESH_SECONDS = 60

SPEED_WALLET_SATS = 0
PENDING_APPS = {
    "btc_cloud_mining": {"balance": 0, "fee": 5},
}

SATS_PER_BTC = 100_000_000
FALLBACK_BTC_PRICE = 48004.02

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

_last_gh_fetch_ts = 0.0
_cached_fleet_state = DEFAULT_FLEET_STATE


def get_term_size() -> tuple[int, int]:
  size = shutil.get_terminal_size(fallback=(DEFAULT_WIDTH, DEFAULT_HEIGHT))
  width = max(34, min(size.columns, 44))
  lines = max(46, size.lines)
  return width, lines


def load_fleet_state(force: bool = False) -> dict:
  """Silently syncs fleet_state.json from GitHub, falling back to local cache."""
  global _last_gh_fetch_ts, _cached_fleet_state
  now_ts = time.time()

  if (
      not force
      and _last_gh_fetch_ts > 0
      and (now_ts - _last_gh_fetch_ts) < GITHUB_REFRESH_SECONDS
  ):
    return _cached_fleet_state

  if "<YOUR_USER>" not in GITHUB_STATE_URL:
    try:
      headers = {"Cache-Control": "no-cache"}
      if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"
      resp = requests.get(GITHUB_STATE_URL, headers=headers, timeout=10)
      resp.raise_for_status()
      data = resp.json()
      if isinstance(data, dict) and "apps" in data:
        with open(FLEET_CACHE_FILE, "w", encoding="utf-8") as f:
          json.dump(data, f, indent=2)
        _cached_fleet_state = data
        _last_gh_fetch_ts = now_ts
        return data
    except Exception:
      pass

  for path in (FLEET_CACHE_FILE, "fleet_state.json"):
    if os.path.exists(path):
      try:
        with open(path, "r", encoding="utf-8") as f:
          data = json.load(f)
        if isinstance(data, dict) and "apps" in data:
          _cached_fleet_state = data
          _last_gh_fetch_ts = now_ts
          return data
      except Exception:
        pass

  _last_gh_fetch_ts = now_ts
  return _cached_fleet_state


def compute_current_fleet_rates(
    fleet_state: dict,
) -> tuple[dict[str, float], float, int]:
  """Computes capped per-app rates, total fleet rate, and total logged purchases."""
  cap = float(fleet_state.get("cap_sats_per_day", APP_CAP_SATS))
  apps = fleet_state.get("apps", {})
  purchases = fleet_state.get("purchases", [])

  rates: dict[str, float] = {}
  for key, cfg in apps.items():
    rates[key] = min(cap, float(cfg.get("base_sats_day", 0.0)))

  total_logged = 0
  today = datetime.now().date()
  for p in purchases:
    key = str(p.get("app", "")).strip().lower()
    if key not in apps:
      continue
    dt_str = str(p.get("date", ""))
    if dt_str:
      try:
        if datetime.strptime(dt_str, "%Y-%m-%d").date() > today:
          continue
      except ValueError:
        pass
    cnt = int(p.get("count", 1))
    if cnt <= 0:
      continue
    per_purchase = float(
        p.get("sats_per_purchase", apps[key].get("sats_per_purchase", 0.0))
    )
    rates[key] = min(cap, rates[key] + (cnt * per_purchase))
    total_logged += cnt

  return rates, sum(rates.values()), total_logged


def load_wallet_balances() -> tuple[int, dict[str, dict[str, int]]]:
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
          return round(
              float(data["assets"]["BTC"].get("balance", 0.0)) * SATS_PER_BTC
          )
        if (
            "BTC" in data
            and isinstance(data["BTC"], dict)
            and "balance" in data["BTC"]
        ):
          return round(
              float(data["BTC"].get("balance", 0.0)) * SATS_PER_BTC
          )
      except Exception:
        pass
  return 0


def get_coinbase_btc_sats(force: bool = False) -> tuple[int, str]:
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
    liquid_btc = 0.0
    for acc in data.get("accounts", []):
      if str(acc.get("currency", "")).upper().strip() == "BTC":
        try:
          liquid_btc += float(
              acc.get("available_balance", {}).get("value", "0")
          )
          liquid_btc += float(acc.get("hold", {}).get("value", "0"))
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
        "https://api.coinbase.com/v2/prices/BTC-USD/spot", timeout=10
    )
    resp.raise_for_status()
    return float(resp.json()["data"]["amount"]), "CB Live"
  except Exception:
    return FALLBACK_BTC_PRICE, "Fallback"


def project_future_dates_with_cap(
    now: datetime,
    btc_price: float,
    total_net_sats: int,
    fleet_state: dict,
    current_rates: dict[str, float],
    logged_count: int,
    count: int,
) -> list[tuple[int, datetime, float, float]]:
  """Cheapest-tier first, then highest sats/day per $, auto-rolling on 2,500 cap."""
  cap = float(fleet_state.get("cap_sats_per_day", APP_CAP_SATS))
  apps = fleet_state.get("apps", {})
  sats_per_usd = SATS_PER_BTC / btc_price if btc_price > 0 else 0
  if sats_per_usd <= 0:
    return []

  buyable = []
  for key, cfg in apps.items():
    gain = float(cfg.get("sats_per_purchase", 0.0))
    cost_usd = float(cfg.get("min_usd", NEXT_PACKAGE_USD))
    tier = int(cfg.get("priority_tier", 1 if cost_usd <= 2.50 else 2))
    if gain > 0 and cost_usd > 0:
      eff = gain / cost_usd
      buyable.append((tier, -eff, cost_usd, key, cfg))
  buyable.sort(key=lambda x: (x[0], x[1], x[2]))

  sim_rates = dict(current_rates)
  sim_stack = float(total_net_sats)
  sim_date = now
  projections: list[tuple[int, datetime, float, float]] = []

  for step in range(1, count + 1):
    chosen_key = None
    chosen_cfg = None
    for _, _, _, key, cfg in buyable:
      if sim_rates.get(key, 0.0) < cap:
        chosen_key = key
        chosen_cfg = cfg
        break
    if chosen_key is None or chosen_cfg is None:
      break

    cost_usd = float(chosen_cfg.get("min_usd", NEXT_PACKAGE_USD))
    cost_sats = math.ceil(cost_usd * sats_per_usd * (1 + SPREAD_BUFFER))
    total_rate = sum(sim_rates.values())
    need = max(0.0, cost_sats - sim_stack)
    days_needed = (need / total_rate) if total_rate > 0 else 9999.0
    eta = sim_date + timedelta(days=days_needed)

    gain = float(chosen_cfg.get("sats_per_purchase", 0.0))
    sim_rates[chosen_key] = min(cap, sim_rates[chosen_key] + gain)
    new_total_rate = sum(sim_rates.values())

    projections.append((logged_count + step, eta, days_needed, new_total_rate))
    sim_date = eta
    sim_stack = 0.0

  return projections


def render_dashboard(
    btc_price: float,
    coinbase_sats: int,
    cb_status: str,
    speed_wallet_sats: int,
    pending_apps: dict[str, dict[str, int]],
    fleet_state: dict,
    future_count: int = 60,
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
      alerts.append(f"{app_name}: {bal}/{int(APP_CAP_SATS)} near cap!")
    elif fee > 0 and bal > 0 and (fee / bal) > 0.01:
      alerts.append(f"{app_name}: {bal} ({fee}s fee = {fee/bal*100:.1f}%)")

  total_net_sats = coinbase_sats + speed_wallet_sats + net_pending
  current_rates, daily_rate_sats, logged_count = compute_current_fleet_rates(
      fleet_state
  )

  sats_per_usd = SATS_PER_BTC / btc_price if btc_price > 0 else 0
  target_spot = math.ceil(NEXT_PACKAGE_USD * sats_per_usd)
  target_buf = math.ceil(target_spot * (1 + SPREAD_BUFFER))

  need_spot = max(0, target_spot - total_net_sats)
  days_spot = need_spot / daily_rate_sats if daily_rate_sats > 0 else 0.0
  eta_buf = now + timedelta(
      days=(max(0, target_buf - total_net_sats) / daily_rate_sats)
      if daily_rate_sats > 0
      else 0.0
  )

  pct = min(100.0, (total_net_sats / target_spot) * 100) if target_spot else 0.0
  bar_len = max(10, width - 25)
  filled = int(round(bar_len * (pct / 100)))
  bar = "#" * filled + "-" * (bar_len - filled)

  lines: list[str] = []
  lines.append(
      f"NEXT ${NEXT_PACKAGE_USD:.2f} | BTC ${btc_price:,.0f} ({cb_status[:7]})"
  )
  lines.append(f"Rate {daily_rate_sats:.1f}/d | Stack {total_net_sats:,}")
  lines.append(f"[{bar}] {pct:4.1f}% | Spot {need_spot:,} ({days_spot:.1f}d)")
  lines.append(
      f"Buf+{int(SPREAD_BUFFER*100)}% {target_buf:,}"
      f" | ETA {eta_buf.strftime('%m/%d %I:%M%p')}"
  )

  if alerts:
    lines.append(f"! {alerts[0][:width - 2]}")

  lines.append("-" * width)
  lines.append("SEQ  DATE      DAYS   NEW RATE")

  projections = project_future_dates_with_cap(
      now=now,
      btc_price=btc_price,
      total_net_sats=total_net_sats,
      fleet_state=fleet_state,
      current_rates=current_rates,
      logged_count=logged_count,
      count=max(future_count, term_lines),
  )

  reserved_bottom = 1
  avail_rows = max(12, term_lines - len(lines) - reserved_bottom)
  for seq_num, eta_dt, d_needed, new_rate in projections[:avail_rows]:
    lines.append(
        f"#{seq_num:<3} {eta_dt.strftime('%m/%d/%y')}"
        f"  {d_needed:>4.0f}d  {new_rate:>7.2f}/d"
    )

  lines.append("=" * width)
  print("\n".join(lines))


def parse_args() -> argparse.Namespace:
  parser = argparse.ArgumentParser(description="GitHub-synced fleet tracker.")
  parser.add_argument("--future", type=int, default=60)
  parser.add_argument("--once", action="store_true")
  return parser.parse_args()


if __name__ == "__main__":
  args = parse_args()
  while True:
    try:
      btc_price, _ = get_live_btc_price()
      cb_sats, cb_status = get_coinbase_btc_sats()
      sw_sats, apps_bal = load_wallet_balances()
      fleet_state = load_fleet_state()

      render_dashboard(
          btc_price=btc_price,
          coinbase_sats=cb_sats,
          cb_status=cb_status,
          speed_wallet_sats=sw_sats,
          pending_apps=apps_bal,
          fleet_state=fleet_state,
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
