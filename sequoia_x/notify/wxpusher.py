"""WxPusher 微信推送模块：将选股结果通过 WxPusher 推送到微信。

实现参考 E:\\Work\\Auto_Get_Stock_Info\\notifiers\\wxpusher.py。
"""

import json
import time
from datetime import date

import requests

from sequoia_x.core.config import Settings
from sequoia_x.core.logger import get_logger

logger = get_logger(__name__)

WXPUSHER_SEND_URL = "https://wxpusher.zjiecode.com/api/send/message"

CONTENT_TYPE_MARKDOWN = 3
CONTENT_TYPE_HTML = 2


class WxPusherNotifier:
    """WxPusher 微信推送器。

    从 Settings 读取 appToken / uids / topicIds 配置，
    将选股结果格式化为 Markdown 消息并推送。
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
        """将选股结果推送到 WxPusher。

        Args:
            symbols: 选股结果代码列表。
            strategy_name: 策略名称，用于消息标题。
            webhook_key: 策略标识（WxPusher 不区分策略通道，保留参数以统一接口）。

        Returns:
            是否发送成功。
        """
        app_token = self.settings.wxpusher_app_token
        uids = [u.strip() for u in self.settings.wxpusher_uids.split(",") if u.strip()]
        topic_ids = [
            int(t.strip())
            for t in self.settings.wxpusher_topic_ids.split(",")
            if t.strip().isdigit()
        ]

        if not app_token:
            logger.warning("WxPusher appToken 未配置，跳过发送")
            return False
        if not uids and not topic_ids:
            logger.warning("WxPusher 未配置接收者 UID/主题，跳过发送")
            return False

        content = self._build_markdown(symbols, strategy_name)

        payload = {
            "appToken": app_token,
            "content": content,
            "summary": f"Sequoia-X 选股播报 | {strategy_name}",
            "contentType": CONTENT_TYPE_MARKDOWN,
        }
        if uids:
            payload["uids"] = uids
        if topic_ids:
            payload["topicIds"] = topic_ids

        for attempt in range(1, 4):
            try:
                resp = requests.post(WXPUSHER_SEND_URL, json=payload, timeout=15)
                resp.raise_for_status()
                result = resp.json()
                if result.get("code") == 1000:
                    logger.info(f"WxPusher 推送成功 [{webhook_key}]，共 {len(symbols)} 只股票")
                    return True
                logger.warning(
                    f"WxPusher 返回错误 [{webhook_key}] "
                    f"code={result.get('code')} msg={result.get('msg')}"
                )
            except (requests.RequestException, ValueError) as exc:
                logger.warning(f"WxPusher 发送失败 [{webhook_key}] 第{attempt}次: {exc}")
            if attempt < 3:
                time.sleep(2 * attempt)

        logger.error(f"WxPusher 推送失败 [{webhook_key}]，已重试 3 次")
        return False
