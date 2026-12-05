"""诸葛神算：每日求签解签。

不限制使用次数；签文全部来自本地数据库，不调用 AI。
"""
from __future__ import annotations

import os
import random
import re
import sqlite3
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .buttons import build_keyboard, is_own_button, send_with_buttons

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(PLUGIN_DIR, "zhuge.db")

# 签级从高到低的显示顺序，用于统计输出。
LEVEL_ORDER = ["上上", "上", "中上", "中", "中下", "下", "下下"]

# 默认按钮：求签后可再求、查统计，或让机器人解签
DEFAULT_BUTTONS = [
    {
        "__template_key": "button",
        "id": "again",
        "label": "再求一签",
        "action": "command",
        "value": "/诸葛神算",
        "style": "primary",
        "row": 0,
    },
    {
        "__template_key": "button",
        "id": "ask",
        "label": "解解这签",
        "action": "input",
        "value": "帮我解一下这支签",
        "style": "success",
        "row": 0,
    },
    {
        "__template_key": "button",
        "id": "stats",
        "label": "签筒统计",
        "action": "command",
        "value": "/签筒统计",
        "style": "default",
        "row": 1,
    },
]


@register(
    "zhuge_shensuan",
    "诸葛神算插件",
    "诸葛神算求签解签",
    "1.1.0",
    "https://github.com/yuweitk/astrbot_plugin_zhuge",
)
class ZhugePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        # 框架在插件没有配置文件时只传 context，这里必须允许 config 为空。
        self.config = config if config is not None else {}
        self.db_path = DB_PATH
        self.conn: sqlite3.Connection | None = None
        self._connect()

    def _connect(self) -> None:
        try:
            # check_same_thread=False 允许在异步任务里复用连接。
            self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            logger.info(f"[诸葛神算] 已连接数据库 {self.db_path}")
        except Exception as exc:
            logger.error(f"[诸葛神算] 数据库连接失败：{exc}")
            self.conn = None

    # ---------- 查询 ----------

    def _count(self) -> int:
        if self.conn is None:
            return 0
        try:
            cur = self.conn.execute("SELECT COUNT(*) FROM zhuge")
            return int(cur.fetchone()[0])
        except Exception as exc:
            logger.error(f"[诸葛神算] 统计失败：{exc}")
            return 0

    def _draw(self) -> dict[str, Any] | None:
        """随机抽一签。"""
        if self.conn is None:
            return None
        try:
            cur = self.conn.execute(
                "SELECT id, text FROM zhuge ORDER BY RANDOM() LIMIT 1"
            )
            row = cur.fetchone()
            if row is None:
                return None
            return {"id": row["id"], "text": row["text"]}
        except Exception as exc:
            logger.error(f"[诸葛神算] 抽签失败：{exc}")
            return None

    @staticmethod
    def _normalize(text: str, fallback_no: int = 0) -> str:
        """补全缺失的签号，并整理空白。

        数据库里有少数条目开头缺「第X签」，这里按 id 补上，
        保证输出格式统一。
        """
        raw = str(text or "").replace("\r", "").strip()
        if not raw:
            return ""
        # 缺签号时用 id 补
        if not re.match(r"^第\S+?签", raw):
            if fallback_no:
                raw = f"第{fallback_no}签 {raw}"
        # 行首行尾空白清理，保留内部换行
        lines = [line.strip() for line in raw.split("\n")]
        return "\n".join(line for line in lines if line)

    def _format(self, item: dict[str, Any]) -> str:
        body = self._normalize(item.get("text") or "", int(item.get("id") or 0))
        return (
            "🔮 诸葛神算 · 今日签文\n"
            "────────────────\n"
            f"{body}\n"
            "────────────────\n"
            "心诚则灵，签文仅供参考"
        )

    # ---------- 指令 ----------

    @filter.command("诸葛神算")
    async def zhuge_shensuan(self, event: AstrMessageEvent):
        """求一签（不限次数）。"""
        event.stop_event()
        if self.conn is None:
            yield event.plain_result("签筒暂时无法使用，请稍后再试")
            return

        item = self._draw()
        if not item:
            yield event.plain_result("⚠️ 签文数据库为空，请联系管理员")
            return

        try:
            text = self._format(item)
            logger.info(f"[诸葛神算] 用户 {event.get_sender_id()} 抽到 id={item['id']}")
            sent = await send_with_buttons(
                event,
                text,
                self.config.get("buttons"),
                callback_prefix="zhuge",
                fallback=DEFAULT_BUTTONS,
                log=logger.warning,
            )
            if not sent:
                yield event.plain_result(text)
        except Exception as exc:
            logger.error(f"[诸葛神算] 输出失败：{exc}")
            yield event.plain_result(f"⚠️ 系统异常：{exc}")

    @filter.command("签筒统计")
    async def stats(self, event: AstrMessageEvent):
        """查看签库统计，便于核对数据完整性。"""
        event.stop_event()
        if self.conn is None:
            yield event.plain_result("数据库未连接")
            return
        try:
            total = self._count()
            cur = self.conn.execute("SELECT text FROM zhuge")
            counts: dict[str, int] = {}
            missing_no = 0
            for row in cur.fetchall():
                text = row["text"] or ""
                match = re.search(r"【(.+?)签】", text)
                key = match.group(1) if match else "无签级"
                counts[key] = counts.get(key, 0) + 1
                if not re.match(r"^第\S+?签", text.strip()):
                    missing_no += 1

            ordered = [f"{k}签 {counts.pop(k)}" for k in LEVEL_ORDER if k in counts]
            ordered += [f"{k} {v}" for k, v in counts.items()]
            text = (
                f"📊 签筒统计\n"
                f"总签数：{total}\n"
                f"缺签号：{missing_no} 条（输出时会自动补全）\n"
                f"签级分布：{'、'.join(ordered)}"
            )
            sent = await send_with_buttons(
                event,
                text,
                self.config.get("buttons"),
                callback_prefix="zhuge",
                fallback=DEFAULT_BUTTONS,
                log=logger.warning,
            )
            if not sent:
                yield event.plain_result(text)
        except Exception as exc:
            logger.error(f"[诸葛神算] 统计失败：{exc}")
            yield event.plain_result(f"统计失败：{exc}")

    @filter.button_action()
    async def on_button(self, event: AstrMessageEvent):
        """处理本插件按钮的 callback 动作。"""
        interaction = event.get_button_interaction()
        if interaction is None:
            return
        if not is_own_button(interaction.action_id, "zhuge"):
            return
        event.stop_event()
        data = interaction.data or {}
        value = str(data.get("c") or "").strip()
        if not value:
            return
        try:
            if value.startswith("/诸葛神算"):
                async for item in self.zhuge_shensuan(event):
                    yield item
            elif value.startswith("/签筒统计"):
                async for item in self.stats(event):
                    yield item
            else:
                yield event.plain_result(f"未知动作：{value}")
        except Exception as exc:
            logger.error(f"[诸葛神算] 按钮处理失败：{exc}")
            yield event.plain_result(f"执行失败：{exc}")

    async def terminate(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception as exc:
                logger.error(f"[诸葛神算] 关闭数据库异常：{exc}")
        logger.info("[诸葛神算] 插件已卸载")
