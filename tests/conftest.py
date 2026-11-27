import os, sys
import numpy as np
import pandas as pd
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_ADVISOR_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def make_prices(n=600, drift=0.0008, vol=0.01, seed=1, start=100.0, volume=1_000_000):
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, vol, n)
    close = start * np.exp(np.cumsum(r))
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=n)
    high = close * (1 + np.abs(rng.normal(0, vol / 2, n)))
    low = close * (1 - np.abs(rng.normal(0, vol / 2, n)))
    open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, vol / 4, n))
    return pd.DataFrame({"Open": open_, "High": np.maximum(high, np.maximum(open_, close)), "Low": np.minimum(low, np.minimum(open_, close)),
                         "Close": close, "Volume": rng.integers(volume // 2, volume * 2, n).astype(float)}, index=idx)


@pytest.fixture
def prices():
    return make_prices
