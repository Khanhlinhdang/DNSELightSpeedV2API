# Template: tạo Strategy mới (một thư mục riêng)

## Mục đích

Mỗi chiến thuật mới = **một folder** dưới `dnse_auto_bot/strategies/<tên>/`,
giống `strategies/smc/`. Người mới chỉ cần mở đúng folder đó.

## Checklist

1. **Copy** thư mục này thành tên chiến thuật của bạn, ví dụ:
   ```text
   strategies/_template/  →  strategies/foo/
   ```
2. Sửa `foo/strategy.py`:
   - Đổi class `MyStrategy` / `name`
   - Viết `evaluate(ctx) → TradeSignal`
   - Bỏ comment `@register("foo")` + factory
3. Thêm `foo/__init__.py` import strategy (để register khi package được load):
   ```python
   from . import strategy  # noqa: F401
   ```
4. (Tuỳ chọn) Thêm dòng trong `strategies/__init__.py`:
   ```python
   from dnse_auto_bot.strategies import foo  # noqa: F401
   ```
   `discover_builtin()` cũng import package top-level không bắt đầu bằng `_`.
5. Config JSON:
   ```json
   { "strategy": { "name": "foo", "params": {} } }
   ```
6. Chạy bot:
   ```python
   from dnse_auto_bot import DerivativeAutoBot, load_config
   DerivativeAutoBot(load_config("path/to/config.json")).run()
   ```

## Tham chiếu

- Contract tín hiệu: `dnse_auto_bot/strategy.py` (`TradeSignal`, `Strategy`)
- Ví dụ đầy đủ: `strategies/smc/` + `examples/smc_full_bot_example.py`
- Tutorial: `tutorial_create_dnse_auto_bot_derivative.md`

## Lưu ý

`_template` **không** tự `@register` — tránh làm bẩn registry khi discover.
