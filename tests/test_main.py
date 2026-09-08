"""主程序入口属性测试。"""

import sys
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import patch

import pytest
from hypothesis import given, settings as h_settings
from hypothesis import strategies as st

# 预先导入 main 模块，避免在 @given 循环中重复导入
import main as main_module


def _patch_all_strategies(stack: ExitStack) -> None:
    """将 main 模块中全部策略类 patch 掉，避免真实执行。

    注意：main.py 当前只启用 ZGeV7Strategy（旧策略已注释停用），但 patch 全部
    历史策略类以兼容恢复启用的场景；新增策略类时必须同步加进来。
    """
    for name in ["MaVolumeStrategy", "TurtleTradeStrategy", "HighTightFlagStrategy",
                 "LimitUpShakeoutStrategy", "UptrendLimitDownStrategy", "RpsBreakoutStrategy",
                 "PrivatePlacementStrategy", "ZGeStrategy", "ZGeV7Strategy"]:
        stack.enter_context(patch.object(main_module, name))


# Feature: sequoia-x-v2, Property 13: 主程序异常以非零退出码终止
@given(error_msg=st.text(min_size=1, max_size=100))
@h_settings(max_examples=30, deadline=None)
def test_main_exits_nonzero_on_exception(error_msg: str) -> None:
    """属性 13：main() 中任意未捕获异常应导致 sys.exit(1)。"""
    # 屏蔽 argparse 读取 pytest 的 sys.argv，并 patch main 模块直接引用的 get_settings
    with patch.object(sys, "argv", ["main.py"]), \
         patch.object(main_module, "get_settings", side_effect=RuntimeError(error_msg)):
        with pytest.raises(SystemExit) as exc_info:
            main_module.main()
        assert exc_info.value.code != 0


# Feature: sequoia-x-v2, Property 14: 交易时段判断
@given(dt=st.datetimes())
@h_settings(max_examples=50)
def test_trading_session_weekend_is_false(dt: datetime) -> None:
    """属性 14：周末任意时间都不是交易时段。"""
    if dt.weekday() >= 5:
        assert main_module._is_trading_session(dt) is False


def test_trading_session_boundaries() -> None:
    """交易时段边界：工作日 9:30-15:00 为交易时段。"""
    # 2026-09-04 是周五（工作日）
    assert main_module._is_trading_session(datetime(2026, 9, 4, 9, 29)) is False
    assert main_module._is_trading_session(datetime(2026, 9, 4, 9, 30)) is True
    assert main_module._is_trading_session(datetime(2026, 9, 4, 12, 0)) is True
    assert main_module._is_trading_session(datetime(2026, 9, 4, 15, 0)) is True
    assert main_module._is_trading_session(datetime(2026, 9, 4, 15, 1)) is False
    # 周六（2026-09-05）
    assert main_module._is_trading_session(datetime(2026, 9, 5, 10, 0)) is False


def test_main_skips_sync_during_trading_hours() -> None:
    """盘中运行时跳过数据拉取，直接执行策略。"""
    with ExitStack() as stack:
        stack.enter_context(patch.object(sys, "argv", ["main.py"]))
        stack.enter_context(patch.object(main_module, "_is_trading_session", return_value=True))
        mock_engine_cls = stack.enter_context(patch.object(main_module, "DataEngine"))
        stack.enter_context(patch.object(main_module, "get_settings"))
        stack.enter_context(patch.object(main_module, "FeishuNotifier"))
        _patch_all_strategies(stack)
        main_module.main()

    mock_engine_cls.return_value.sync_today_bulk.assert_not_called()


def test_main_syncs_after_hours() -> None:
    """收盘后运行时正常拉取数据。"""
    with ExitStack() as stack:
        stack.enter_context(patch.object(sys, "argv", ["main.py"]))
        stack.enter_context(patch.object(main_module, "_is_trading_session", return_value=False))
        mock_engine_cls = stack.enter_context(patch.object(main_module, "DataEngine"))
        stack.enter_context(patch.object(main_module, "get_settings"))
        stack.enter_context(patch.object(main_module, "FeishuNotifier"))
        _patch_all_strategies(stack)
        main_module.main()

    mock_engine_cls.return_value.sync_today_bulk.assert_called_once()
