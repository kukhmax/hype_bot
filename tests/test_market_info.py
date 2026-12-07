import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("mi", Path(__file__).resolve().parent.parent / "scripts" / "market_info.py")


def load():
    import sys
    sys.argv = ["x"]
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_flatten_and_filter():
    m = load()
    entry = {"name": "STABLE-USD", "status": "ACTIVE",
             "tradingConfig": {"minOrderSize": "10", "maxLeverage": "5", "minPriceChange": "0.0001"},
             "marketStats": {"markPrice": "1", "dailyVolume": "5"}, "list": [1]}
    r = m.relevant(entry)
    assert r == {"status": "ACTIVE", "tradingConfig.minOrderSize": "10", "tradingConfig.maxLeverage": "5",
                 "tradingConfig.minPriceChange": "0.0001"}
