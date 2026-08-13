# Template: tạo Strategy mới (một thư mục riêng)

## Mục đích

Mỗi chiến thuật mới = **một folder** dưới `dnse_auto_bot/strategies/<tên>/`,
giống `strategies/smc/`. Hướng dẫn đầy đủ (backtest + paper + live):
[`../README.md`](../README.md).

## Checklist

1. **Copy** thư mục này, ví dụ `strategies/_template/` → `strategies/foo/`.
2. Sửa `foo/strategy.py`:
   - Đổi class / `name`
   - Viết `evaluate(ctx) → TradeSignal` (`BUY`/`SELL`/`HOLD`/`CLOSE*`)
   - Entry nên có `stop_loss` / `take_profit` (giá tuyệt đối)
   - Bỏ comment `@register("foo")` + factory
3. `foo/__init__.py`:
   ```python
   from . import strategy  # noqa: F401
   ```
4. Discover import package **không** bắt đầu bằng `_`. Không sửa `bot.py`.
5. Config: `{ "strategy": { "name": "foo", "params": {} } }`
6. **Backtest** (cùng class):
   ```python
   from dnse_auto_bot.engine.backtest import run_backtest
   from dnse_auto_bot.engine.registry import create
   run_backtest(create("foo", {...}), symbol="VN30F1M", contract="...", ohlc=ohlc)
   ```
7. **Paper / live**: `DerivativeAutoBot(load_config("...json")).run()`
   hoặc `run_forever()`.

## Tham chiếu

- Contract: `dnse_auto_bot/strategy.py`
- Guide: `dnse_auto_bot/strategies/README.md`
- SMC: `strategies/smc/` + `examples/smc_full_bot_example.py`
- Tutorial: `tutorial_create_dnse_auto_bot_derivative.md`

## Lưu ý

`_template` **không** `@register` — tránh bẩn registry khi discover.
