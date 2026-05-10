"""
Phase 1 smoke test — verify the LLM router works end-to-end.

Run from the project root with the backend venv active:

    cd /Users/rafa/Documents/business/elu
    source .venv/bin/activate
    python -m scripts.test_llm_client

What this checks (in order):
    1.  Both clients import cleanly
    2.  Provider availability (Claude key valid? Ollama reachable?)
    3.  ai_task_config table exists and has rows
    4.  A real Claude generation works (1 cheap test call → ~$0.001)
    5.  A real Ollama generation works
    6.  Cost was logged into ai_calls
    7.  Budget status reads sensibly

If all 7 pass, Phase 1 is good and you can move to Phase 2 (refactoring
workers to use llm_client).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Make `backend/` importable from the project root, the same way main.py
# resolves it under uvicorn (which cd's into backend/ first).
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


async def main() -> int:
    failures: list[str] = []

    print("=" * 60)
    print("Phase 1 smoke test — LLM router")
    print("=" * 60)

    # ------------------------------------------------------------------ #
    # 1. Imports
    # ------------------------------------------------------------------ #
    print("\n[1/7] Importing modules…")
    try:
        from db.connection import init_db, close_db
        from workers import claude_client, ollama_client, llm_client, cost_tracker  # noqa: F401
        print("      ✓ all modules import cleanly")
    except Exception as e:  # noqa: BLE001
        print(f"      ✗ import failed: {e}")
        return 1

    await init_db()

    try:
        # -------------------------------------------------------------- #
        # 2. Provider availability
        # -------------------------------------------------------------- #
        print("\n[2/7] Checking provider availability…")
        status = await llm_client.provider_status()
        print(f"      Claude: available={status['claude']['available']}"
              f" reason={status['claude']['reason'] or 'ok'}")
        print(f"      Ollama: available={status['ollama']['available']}"
              f" models={len(status['ollama']['models'])}")
        if not status["claude"]["available"]:
            failures.append(
                "Claude unavailable: " + status["claude"]["reason"]
                + "  (set ANTHROPIC_API_KEY in .env and `pip install anthropic`)"
            )
        if not status["ollama"]["available"]:
            failures.append(
                "Ollama unavailable — make sure `ollama serve` is running"
            )

        # -------------------------------------------------------------- #
        # 3. ai_task_config seeded
        # -------------------------------------------------------------- #
        print("\n[3/7] Checking ai_task_config table…")
        from db.connection import fetch_all
        rows = await fetch_all("SELECT task_name, provider, model FROM ai_task_config ORDER BY task_name")
        if not rows:
            failures.append(
                "ai_task_config is empty — has the migration run?  "
                "Restart the backend so migrations apply."
            )
        else:
            for r in rows:
                print(f"      • {r['task_name']:22s} → {r['provider']:6s} / {r['model']}")

        # -------------------------------------------------------------- #
        # 4. Claude call (skip if unavailable, don't fail)
        # -------------------------------------------------------------- #
        print("\n[4/7] Test Claude generation (1 cheap call)…")
        if status["claude"]["available"]:
            result = await llm_client.generate(
                task_name="email_writer",
                prompt="Reply with exactly the word: PHASE1_OK",
                system="You answer in one word, no punctuation.",
                use_cache=False,
                max_tokens=20,
                temperature=0.0,
            )
            print(f"      provider={result.get('model')}  ok={result['ok']}")
            print(f"      text={result.get('text')!r}")
            print(f"      tokens in/out: {result['input_tokens']}/{result['output_tokens']}")
            print(f"      cost: ${result['cost_usd']:.6f}  ({result['duration_ms']}ms)")
            if not result["ok"]:
                failures.append(f"Claude call failed: {result.get('error')}")
        else:
            print("      ⊘ skipped (Claude unavailable)")

        # -------------------------------------------------------------- #
        # 5. Ollama call
        # -------------------------------------------------------------- #
        print("\n[5/7] Test Ollama generation…")
        if status["ollama"]["available"]:
            # Force the analyzer task to ollama explicitly for this test
            result = await llm_client.generate(
                task_name="analyzer",
                provider="ollama",
                prompt="Reply with exactly the word: OLLAMA_OK",
                system="You answer in one word, no punctuation.",
                temperature=0.0,
            )
            print(f"      model={result.get('model')}  ok={result['ok']}")
            print(f"      text={(result.get('text') or '')[:80]!r}")
            print(f"      duration: {result['duration_ms']}ms  cost: $0 (local)")
            if not result["ok"]:
                failures.append(f"Ollama call failed: {result.get('error')}")
        else:
            print("      ⊘ skipped (Ollama unavailable)")

        # -------------------------------------------------------------- #
        # 6. Cost log
        # -------------------------------------------------------------- #
        print("\n[6/7] Checking ai_calls log…")
        recent = await cost_tracker.recent_calls(limit=5)
        if not recent:
            failures.append("No rows in ai_calls — log_call may be silently failing")
        else:
            for row in recent:
                print(f"      • {row['created_at']:%H:%M:%S} "
                      f"{row['task_name']:22s} {row['provider']:6s} "
                      f"${float(row['cost_usd']):.6f}  ok={row['success']}")

        # -------------------------------------------------------------- #
        # 7. Budget status
        # -------------------------------------------------------------- #
        print("\n[7/7] Budget status…")
        budget = await cost_tracker.budget_status()
        print(f"      limit:    ${budget['monthly_budget_usd']:.2f}")
        print(f"      spent:    ${budget['spent_this_month_usd']:.6f}")
        print(f"      used:     {budget['percent_used']}%")
        print(f"      action:   {budget['action_when_hit']}")
        print(f"      over?     {budget['over_budget']}")

    finally:
        await close_db()

    # ------------------------------------------------------------------ #
    # Summary
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 60)
    if failures:
        print(f"FAILED — {len(failures)} issue(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("ALL CHECKS PASSED ✓  Phase 1 is good — proceed to Phase 2.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))