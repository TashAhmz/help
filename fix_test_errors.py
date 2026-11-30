#!/usr/bin/env python3
r"""Repair the delivered Nasdaq DEMO bot's test timestamps and Windows lock.

Save beside main.py and run with the existing project virtual environment:
    .venv\Scripts\python.exe fix_test_errors.py

Only the five explicitly embedded files are changed. Originals are backed up.
Configuration, databases and strategy/risk/execution files are not modified.
The script runs offline tests and a simulation. It NEVER starts the trading bot.
It makes no network requests and does not install packages.
"""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
import uuid

FILES = {'tests/conftest.py': {'original_sha256': 'd9f3e6fa9b4f24dcdd2e599db182a0ad725cd915deb0127c2a90657f2175deee', 'text': 'from types import SimpleNamespace\nfrom datetime import timedelta\nimport numpy as np\nimport pandas as pd\nimport pytest\nimport nasdaq_config\nfrom tests.fake_mt5 import FakeMT5\nfrom execution.mt5_connection import MT5Connection\nfrom storage.database import Database\nfrom strategy.sessions import Sessions\nfrom strategy.liquidity_sweep import detect\nfrom engine import Engine\n\nclass QuietAlerts:\n    def __init__(self, db): self.db = db; self.messages = []\n    def emit(self, level, kind, message, data=None, **kwargs):\n        self.messages.append((level, kind, message))\n        self.db.event(level, kind, message, data)\n\n\ndef signal_frame(close_time, *, short=False, n=100):\n    idx = pd.date_range(end=pd.Timestamp(close_time)-pd.Timedelta(minutes=5), periods=n, freq="5min", tz="UTC")\n    df = pd.DataFrame({"open":100.0, "high":101.0, "low":99.0, "close":100.0,\n                       "tick_volume":100, "spread":10, "real_volume":0}, index=idx)\n    df.loc[idx[-1], ["open", "high", "low", "close"]] = ([100.7,101.5,100.0,100.2] if short else [99.3,100.0,98.5,99.8])\n    return df\n\n\ndef set_rates(api, closed, current=None):\n    if current is None: current = closed.index[-1] + pd.Timedelta(minutes=5)\n    forming = closed.iloc[[-1]].copy()\n    forming.index = pd.DatetimeIndex([current])\n    forming.loc[:, ["open", "high", "low", "close"]] = [100.0, 101.0, 99.0, 100.0]\n    frame = pd.concat([closed, forming])\n    frame.insert(0, "time", frame.index.as_unit("s").astype("int64"))\n    api.rates = frame.to_records(index=False)\n\n@pytest.fixture\ndef h(tmp_path):\n    c = SimpleNamespace(**{k: getattr(nasdaq_config, k) for k in dir(nasdaq_config) if k.isupper()})\n    c.DEMO_SERVER_ALLOWLIST = ("UnitTest-Demo",)\n    c.EXPECTED_ACCOUNT_LOGIN = 123456\n    c.COMMISSION_CONFIRMED = True\n    c.BROKER_HOURS_CONFIRMED = True\n    c.MAX_SPREAD_PRICE = 1.0\n    c.STATE_DIR = tmp_path\n    c.LOG_DIR = tmp_path / "logs"\n    c.DATABASE_PATH = tmp_path / "state.sqlite3"\n    c.NO_ENTRY_DATES = ()\n    c.EARLY_FLAT_DATES = {}\n    api = FakeMT5()\n    g = MT5Connection(api, c, armed=True, clock=lambda: api.now)\n    g.connect()\n    db = Database(c.DATABASE_PATH)\n    db.bind(g.verify(), c)\n    sessions = Sessions(c)\n    alerts = QuietAlerts(db)\n    engine = Engine(g, db, c, sessions, alerts)\n    frame = signal_frame(api.now.replace(second=0, microsecond=0))\n    signal = detect(frame, c, sessions)\n    set_rates(api, frame)\n    obj = SimpleNamespace(c=c, api=api, g=g, db=db, sessions=sessions, alerts=alerts,\n                          engine=engine, frame=frame, signal=signal, tmp=tmp_path)\n    engine.risk.refresh(api.now)\n    yield obj\n    db.close()\n\n\ndef execute(h, signal=None):\n    signal = signal or h.signal\n    h.db.register_signal(signal, h.c.MAX_SIGNALS_PER_DAY)\n    return h.engine.executor.execute(signal, h.api.now)\n'}, 'simulate_demo.py': {'original_sha256': 'f99087b7eeec82b44d6981e5bf356d5129f8223f37920ed015a818a8031458c6', 'text': '"""Offline integration smoke test. Uses FakeMT5 ONLY; never loads MetaTrader5."""\nfrom __future__ import annotations\nimport argparse\nimport json\nfrom datetime import timedelta\nfrom pathlib import Path\nfrom tempfile import TemporaryDirectory\nfrom types import SimpleNamespace\nimport pandas as pd\nimport nasdaq_config\nfrom tests.fake_mt5 import FakeMT5\nfrom execution.mt5_connection import MT5Connection\nfrom storage.database import Database\nfrom strategy.sessions import Sessions\nfrom engine import Engine\n\nclass Alerts:\n    def __init__(self, db): self.db = db\n    def emit(self, level, kind, message, data=None, **kwargs):\n        self.db.event(level, kind, message, data)\n\n\ndef rates(api, close, sweep=False):\n    idx = pd.date_range(end=pd.Timestamp(close)-pd.Timedelta(minutes=5), periods=100, freq="5min", tz="UTC")\n    frame = pd.DataFrame({"open":100.0,"high":101.0,"low":99.0,"close":100.0,\n                          "tick_volume":100,"spread":10,"real_volume":0}, index=idx)\n    if sweep:\n        frame.loc[idx[-1],["open","high","low","close"]] = [99.3,100.0,98.5,99.8]\n    forming = pd.DataFrame({"open":[100.0],"high":[101.0],"low":[99.0],"close":[100.0],\n                            "tick_volume":[1],"spread":[10],"real_volume":[0]},index=pd.DatetimeIndex([close]))\n    frame = pd.concat([frame,forming])\n    frame.insert(0,"time",frame.index.as_unit("s").astype("int64"))\n    api.rates = frame.to_records(index=False)\n\n\ndef simulate():\n    with TemporaryDirectory(prefix="nasdaq_mock_") as tmp:\n        c = SimpleNamespace(**{k:getattr(nasdaq_config,k) for k in dir(nasdaq_config) if k.isupper()})\n        c.DEMO_SERVER_ALLOWLIST=("UnitTest-Demo",)\n        c.EXPECTED_ACCOUNT_LOGIN=123456\n        c.MAX_SPREAD_PRICE=1.0\n        c.COMMISSION_CONFIRMED=c.BROKER_HOURS_CONFIRMED=True\n        api=FakeMT5()\n        gateway=MT5Connection(api,c,armed=True,clock=lambda:api.now)\n        gateway.connect()\n        db=Database(Path(tmp)/"mock.sqlite3")\n        try:\n            db.bind(gateway.verify(),c)\n            engine=Engine(gateway,db,c,Sessions(c),Alerts(db))\n            trace=[]\n            api.set_time(api.now-timedelta(minutes=5))\n            rates(api,api.now.replace(second=0),False)\n            engine.step(api.now)\n            trace.append({"stage":"startup_primed","orders_sent":len(api.sent),"positions":len(api.pos)})\n            api.set_time(api.now+timedelta(minutes=5))\n            rates(api,api.now.replace(second=0),True)\n            engine.step(api.now)\n            assert len(api.pos)==1\n            p=api.pos[0]\n            trace.append({"stage":"closed_candle_demo_fill","orders_sent":len(api.sent),"positions":1,\n                          "entry":p.price_open,"sl":p.sl,"tp":p.tp,"volume":p.volume,\n                          "four_r_target_verified":abs(p.tp-(p.price_open+4*(p.price_open-p.sl)))<=.005001})\n            engine.step(api.now)\n            assert len(api.sent)==1\n            trace.append({"stage":"same_bar_not_replayed","orders_sent":len(api.sent)})\n            api.set_time(api.now.replace(hour=21,minute=0,second=0))\n            rates(api,api.now,False)\n            engine.step(api.now)\n            assert not api.pos\n            trade=dict(db.conn.execute("SELECT * FROM trades").fetchone())\n            assert trade["state"]=="CLOSED"\n            trace.append({"stage":"16_00_new_york_force_flat","positions":0,"state":trade["state"],"exit_reason":trade["exit_reason"]})\n            return {"environment":"OFFLINE SYNTHETIC MOCK ONLY - NOT BROKER OR HISTORICAL PERFORMANCE",\n                    "live_terminal_accessed":False,"success":True,"trace":trace}\n        finally:\n            db.close();gateway.shutdown()\n\nif __name__=="__main__":\n    parser=argparse.ArgumentParser(description=__doc__)\n    parser.add_argument("--output",type=Path)\n    args=parser.parse_args()\n    result=simulate()\n    text=json.dumps(result,indent=2)\n    if args.output:\n        args.output.parent.mkdir(parents=True,exist_ok=True)\n        args.output.write_text(text+"\\n",encoding="utf-8")\n    print(text)\n'}, 'storage/instance_lock.py': {'original_sha256': 'e5254de483558f9afaf05f36547e8730e6d261ea8fd4b2c3afc236eca0e057ba', 'text': '"""OS-released single-instance lock, shared across project copies on this PC."""\nfrom pathlib import Path\nfrom typing import BinaryIO\nimport hashlib\nimport os\nimport tempfile\nfrom core import SafetyError\n\n_IS_WINDOWS = os.name == "nt"\n\n\nclass InstanceLock:\n    def __init__(self, identity: str):\n        digest = hashlib.sha256(identity.encode()).hexdigest()[:24]\n        self.path = Path(tempfile.gettempdir()) / f"nasdaq_demo_{digest}.lock"\n        self.handle: BinaryIO | None = None\n\n    def __enter__(self):\n        if self.handle is not None:\n            raise SafetyError("This instance-lock object is already holding a lock")\n        try:\n            # Do not read, write or truncate the lock file. On Windows another\n            # owner\'s byte-range lock can deny those operations before locking()\n            # is reached. Locking one byte beyond EOF is supported, so an empty\n            # file is sufficient. Keep the path stable across bot versions.\n            self.handle = open(self.path, "a+b", buffering=0)\n            self.handle.seek(0)\n            if _IS_WINDOWS:\n                import msvcrt\n                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)\n            else:\n                import fcntl\n                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n        except OSError as exc:\n            self._close()\n            raise SafetyError(\n                "Cannot acquire the single-instance lock. Another bot for this "\n                "account/magic may already be running on this PC, or the lock "\n                "file is inaccessible. Do not bypass this check."\n            ) from exc\n        except BaseException:\n            self._close()\n            raise\n        return self\n\n    def _close(self):\n        handle, self.handle = self.handle, None\n        if handle is not None:\n            handle.close()\n\n    def __exit__(self, *args):\n        handle, self.handle = self.handle, None\n        if handle is None:\n            return\n        try:\n            handle.seek(0)\n            if _IS_WINDOWS:\n                import msvcrt\n                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)\n            else:\n                import fcntl\n                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)\n        finally:\n            # Closing also releases the OS lock if explicit unlocking failed.\n            handle.close()\n        # Never unlink: another process may already have opened this same file.\n'}, 'tests/test_compatibility_fixes.py': {'original_sha256': None, 'text': '"""Regression tests for datetime units and the Windows lock acquisition path.\n\nWindows API doubles below test control flow, not the real Windows kernel.\nThe subprocess test also runs against the actual platform when run on Windows.\n"""\nfrom datetime import timedelta\nfrom pathlib import Path\nfrom types import SimpleNamespace\nimport builtins\nimport errno\nimport os\nimport subprocess\nimport sys\n\nimport numpy as np\nimport pandas as pd\nimport pytest\n\nfrom core import SafetyError\nfrom simulate_demo import rates, simulate\nimport storage.instance_lock as lock_module\nfrom storage.instance_lock import InstanceLock\nfrom tests.conftest import set_rates\nfrom tests.fake_mt5 import FakeMT5\n\nROOT = Path(__file__).resolve().parents[1]\n\n\ndef force_concat_unit(monkeypatch, unit):\n    original_concat = pd.concat\n\n    def concat_with_unit(*args, **kwargs):\n        result = original_concat(*args, **kwargs)\n        if isinstance(result.index, pd.DatetimeIndex):\n            result.index = result.index.as_unit(unit)\n        return result\n\n    monkeypatch.setattr(pd, "concat", concat_with_unit)\n\n\n@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])\n@pytest.mark.parametrize("tz", ["UTC", "America/New_York"])\ndef test_fixture_emits_correct_epoch_seconds_in_each_unit(h, monkeypatch, unit, tz):\n    force_concat_unit(monkeypatch, unit)\n    frame = h.frame.copy()\n    frame.index = frame.index.tz_convert(tz).as_unit(unit)\n    forming_time = frame.index[-1] + pd.Timedelta(minutes=5)\n    set_rates(h.api, frame, forming_time)\n    expected = [int(t.timestamp()) for t in frame.index] + [int(forming_time.timestamp())]\n    assert list(h.api.rates["time"]) == expected\n    assert (np.diff(h.api.rates["time"]) == 300).all()\n    current, closed = h.engine.market.snapshot(h.api.now)\n    assert current == h.signal.close_time\n    assert closed.index[-1].to_pydatetime() == h.signal.candle_time\n    assert not closed.index.has_duplicates\n\n\n@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])\ndef test_simulation_emits_correct_epoch_seconds_in_each_unit(monkeypatch, unit):\n    force_concat_unit(monkeypatch, unit)\n    api = FakeMT5()\n    close = api.now.replace(second=0, microsecond=0)\n    rates(api, close, sweep=True)\n    expected = [int((close - timedelta(minutes=5 * n)).timestamp()) for n in range(100, -1, -1)]\n    assert list(api.rates["time"]) == expected\n    assert (np.diff(api.rates["time"]) == 300).all()\n\n\n@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])\ndef test_offline_cycle_with_each_datetime_unit(monkeypatch, unit):\n    force_concat_unit(monkeypatch, unit)\n    result = simulate()\n    assert result["success"] is True\n    assert result["live_terminal_accessed"] is False\n    assert result["trace"][-1]["positions"] == 0\n\n\nclass NoReadWriteHandle:\n    """Make any attempted read/write fail, as an already-locked Windows byte can."""\n    def __init__(self, real_handle):\n        self.real = real_handle\n\n    def seek(self, *args):\n        return self.real.seek(*args)\n\n    def fileno(self):\n        return self.real.fileno()\n\n    def close(self):\n        self.real.close()\n\n    @property\n    def closed(self):\n        return self.real.closed\n\n    def read(self, *args):\n        raise AssertionError("Lock acquisition must not read the locked byte")\n\n    def write(self, *args):\n        raise AssertionError("Lock acquisition must not write the locked byte")\n\n\ndef windows_double(monkeypatch, *, deny_acquire=False, deny_release=False):\n    calls = []\n    handles = []\n\n    def open_guarded(*args, **kwargs):\n        wrapped = NoReadWriteHandle(builtins.open(*args, **kwargs))\n        handles.append(wrapped)\n        return wrapped\n\n    def locking(fd, mode, nbytes):\n        position = os.lseek(fd, 0, os.SEEK_CUR)\n        calls.append((mode, nbytes, position))\n        assert position == 0\n        assert nbytes == 1\n        if (mode == 2 and deny_acquire) or (mode == 0 and deny_release):\n            raise PermissionError(errno.EACCES, "Simulated Windows byte-range lock denial")\n\n    monkeypatch.setattr(lock_module, "_IS_WINDOWS", True)\n    monkeypatch.setattr(lock_module, "open", open_guarded, raising=False)\n    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking))\n    return calls, handles\n\n\n@pytest.mark.parametrize("contents", [b"", b"0"])\ndef test_windows_path_never_reads_or_writes_lock_file(tmp_path, monkeypatch, contents):\n    lock = InstanceLock(str(tmp_path))\n    lock.path = tmp_path / "instance.lock"\n    lock.path.write_bytes(contents)\n    calls, handles = windows_double(monkeypatch)\n    with lock:\n        assert lock.handle is not None\n    assert calls == [(2, 1, 0), (0, 1, 0)]\n    assert handles[0].closed\n    assert lock.handle is None\n    assert lock.path.read_bytes() == contents\n\n\ndef test_windows_contention_is_safetyerror_and_closes_handle(tmp_path, monkeypatch):\n    lock = InstanceLock(str(tmp_path))\n    lock.path = tmp_path / "instance.lock"\n    calls, handles = windows_double(monkeypatch, deny_acquire=True)\n    with pytest.raises(SafetyError, match="single-instance lock") as error:\n        with lock:\n            pytest.fail("Contending instance must not enter")\n    assert isinstance(error.value.__cause__, PermissionError)\n    assert calls == [(2, 1, 0)]\n    assert handles[0].closed\n    assert lock.handle is None\n\n\ndef test_windows_unlock_error_still_closes_handle(tmp_path, monkeypatch):\n    lock = InstanceLock(str(tmp_path))\n    lock.path = tmp_path / "instance.lock"\n    calls, handles = windows_double(monkeypatch, deny_release=True)\n    with pytest.raises(PermissionError):\n        with lock:\n            pass\n    assert calls == [(2, 1, 0), (0, 1, 0)]\n    assert handles[0].closed\n    assert lock.handle is None\n\n\ndef test_windows_body_exception_releases_lock(tmp_path, monkeypatch):\n    lock = InstanceLock(str(tmp_path))\n    lock.path = tmp_path / "instance.lock"\n    calls, handles = windows_double(monkeypatch)\n    with pytest.raises(ValueError, match="body failure"):\n        with lock:\n            raise ValueError("body failure")\n    assert calls == [(2, 1, 0), (0, 1, 0)]\n    assert handles[0].closed\n    assert lock.handle is None\n\n\ndef test_lock_open_permission_error_fails_closed(tmp_path, monkeypatch):\n    lock = InstanceLock(str(tmp_path))\n\n    def denied_open(*args, **kwargs):\n        raise PermissionError(errno.EACCES, "Simulated permission failure")\n\n    monkeypatch.setattr(lock_module, "open", denied_open, raising=False)\n    with pytest.raises(SafetyError, match="single-instance lock"):\n        with lock:\n            pytest.fail("Must not enter without a lock")\n    assert lock.handle is None\n\n\ndef test_reentering_same_lock_keeps_original_lock(tmp_path):\n    lock = InstanceLock(str(tmp_path))\n    lock.path = tmp_path / "instance.lock"\n    with lock:\n        original = lock.handle\n        with pytest.raises(SafetyError, match="already holding"):\n            lock.__enter__()\n        assert lock.handle is original\n        contender = InstanceLock(str(tmp_path))\n        contender.path = lock.path\n        with pytest.raises(SafetyError):\n            with contender:\n                pytest.fail("Original lock was lost")\n    with lock:\n        pass\n\n\ndef test_lock_blocks_separate_process_then_allows_it_after_release(tmp_path):\n    identity = "repair-subprocess-" + str(tmp_path)\n    code = (\n        "import sys\\n"\n        "from core import SafetyError\\n"\n        "from storage.instance_lock import InstanceLock\\n"\n        "try:\\n"\n        "    with InstanceLock(sys.argv[1]):\\n"\n        "        pass\\n"\n        "except SafetyError:\\n"\n        "    sys.exit(23)\\n"\n    )\n    env = os.environ.copy()\n    env["PYTHONPATH"] = str(ROOT)\n    command = [sys.executable, "-c", code, identity]\n    with InstanceLock(identity):\n        blocked = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)\n        assert blocked.returncode == 23, blocked.stdout + blocked.stderr\n    allowed = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)\n    assert allowed.returncode == 0, allowed.stdout + allowed.stderr\n\n\ndef test_different_identities_can_hold_locks_at_once(tmp_path):\n    with InstanceLock("first-" + str(tmp_path)):\n        with InstanceLock("second-" + str(tmp_path)):\n            pass\n'}, 'docs/COMPATIBILITY_FIX.md': {'original_sha256': None, 'text': "# Compatibility repair: 30 November 2026\n\n## What was reported\n\nThe user's Windows test run reported 8 failures and 141 passes. Seven failures\ninvolved mock candle timestamps showing 1970-01-21 18:54:12 UTC and duplicate-bar\nvalidation. The remaining failure was PermissionError when a second instance\nread the first byte of the already-locked file.\n\n## Changes\n\n- tests/conftest.py: convert the mock candle index explicitly to seconds before\n  casting to integers, rather than assuming its integer representation is in\n  nanoseconds.\n- simulate_demo.py: apply the same correction to offline simulation data.\n- storage/instance_lock.py: acquire the original OS lock without reading or\n  writing the locked region; handle open/acquisition errors as SafetyError;\n  close failed handles; explicitly unlock and close on exit; reject accidental\n  reentry of the same lock object. The lock pathname remains compatible with\n  the original version. Duplicate-instance protection is not disabled.\n- tests/test_compatibility_fixes.py: 25 additional regression cases covering\n  seconds/milliseconds/microseconds/nanoseconds, UTC/New York, offline cycles,\n  Windows API control flow via doubles, handle cleanup, and a real separate-\n  process lock test on the platform running the tests.\n\nThe repair does not change nasdaq_config.py, strategy modules, risk checks,\nexecution code, market-data validation, account settings, or runtime databases.\nIt does not delete or bypass safety checks, install packages, connect to MT5,\nplace orders, or start the bot.\n\n## Evidence from the repair environment\n\nEnvironment: Linux, CPython 3.13.5, pandas 2.2.3, numpy 2.3.5, pytest 9.0.2.\nOriginal full suite: 149 passed in 3.62s.\nOriginal delivered tests rerun with concatenated datetime indexes forced to\nmicrosecond storage: 7 failed, 8 passed in 0.52s. This reproduced all seven\nreported timestamp-related failures and the exact 1970 timestamp in the log.\nPatched full suite: 174 passed in 5.18s.\nSame microsecond-storage reproduction after repair: 15 passed in 0.46s.\nPatched standalone offline simulation: success=true; live_terminal_accessed=false;\nmock startup -> one protected mock fill -> no duplicate -> force-flat confirmed.\n\nLimitations: no native Windows environment, no MT5 terminal, and no broker were\navailable here. Windows-specific API behavior was tested with doubles, not the\nWindows kernel. pandas 3.x could not be installed because this runtime could not\nreach the package index; multi-resolution behavior was explicitly exercised in\npandas 2.2.3. The user's exact pandas version was not included in the error log.\nThe repair script prints the user's installed versions and runs the complete\nsuite and the offline simulation locally. A local successful run is required.\n\nHistorical delivery reports elsewhere in docs describe the original package;\nthey are not verification of this repair or of native Windows operation.\n\n## Applying the repair\n\nKeep the bot stopped. Save fix_test_errors.py in the existing nasdaq_live_bot\nfolder, next to main.py. From that folder in Windows Command Prompt run:\n\n    .venv\\Scripts\\python.exe fix_test_errors.py\n\nThe script first checks that the affected files match the delivered originals\n(or are already patched), then backs up existing affected files under\n_repair_backups. It refuses to overwrite unrecognised edits. It applies the\nrepair and runs the test suite followed by the offline simulation. It does not\nstart the bot. If any check fails, do not start the bot; send the final error.\n\n## Primary documentation checked\n\npandas: datetime resolution and explicit conversion\nhttps://pandas.pydata.org/docs/whatsnew/v3.0.0.html\nhttps://pandas.pydata.org/docs/reference/api/pandas.DatetimeIndex.as_unit.html\n\nPython: msvcrt.locking, non-blocking acquisition, regions beyond end of file\nhttps://docs.python.org/3.13/library/msvcrt.html\n\nMicrosoft: exclusive locks deny other handles read/write access; locking past\nend of file is permitted\nhttps://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-lockfileex\n"}}


def normalise(raw: bytes) -> str:
    return raw.decode("utf-8").replace("\r\n", "\n")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".nasdaq_repair_", dir=str(path.parent))
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def apply_repair(root: Path) -> Path | None:
    root = root.resolve()
    for required in ("main.py", "nasdaq_config.py", "pytest.ini", "tests/conftest.py"):
        if not (root / required).is_file():
            raise RuntimeError(
                "Place fix_test_errors.py inside your existing nasdaq_live_bot "
                "folder, next to main.py, and run it again."
            )
    changes = []
    # Validate everything before changing any file. Do not overwrite user edits.
    for relative, item in FILES.items():
        path = root / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise RuntimeError("Refusing a path outside the project: " + relative)
        text = item["text"]
        if relative.endswith(".py"):
            compile(text, relative, "exec")
        before = path.read_bytes() if path.exists() else None
        if before is not None:
            canonical = normalise(before)
            if canonical == text:
                continue
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if item["original_sha256"] is None or digest != item["original_sha256"]:
                raise RuntimeError(
                    "STOP: " + relative + " differs from the supplied version. "
                    "No files were changed. Send this message so your edits can be preserved."
                )
        elif item["original_sha256"] is not None:
            raise RuntimeError("Required original file is missing: " + relative)
        changes.append((relative, path, before, text.encode("utf-8")))
    if not changes:
        print("Repair is already installed. Running the checks again.", flush=True)
        return None

    backup_base = root / "_repair_backups"
    if backup_base.is_symlink() or not backup_base.resolve().is_relative_to(root):
        raise RuntimeError("Backup directory must be inside the project.")
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    backup = backup_base / name
    backup.mkdir(parents=True, exist_ok=False)
    manifest = {}
    for relative, path, before, after in changes:
        if before is not None:
            saved = backup / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(before)
        manifest[relative] = {
            "existed_before": before is not None,
            "old_sha256": hashlib.sha256(before).hexdigest() if before is not None else None,
            "new_sha256": hashlib.sha256(after).hexdigest(),
        }
    (backup / "repair_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    applied = []
    try:
        for relative, path, before, after in changes:
            atomic_write(path, after)
            applied.append((path, before))
            print("Updated: " + relative, flush=True)
    except BaseException:
        restoration_errors = []
        for path, before in reversed(applied):
            try:
                if before is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, before)
            except OSError as error:
                restoration_errors.append(str(path) + ": " + str(error))
        print("Repair interrupted. Original affected files are saved in: " + str(backup), flush=True)
        if restoration_errors:
            print("Some files could not be restored: " + "; ".join(restoration_errors), flush=True)
        raise
    print("Backup: " + str(backup), flush=True)
    print("Your settings, strategy, risk checks and runtime database were not changed.", flush=True)
    return backup


def run_checks(root: Path) -> int:
    print("\nPython: " + sys.version.split()[0] + " | Platform: " + sys.platform, flush=True)
    for distribution in ("pandas", "numpy", "pytest"):
        try:
            version = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            print("Missing dependency: " + distribution + ". Use your existing .venv Python.", flush=True)
            return 2
        print(distribution + ": " + version, flush=True)
    stages = [
        ("Running offline tests", [sys.executable, "-m", "pytest", "-q"]),
        ("Running offline demo simulation (no MT5 connection)", [sys.executable, "simulate_demo.py"]),
    ]
    for label, command in stages:
        print("\n" + label + "...", flush=True)
        result = subprocess.run(command, cwd=str(root), check=False)
        if result.returncode != 0:
            print("\nCHECK FAILED. Do not start the bot. Send the final error output.", flush=True)
            return 1
    print("\nREPAIR CHECKS PASSED - bot has NOT been started.", flush=True)
    print("These were offline checks, not a broker connection or demo-order test.", flush=True)
    return 0


def main() -> int:
    root = Path(__file__).resolve().parent
    print("Nasdaq DEMO bot compatibility repair", flush=True)
    print("Keep the trading bot stopped while this repair and its tests run.", flush=True)
    print("This repair does not connect to MT5 or place trades.\n", flush=True)
    try:
        apply_repair(root)
        return run_checks(root)
    except KeyboardInterrupt:
        print("\nInterrupted. Do not start the bot until repair checks pass.", flush=True)
        return 130
    except Exception as error:
        print("\nSTOP: " + str(error), flush=True)
        print("Do not start the bot. Send this message for help.", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
