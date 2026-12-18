import json
import MetaTrader5 as mt5

from mt5_risk import MT5RiskManager
from mt5_order_ledger import MT5OrderLedger
from mt5_demo_executor import MT5DemoExecutor


def value(item, name, default=None):
    if hasattr(item, name):
        return getattr(item, name)
    if isinstance(item, dict):
        return item.get(name, default)
    return default


def main():
    risk_manager = MT5RiskManager(max_risk_pct=0.0025)
    executor = MT5DemoExecutor(
        bot_state=None,
        risk_manager=risk_manager,
    )
    ledger = MT5OrderLedger()

    try:
        print("\nAI TRADING BOT - READ-ONLY DEMO MONITOR")
        print("=" * 48)

        if not executor._ensure_connected():
            print("BLOCKED: Could not connect to MT5.")
            return

        allowed, account_or_reason = executor._account_is_allowed()
        if not allowed:
            print("BLOCKED:", account_or_reason)
            return

        account = account_or_reason
        print("ACCOUNT: Approved demo account")
        print("SERVER:", account.server)
        print("LOGIN:", "****" + str(account.login)[-4:])

        positions = mt5.positions_get()
        if positions is None:
            print("ERROR: Could not retrieve MT5 positions.")
            print("MT5 ERROR:", mt5.last_error())
            return

        records = ledger.list_monitorable()

        print("OPEN MT5 POSITIONS:", len(positions))
        print("TRACKED LEDGER RECORDS:", len(records))
        print("ACCOUNT MODE: NETTING-SAFE IDENTIFIER MATCHING")
        print("-" * 48)

        matched_count = 0

        for record in records:
            request = record.get("request")
            state = str(record.get("state", ""))

            if not isinstance(request, dict):
                print("SKIPPED: Invalid saved request.")
                continue

            if str(record.get("account_login")) != str(account.login):
                print("SKIPPED: Ledger login mismatch.")
                continue

            if str(record.get("account_server")) != str(account.server):
                print("SKIPPED: Ledger server mismatch.")
                continue

            symbol = str(request.get("symbol", "UNKNOWN"))

            if state not in {"RECONCILED", "PARTIAL"}:
                print(
                    f"{symbol}: POSITION UNVERIFIED "
                    f"(ledger state: {state})."
                )
                continue

            try:
                evidence_raw = record.get("result_json")
                evidence = json.loads(evidence_raw) if evidence_raw else None

                if not isinstance(evidence, dict):
                    raise ValueError("Missing evidence")

                position_id = int(evidence["position_id"])
                filled_volume = float(evidence["filled_volume"])
                magic = int(request["magic"])
                requested_volume = float(request["volume"])
                expected_type = int(request["type"])

            except (KeyError, TypeError, ValueError, OverflowError):
                print(
                    f"{symbol}: POSITION UNVERIFIED - "
                    "missing or invalid reconciliation evidence."
                )
                continue

            if (
                position_id <= 0
                or filled_volume <= 0
                or requested_volume <= 0
                or filled_volume > requested_volume + 1e-8
                or magic <= 0
                or expected_type not in (0, 1)
                or not symbol
            ):
                print(f"{symbol}: BLOCKED - unsafe saved matching fields.")
                continue

            candidates = [
                pos for pos in positions
                if str(value(pos, "identifier", "")) == str(position_id)
            ]

            if len(candidates) == 0:
                print(
                    f"{symbol}: No open position with identifier "
                    f"{position_id}."
                )
                continue

            if len(candidates) != 1:
                print(f"{symbol}: AMBIGUOUS - duplicate position identifier.")
                continue

            position = candidates[0]

            try:
                position_magic = int(value(position, "magic", -1))
                position_type = int(value(position, "type", -1))
                volume = float(value(position, "volume", 0.0))
            except (TypeError, ValueError, OverflowError):
                print(f"{symbol}: POSITION UNVERIFIED - invalid MT5 fields.")
                continue

            if (
                str(value(position, "symbol", "")) != symbol
                or position_type != expected_type
                or position_magic != magic
            ):
                print(
                    f"{symbol}: AMBIGUOUS - position identity, direction "
                    "or magic mismatch. Manual review required."
                )
                continue

            if volume <= 0 or abs(volume - filled_volume) > 1e-8:
                print(
                    f"{symbol}: AMBIGUOUS - current volume differs "
                    "from reconciled fill. Manual review required."
                )
                continue

            matched_count += 1
            direction = "BUY" if expected_type == 0 else "SELL"
            sl = float(value(position, "sl", 0.0) or 0.0)
            tp = float(value(position, "tp", 0.0) or 0.0)

            print("\nVERIFIED MATCHED POSITION")
            print("Ledger state:", state)
            print("Position identifier:", position_id)
            print("Position ticket:", value(position, "ticket"))
            print("Symbol:", symbol)
            print("Direction:", direction)
            print("Filled volume:", filled_volume)
            print("Current volume:", volume)
            print("Entry price:", value(position, "price_open"))
            print("Current price:", value(position, "price_current"))
            print("Stop loss:", sl if sl else "NOT SET")
            print("Take profit:", tp if tp else "NOT SET")
            print("Floating profit:", value(position, "profit"))
            print("Swap:", value(position, "swap"))
            print("Magic:", magic)

            if sl <= 0 or tp <= 0:
                print("WARNING: Broker-side SL or TP is missing.")

        print("\n" + "=" * 48)
        print("VERIFIED MATCHED OPEN POSITIONS:", matched_count)
        print("MONITOR MODE: READ ONLY")
        print("ORDER SUBMISSION: DISABLED")
        print("STOP MODIFICATION: DISABLED")
        print("POSITION CLOSING: DISABLED")

    except Exception as exc:
        print("MONITOR ERROR:", str(exc))

    finally:
        executor.close()


if __name__ == "__main__":
    main()
