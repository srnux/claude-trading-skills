"""Tests for auto-filling 50DMA breadth and put/call when the CLI omits them."""

from datetime import date
from types import SimpleNamespace

from market_top_detector import parse_arguments, resolve_auto_inputs

AS_OF = date(2026, 12, 8)


def _reading(value, day="2026-12-07", fresh=True, days_old=1, source="TraderMonty CSV"):
    return {"value": value, "date": day, "is_fresh": fresh, "days_old": days_old, "source": source}


def _args(**overrides):
    base = dict(
        breadth_200dma=None,
        breadth_200dma_date=None,
        breadth_50dma=None,
        breadth_50dma_date=None,
        put_call=None,
        put_call_date=None,
        no_auto_breadth=False,
        no_auto_put_call=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _snapshot(**_kw):
    return {"200dma": _reading(60.2), "50dma": _reading(61.75)}


def _put_call(**_kw):
    return _reading(0.6, source="Cboe daily market statistics")


def _fail(**_kw):
    raise AssertionError("fetch must not be called")


def test_auto_fills_50dma_and_put_call_with_dates():
    res = resolve_auto_inputs(_args(), AS_OF, fetch_snapshot=_snapshot, fetch_put_call=_put_call)

    assert res["breadth_200dma"] == {"value": 60.2, "source": "auto", "date": "2026-12-07"}
    assert res["breadth_50dma"] == {"value": 61.75, "source": "auto", "date": "2026-12-07"}
    assert res["put_call"] == {"value": 0.6, "source": "auto", "date": "2026-12-07"}


def test_cli_values_win_and_skip_fetches():
    args = _args(
        breadth_200dma=55.0,
        breadth_200dma_date="2026-12-05",
        breadth_50dma=48.0,
        breadth_50dma_date="2026-12-05",
        put_call=0.8,
        put_call_date="2026-12-05",
    )
    res = resolve_auto_inputs(args, AS_OF, fetch_snapshot=_fail, fetch_put_call=_fail)

    assert res["breadth_200dma"] == {"value": 55.0, "source": "cli", "date": "2026-12-05"}
    assert res["breadth_50dma"] == {"value": 48.0, "source": "cli", "date": "2026-12-05"}
    assert res["put_call"] == {"value": 0.8, "source": "cli", "date": "2026-12-05"}


def test_cli_50dma_kept_when_only_200dma_is_auto():
    args = _args(breadth_50dma=48.0, breadth_50dma_date="2026-12-05")
    res = resolve_auto_inputs(args, AS_OF, fetch_snapshot=_snapshot, fetch_put_call=_put_call)

    assert res["breadth_200dma"]["source"] == "auto"
    assert res["breadth_50dma"] == {"value": 48.0, "source": "cli", "date": "2026-12-05"}


def test_opt_out_flags_disable_fetches():
    args = _args(no_auto_breadth=True, no_auto_put_call=True)
    res = resolve_auto_inputs(args, AS_OF, fetch_snapshot=_fail, fetch_put_call=_fail)

    for key in ("breadth_200dma", "breadth_50dma", "put_call"):
        assert res[key] == {"value": None, "source": None, "date": None}


def test_failed_fetch_leaves_input_missing():
    res = resolve_auto_inputs(
        _args(),
        AS_OF,
        fetch_snapshot=lambda **_kw: {"200dma": None, "50dma": None},
        fetch_put_call=lambda **_kw: None,
    )

    for key in ("breadth_200dma", "breadth_50dma", "put_call"):
        assert res[key] == {"value": None, "source": None, "date": None}


def test_fetchers_receive_as_of_date():
    seen = {}

    def snap(**kw):
        seen["snap"] = kw.get("as_of_date")
        return {"200dma": None, "50dma": None}

    def pc(**kw):
        seen["pc"] = kw.get("as_of_date")
        return None

    resolve_auto_inputs(_args(), AS_OF, fetch_snapshot=snap, fetch_put_call=pc)

    assert seen == {"snap": AS_OF, "pc": AS_OF}


def test_cli_parses_no_auto_put_call_flag():
    args = parse_arguments(["--no-auto-put-call"])
    assert args.no_auto_put_call is True
    assert parse_arguments([]).no_auto_put_call is False
