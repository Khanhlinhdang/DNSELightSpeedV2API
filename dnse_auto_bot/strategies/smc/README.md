# SMC package (Smart Money Concepts — LQ sweep → OB retest)

Canonical code for this strategy lives **in this folder**:

| File | Role |
|------|------|
| `strategy.py` | `SmcLqObStrategy`, registry `@register("smc_lq_ob")` / `"smc"` |
| `joshua.py` | SMC indicator helpers (no ATK GUI) |
| `__init__.py` | Re-exports + loads registry |

## Registry / config

```json
{
  "strategy": {
    "name": "smc_lq_ob",
    "params": {}
  }
}
```

Alias: `"name": "smc"` (same factory).

## Run with the engine

Same `evaluate()` as backtest. Authoring guide (copy-folder, backtest → paper → live):
[`../README.md`](../README.md).

Use existing examples (imports still work via shim `strategies/smc_lq_ob.py`):

```text
python dnse_auto_bot/examples/smc_full_bot_example.py
python dnse_auto_bot/examples/smc_m5_long_backtest.py
```

Or:

```python
from dnse_auto_bot import DerivativeAutoBot, load_config
cfg = load_config("dnse_auto_bot/configs/smc_paper.json")  # if present
# cfg.strategy.name == "smc_lq_ob"
report = DerivativeAutoBot(cfg).run()
```

## Prefer canonical imports (new code)

```python
from dnse_auto_bot.strategies.smc import SmcLqObStrategy, DEFAULT_SMC_PARAMS
# or
from dnse_auto_bot.strategies.smc.strategy import SmcLqObStrategy
```

Legacy (still supported):

```python
from dnse_auto_bot.strategies.smc_lq_ob import SmcLqObStrategy
```
