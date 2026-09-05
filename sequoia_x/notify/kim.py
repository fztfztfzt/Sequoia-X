"""Kim 网关推送模块：通过 C7 KIM 代理网关将选股结果私聊推送至 Kim。

发送者显示为网关绑定的机器人（如「诡秘QA助手」），无法自定义。
"""

import time
from datetime import date

import requests

from sequoia_x.core.config import Settings
from sequoia_x.core.logger import get_logger

logger = get_logger(__name__)

SEND_MSG_PATH = "/openapi_transfer/send_msg"
DEFAULT_TIMEOUT = 10.0


class KimNotifier:
    """Kim 私聊推送器。

    参考 game-watchman/server/Implement/hotfixImpl/c7KimRobot.py：
    POST <gateway>/openapi_transfer/send_msg，send_type=username 私聊。
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @staticmethod
    def _to_xueqiu_code(code: str) -> str:
        """将纯数字代码转为雪球格式：6开头→SH，4/8开头→BJ，其余→SZ。"""
        if code.startswith("6"):
            return f"SH{code}"
        elif code.startswith(("4", "8")):
            return f"BJ{code}"
        return f"SZ{code}"

    @staticmethod
    def _get_stock_names(symbols: list[str]) -> dict[str, str]:
        """查询股票名称（腾讯行情接口），返回 {code: name}。"""
        from sequoia_x.notify.stock_names import get_stock_names

        return get_stock_names(symbols)

    def _build_markdown(self, symbols: list[str], strategy_name: str) -> str:
        """将选股结果格式化为 Markdown 消息。"""
        today = date.today().strftime("%Y-%m-%d")
        names = self._get_stock_names(symbols)

        lines: list[str] = []
        for code in symbols:
            xq_code = self._to_xueqiu_code(code)
            name = names.get(code, xq_code)
            lines.append(f"- [{name} {code}](https://xueqiu.com/S/{xq_code})")

        symbol_text = "\n".join(lines) if lines else "（无选股结果）"

        return (
            f"### 📈 Sequoia-X 选股播报 | {strategy_name}\n\n"
            f"**日期：** {today}\n"
            f"**策略：** {strategy_name}\n"
            f"**选股数量：** {len(symbols)}\n\n"
            f"**选股列表：**\n{symbol_text}"
        )

    def send(
        self,
        symbols: list[str],
        strategy_name: str,
        webhook_key: str = "default",
    ) -> bool:
        """将选股结果私聊推送到 Kim，返回是否成功。"""
        gateway = self.settings.kim_gateway_url
        username = self.settings.kim_username

        if not gateway or not username:
            logger.warning("Kim 网关或目标用户名未配置，跳过发送")
            return False

        content = self._build_markdown(symbols, strategy_name)
        url = gateway.rstrip("/") + SEND_MSG_PATH
        payload = {
            "send_type": "username",
            "send_id": username,
            "msg": content,
        }

        for attempt in range(1, 4):
            try:
                resp = requests.post(url, json=payload, timeout=DEFAULT_TIMEOUT)
                if resp.status_code >= 400:
                    logger.warning(
                        f"Kim 推送失败 [{webhook_key}] "
                        f"HTTP {resp.status_code}: {resp.text[:200]}"
                    )
                elif resp.text.strip() == "ok":
                    logger.info(f"Kim 推送成功 [{webhook_key}]，共 {len(symbols)} 只股票")
                    return True
                else:
                    logger.warning(f"Kim 推送响应异常 [{webhook_key}]：{resp.text[:200]}")
            except requests.RequestException as exc:
                logger.warning(f"Kim 推送失败 [{webhook_key}] 第{attempt}次: {exc}")
            if attempt < 3:
                time.sleep(2 * attempt)

        logger.error(f"Kim 推送失败 [{webhook_key}]，已重试 3 次")
        return False
