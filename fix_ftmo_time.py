#!/usr/bin/env python3
r"""Install the broker-clock repair into the existing repaired FTMO DEMO bot.

Put this file beside main.py inside nasdaq_live_bot, then on Windows run:
    .venv\Scripts\python.exe fix_ftmo_time.py

This does NOT touch nasdaq_config.py or runtime state, connect to MetaTrader,
start trading, or send orders. Existing changes are backed up before writing.
Only known exact original files are modified; unknown edits stop the process.
"""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
import zlib

FILES = json.loads(r'''{"data/market_data.py":{"payload":"eNqdVW1v0zAQ/t5fcURCONAFhjQ+DDop6zqotrSj6QRomizPcVprqR3Z7rry6znnpc1AYoh8yMv5fL7nuecuQRDEYBUr7VI7WK2tA66VY1KBWwpQ4tHBHTNwJ3JtBEhnoTQiE1xYqw1IC4xzUTqRRUEQ9HKjV5AxJ5xcofeq1Mbtvvvg7z+1Er1mpWQqYxgCg2b1Xl6dUq+mLBduOzJGm11gFvkbfWCFxBepVevcWATVy4L3erxg1kLCzL1wZ7jjuAd4ZSIHSqWSjlJiRZH3YYF7Nmzb97BzuQhrR3/59WjRr58cBr+77iK29DURld78ESV6EEbmWxLu7AaDWQzarLNSRlyXW1rZqYdLS21JfXg0idOz+CtNfySn08t+d9N8nIzOZ3EyoslRfxf9H693LbroyzidT2c/6Gk8S+ENHO4TlXmTK9Z6grUDLHshFKmMIXyCFXts00y/jSef6eV0enEaDy8wzvvdAfF8Rq9Gs/H0zJs7BNVkSCu69SZBMj+CJQpDKrvOc8mlUA4StEnrtNkG+wRzw1BrA5RQ5Ct97j+b7J76RFJl4nHnWWly7E3kpiEUda0zQVHwBKGh4sEn0OwudUkCvycIb/eRn+iOVJ77Rb42xuc96CZwc3B4GzlNy23bGB1ZlKgTnbW64BHWgybjyfV8lMJr+PCuWxapHGlOiHwY69iqJGEIL5swz5N8BBxbsBCw2+/LrHAUIKyFEhk4DdfzIeTyQRyspFo7AXd6jW1rpLDBE5m0aE98C3iZEP88aO0hgnasoBZJVpklIZwMWrxvWrxJ/J0OL6fDC3p+Pb+ejWg6Gk4nZ+mzUIbN4X5YIQTEgqjeQr52ayMOPNPZR+BLwe9rPAKxIXS4GgIvNL/vQMFvK7J90XD55tgXzTdot4VxCnaKi0OzIP/VDE9Y9OSTOnStF68VKzzdJIwymef+YXSpGFI4qNQ8x+plonCMNOQOal7DMGJFQf6h26S1Ui18gyGBlej9+G8QYltI62ftBhPSm9+qXrG1lzYi+ltG8OKPZng2uxj/QxvYi9XPBU9TNYfNyqsUk8X/0oPUa9t4vbJ1akG3YCgG1eqx36Te+wXghSyc","previous":"5dcddb445df9dccfe50a932a00b695d4e1dd0cb659cce6fb179d63872ce070b0","updated":"dba7da5e0a13fdf98689e8388b932874aa630c99a89727ae842b0644e2cdcf3d"},"docs/FTMO_BROKER_TIME_FIX.md":{"payload":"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","previous":null,"updated":"acbf37934a681699c5f2d72906fec64c057a9b97d71ce45e327026962d414bb2"},"execution/broker_clock.py":{"payload":"eNqdVktv4zYQvutXzLqH2o2lZFsUBbrwIU3SIocki9hZIL0ItDSyiVCkl6TieH/9zlAP00m6CaqTRM17vvmGo9FoIWuEEgtTSr2Cylj4e3F1k55jbX524NA+ok0LZYqHFDVJYQlXi9/Bk5rzot64LElYAzbNUslC7aA0RVOj9g7+uVoc/QpbqT1aOA6fv4Go+OtuDufzBXgrtJNeGk12LkmllG6jxI69oBcLK0oSbqOArVAKQiggObRH1LA2jXUg1ihKMBVc4xbujX3IkrmhvDjSzzu/NhqWjVSlgzYH8GuyENvTcKflU+rWYkO+OTuoJJIGpbdg4dqUjUJ2XKKSS7TCIyWrZC09axiyiYBPovD7CvaRW9wYS2LJchfEGjqn6lqKOjWazKSp1G6Dhc/gVFMJZVWhpRruDXhBEkHZWLmSWqjkbnEGobYb/s1F/ARfG+PxeCksVBbdWqNzUKyxeKCCeUn5VkKGpB2WlNq5geubBYjNRrWRFY0Nfk1VOfScFiXvyWUhFJTCi0+hb4/CSnSwodAGJGTJaDRKKmtqFsRQQ1lz4sP3NEhTAb1oX78Zja0Kv0ldmV7lX/q+pO+k+66FX7eShbGD4bmo0O8urDU2CfWYDWazxhfJ9T2d9KbGo9MaOZNjgknOMBlNAnbz+cXtl4tbEh0NrRslSVIoQeX7y5oHtGeMkz8ToKfECvJcaunzfOxQVdOuTZP2Pz98nHXNm3W/D39WvjY5QzBvIdhLwWwGUVDJ4DIMKXYOrdjmjg506SKv1IDLHhCgm5DtMK4gaFAK31AjqVJT0MjePp+l5J7OWCTjDvbGZEVoJ9B5oQscRw6nsDRGTQiIoI3/T6ExYXMKlTLCTwZhbmMmXcXVO5CPsuDHCukwbu+YMnsUSpawDP3Y446a2Gt5u3tuZkuF7eGXMX4GvcNoqSR7O/hU4MbD+IYqRAlsQwRTuJl3L1+EajC8T7iqJP5m9DeNT02VEt+t8JUUIECbDMXl54K9hpVnztA3VnOqw/FPAUEHvBkQMAMaiIj2jmIWzSL1BVGTD4RQS6eIpng5cDGJyIp1R42cuhbyEfs1MTiKbIWzGetmxIJKEEr8Nx702TWN5QTSPSWMQxizP6I+CKuIZzwZYDsvLNwTvowqZyd7FUW9flvh4yRK9ryxnB5nS/KUOJbHlLYLC5GsHLtNEGhr1m4cFu66GI4jc0JRYlAIze2jfSbqpVw1ZDUoedtgO2twixUtAioNnRMY1kLDqiHCzmIM9CVgOmtJeTyBD7Muz/j0TQiehkBM41p0DOgjJhBhI5dip+Rq7VMnHkNFhu0czVhLQyVVeAhNuJ50xwdjJHvSKmOR6/vJ61D40Dbt3UTwWhbvSqGbmC625wybB4z/kGc7A2E2O1qOBbM9x0xeWK9pC0sXmW8PIusvibcV+THv9jLvpN0XXt/Huq1ayPNVBu7JyDS6HMf1CQHFnulC+PHk5OSgWPBLe7YvWntfy+lemjPeu7K1aywn8B8uvxu+S/EdNnAAX1dAxIHSOIqVNoTFwvUL0NgyXLC+0uh593wD7j1lLVb5Bshw5cpGP+Pp7CTeLO3FE9/4uusmj0YqtoLuNv26Gk3+9zKIw46w2EvpXd7xciT4jhF93uZxb+joFRZ/YYK54SCc7zYkHLE=","previous":null,"updated":"0b8083bfc2526af175e40f5dc328e69a0dcd22e5b712151d55dede9b47678407"},"execution/mt5_connection.py":{"payload":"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","previous":"9b4c6d194c80ea1a323e6b11f8bb39f207e47ef8e6a309de68b09a7b77612301","updated":"e1e81a965ad6054e239e360b692fd8533b48e913cdc843e13fd3d11a59165d2a"},"tests/test_ftmo_broker_clock.py":{"payload":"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","previous":null,"updated":"8811eb8989bd38e286e85b1598bf0ceabfd9d49f6a01f275beb4f2ea30b9859b"}}''')


def digest(path):
    # Normalize CRLF because copies may have been saved by a Windows editor.
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mt5_clock_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def repair(root):
    root = root.resolve()
    for required in ("main.py", "nasdaq_config.py", "tests/test_compatibility_fixes.py", "execution/mt5_connection.py"):
        if not (root / required).is_file():
            raise RuntimeError("Put this file inside your existing, already-repaired nasdaq_live_bot folder beside main.py")
    changes = []
    for relative, data in FILES.items():
        path = root / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise RuntimeError("Unsafe project path: " + relative)
        new = zlib.decompress(base64.b64decode(data["payload"], validate=True))
        if hashlib.sha256(new).hexdigest() != data["updated"]:
            raise RuntimeError("Embedded repair checksum mismatch: " + relative)
        if relative.endswith(".py"):
            compile(new, relative, "exec")
        current = path.read_bytes() if path.exists() else None
        if current is not None and digest(path) == data["updated"]:
            continue
        if data["previous"] is None:
            if current is not None:
                raise RuntimeError("STOP: additional file already exists with different contents: " + relative)
        elif current is None or digest(path) != data["previous"]:
            raise RuntimeError("STOP: unrecognized changes in " + relative + "; nothing changed. Send this message to support.")
        changes.append((relative, path, current, new))
    if changes:
        backups = root / "_repair_backups"
        if backups.is_symlink() or not backups.resolve().is_relative_to(root):
            raise RuntimeError("Backup path is unsafe")
        location = backups / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_ftmo_" + uuid.uuid4().hex[:8])
        location.mkdir(parents=True, exist_ok=False)
        manifest = {}
        for relative, path, current, new in changes:
            if current is not None:
                saved = location / relative
                saved.parent.mkdir(parents=True, exist_ok=True)
                saved.write_bytes(current)
            manifest[relative] = {"had_file": current is not None,
                                  "before": hashlib.sha256(current).hexdigest() if current is not None else None,
                                  "after": hashlib.sha256(new).hexdigest()}
        (location / "repair_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        written = []
        try:
            for relative, path, current, new in changes:
                atomic_write(path, new)
                written.append((path, current))
                print("Updated:", relative, flush=True)
        except BaseException:
            for path, old in reversed(written):
                try:
                    if old is None: path.unlink(missing_ok=True)
                    else: atomic_write(path, old)
                except Exception as error:
                    print("RESTORE ERROR:", error, file=sys.stderr)
            raise
        print("Backups saved:", location, flush=True)
    else:
        print("FTMO broker-clock repair is already installed.", flush=True)
    print("Your account settings, strategy parameters and trading database were not modified.", flush=True)


def check(root):
    for command in ([sys.executable, "-m", "pytest", "-q"],
                    [sys.executable, "simulate_demo.py"]):
        print("\nOFFLINE:", " ".join(command), flush=True)
        if subprocess.run(command, cwd=str(root), check=False).returncode:
            raise RuntimeError("Offline checks failed; do not start the bot. Send the error output.")
    print("\nFTMO TIME REPAIR TESTS PASSED - bot NOT started; MT5 NOT tested.", flush=True)
    print("NEXT: with your FTMO DEMO hedging account open and quotes moving, run:", flush=True)
    print(r".venv\Scripts\python.exe main.py --check", flush=True)
    print("Do NOT run --run unless the read-only check passes.", flush=True)


def main():
    root = Path(__file__).resolve().parent
    print("FTMO-Demo timestamp repair; keep bot STOPPED. No terminal connection is made.", flush=True)
    try:
        repair(root)
        check(root)
        return 0
    except Exception as error:
        print("\nSTOP:", str(error), file=sys.stderr, flush=True)
        print("Do not start the bot.", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("\nStopped by user. Do not start until checks pass.", file=sys.stderr)
        return 130

if __name__ == "__main__":
    raise SystemExit(main())
