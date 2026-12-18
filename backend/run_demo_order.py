"""Supervised, one-time MT5 demo order launcher.

Requires two exact order-specific confirmations.
Never submits to a non-demo or non-allowlisted account.
Never retries an uncertain broker submission.
"""

from pprint import pprint

from server import BotState
from mt5_risk import MT5RiskManager
from mt5_order_ledger import MT5OrderLedger
from mt5_demo_executor import MT5DemoExecutor
from mt5_demo_execution import MT5DemoExecution
from mt5_multi_pair_scanner import MT5MultiPairScanner



def main():
    bot_state = None
    executor = None

    print("=" * 70)
    print("AI TRADING BOT - SUPERVISED DEMO EXECUTION")
    print("LIVE TRADING: NOT PERMITTED")
    print("AUTOMATIC EXECUTION: DISABLED")
    print("=" * 70)

    try:
        risk_manager = MT5RiskManager(
            max_risk_pct=0.0025,
            max_spread_points=50,
        )

        ledger = MT5OrderLedger()

        # Refuse to create another order while any earlier order
        # still needs reconciliation.
        unresolved = ledger.list_unresolved()

        if unresolved:
            print("\nSAFE STOP: Unresolved ledger records exist.")
            for record in unresolved:
                print(
                    record.get("authorization_id"),
                    record.get("state"),
                )
            print("Reconcile these records before proceeding.")
            return

        bot_state = BotState()

        executor = MT5DemoExecutor(
            bot_state,
            risk_manager=risk_manager,
            order_ledger=ledger,
        )

        print("\nScanning all supported Forex pairs...")
        scanner = MT5MultiPairScanner(
            bot_state=bot_state,
            executor=executor,
        )
        scan_result = scanner.scan()

        print("\n" + "=" * 70)
        print("MULTI-PAIR SCAN RESULTS")
        print("=" * 70)

        for item in scan_result["results"]:
            print(f"\n{item['symbol']}: {item['status']}")
            print(f"Reason: {item['reason']}")

            if item.get("reward_risk_ratio") is not None:
                print(
                    f"Reward/Risk: "
                    f"{item['reward_risk_ratio']:.2f}:1"
                )
                print(f"Confidence: {item.get('confidence')}")
                print(f"Spread: {item.get('spread_points')} points")

        if scan_result.get("order_submitted") is not False:
            print("\nSAFE STOP: Scanner returned an invalid submission state.")
            return

        selected = scan_result.get("selected")

        if not selected:
            print("\nNO VALID TRADE — WAIT")
            print("No pair passed proposal validation and broker preflight.")
            print("No authorization created. No order submitted.")
            return

        selected_symbol = selected.get("symbol")

        if selected_symbol not in executor.SYMBOLS:
            print("\nSAFE STOP: Selected symbol is unsupported.")
            return

        print("\nRefreshing selected pair for final validation:", selected_symbol)

        try:
            refreshed_price = bot_state.refresh_market_data(selected_symbol)

            if executor._number(refreshed_price) is None:
                print("\nSAFE STOP: Final market refresh returned an invalid price.")
                return

            proposal_result = executor.prepare_proposal(selected_symbol)

            if (
                not isinstance(proposal_result, dict)
                or proposal_result.get("status") != "PROPOSAL_READY"
                or proposal_result.get("order_submitted") is not False
            ):
                reason = (
                    proposal_result.get("reason", "Unknown proposal failure.")
                    if isinstance(proposal_result, dict)
                    else "Invalid proposal response."
                )
                print("\nSAFE STOP: Fresh proposal failed:", reason)
                return

            preflight_result = executor.preflight_proposal(proposal_result)

            if (
                not isinstance(preflight_result, dict)
                or preflight_result.get("status") != "PREFLIGHT_PASSED"
                or preflight_result.get("order_submitted") is not False
            ):
                reason = (
                    preflight_result.get("reason", "Broker preflight failed.")
                    if isinstance(preflight_result, dict)
                    else "Invalid preflight response."
                )
                print("\nSAFE STOP: Fresh broker preflight failed:", reason)
                return

            proposal = preflight_result.get("proposal")
            preflight = preflight_result.get("preflight")
            request = (
                preflight.get("request")
                if isinstance(preflight, dict)
                else None
            )

            if (
                not isinstance(proposal, dict)
                or proposal.get("symbol") != selected_symbol
                or not isinstance(request, dict)
            ):
                print("\nSAFE STOP: Fresh proposal or MT5 request is invalid.")
                return

            entry = executor._number(request.get("price"))
            stop = executor._number(request.get("sl"))
            target = executor._number(request.get("tp"))
            direction = proposal.get("direction")

            if not all(value is not None for value in (entry, stop, target)):
                print("\nSAFE STOP: Fresh request contains invalid prices.")
                return

            if direction == "BUY":
                risk = entry - stop
                reward = target - entry
            elif direction == "SELL":
                risk = stop - entry
                reward = entry - target
            else:
                print("\nSAFE STOP: Fresh proposal has an invalid direction.")
                return

            if risk <= 0 or reward <= 0:
                print("\nSAFE STOP: Fresh proposal has invalid risk or reward.")
                return

            fresh_reward_risk = reward / risk

            if fresh_reward_risk < executor.MIN_REWARD_RISK_RATIO:
                print("\nSAFE STOP: Fresh reward-to-risk is below the minimum.")
                return

            selected["reward_risk_ratio"] = fresh_reward_risk
            selected["confidence"] = proposal.get("confidence")
            selected["spread_points"] = proposal.get("spread_points")

        except Exception as exc:
            print("\nSAFE STOP: Final candidate refresh/revalidation failed.")
            print(f"{type(exc).__name__}: {exc}")
            print("No authorization created. No order submitted.")
            return

        print("\n" + "=" * 70)
        print("BEST PREFLIGHT-APPROVED CANDIDATE")
        print("=" * 70)
        print("Selected pair:", selected_symbol)
        print(f"Validated reward/risk: {fresh_reward_risk:.2f}:1")
        print(f"AI confidence: {selected['confidence']}")
        print(f"Spread: {selected['spread_points']} points")
        print("\nContinuing to the existing supervised approval process...")

        request = preflight_result["preflight"]["request"]
        request_hash = ledger.fingerprint(request)
        short_hash = request_hash[:12]

        approval_phrase = f"APPROVE DEMO ORDER {short_hash}"
        send_phrase = f"SEND DEMO ORDER {short_hash}"

        print("\n" + "=" * 70)
        print("FRESH PROPOSAL - REVIEW CAREFULLY")
        print("=" * 70)

        fields = (
            "symbol",
            "direction",
            "volume_lots",
            "entry_price",
            "stop_loss",
            "take_profit",
            "estimated_loss",
            "maximum_allowed_loss",
            "estimated_margin",
            "free_margin",
            "equity",
            "spread_points",
            "confidence",
            "signal_source",
            "account_server",
            "account_login_masked",
        )

        for field in fields:
            print(f"{field}: {proposal.get(field)}")

        print("\nEXACT MT5 REQUEST:")
        pprint(request)

        print("\nREQUEST FINGERPRINT:", request_hash)
        print("\nBROKER PREFLIGHT: PASSED")
        print("NO ORDER HAS BEEN SENT.")

        print("\n" + "=" * 70)
        print("TWO SEPARATE CONFIRMATIONS REQUIRED")
        print("=" * 70)

        print("\nFirst confirmation phrase:")
        print(approval_phrase)

        first = input("\nEnter the exact first phrase: ").strip()

        if first != approval_phrase:
            print("\nCANCELLED: Approval phrase did not match.")
            print("No authorization created. No order submitted.")
            return

        print("\nSecond confirmation phrase:")
        print(send_phrase)

        second = input("\nEnter the exact second phrase: ").strip()

        if second != send_phrase:
            print("\nCANCELLED: Submission confirmation did not match.")
            print("No authorization created. No order submitted.")
            return

        # Recheck unresolved records immediately before authorization.
        if ledger.list_unresolved():
            print("\nSAFE STOP: A new unresolved ledger record appeared.")
            print("No authorization created by this launcher.")
            return

        authorization = executor.authorize_preflight(
            preflight_result,
            first,
        )

        if authorization.get("status") != "AUTHORIZED":
            print("\nAUTHORIZATION BLOCKED:")
            pprint(authorization)
            print("No order submitted.")
            return

        authorization_id = authorization["authorization_id"]

        print("\nExact request authorized.")
        print("Authorization ID:", authorization_id)
        print("Order submitted:", authorization.get("order_submitted"))

        # This method performs fresh account, quote, risk and broker checks.
        # It makes at most one order_send attempt.
        execution = MT5DemoExecution(
            ledger=ledger,
            risk_manager=risk_manager,
            account_checker=executor._account_is_allowed,
        )

        print("\nPerforming final execution safety checks...")
        result = execution.execute_authorized(authorization_id)

        print("\n" + "=" * 70)
        print("BROKER EXECUTION RESULT")
        print("=" * 70)
        pprint(result)

        if result.get("status") == "BLOCKED":
            current_record = ledger.get(authorization_id)

            if current_record and current_record.get("state") == "AUTHORIZED":
                cancelled, message = ledger.cancel_authorization(
                    authorization_id,
                    "Final execution checks blocked submission before authorization was consumed.",
                )
                print("\nBLOCKED: No broker order was submitted.")
                print("Authorization cancellation:", cancelled)
                print("Cancellation result:", message)
            else:
                print("\nSAFE STOP: Authorization was not cancelled.")
                print("Fresh ledger state could not be confirmed as AUTHORIZED.")
                if current_record:
                    print("Current ledger state:", current_record.get("state"))
                print("Inspect the ledger before taking further action.")

        elif result.get("status") == "UNKNOWN":
            print("\nCRITICAL: Submission outcome is uncertain.")
            print("DO NOT RETRY. Reconcile MT5 and the ledger first.")

        elif result.get("status") in {"SUBMITTED", "PARTIAL", "PLACED"}:
            print("\nBroker response recorded.")
            print("Run the read-only reconciliation and monitor.")
            print("Do not assume a filled position until verified.")

        else:
            print("\nNo confirmed successful submission.")
            print("No automatic cancellation attempted.")
            print("Review the result and ledger before further action.")

    except KeyboardInterrupt:
        print("\nCancelled by user.")

    except Exception as exc:
        print(f"\nSAFE STOP: {type(exc).__name__}: {exc}")

    finally:
        if executor is not None:
            executor.close()

        print("\nSupervised demo launcher finished.")


if __name__ == "__main__":
    main()
