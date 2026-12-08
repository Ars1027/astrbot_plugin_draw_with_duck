import asyncio
import json
import random
import re
import time
import traceback
from pathlib import Path
from typing import Any

import aiohttp

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.platform import MessageType
from astrbot.api.star import Context, Star, register
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .mirage import save_mirage
from .ss_tools_decoder import DuckDecodeError, decode_duck_image


DEFAULT_POSITIVE_TEMPLATE = (
    "masterpiece, best quality, amazing quality, detailed, newest, anime coloring, "
    "anime screenshot, {prompt}"
)
DUCK_DECODER_URL = "https://duck.airush.top/"
DEFAULT_R18_WORKFLOW_ID = "2060002715337584642"
VALID_OUTPUT_IMAGE_MODES = {"decoded", "duck"}
VALID_PROMPT_OUTPUT_STYLES = {"danbooru_tags", "skill_mixed", "natural_english"}
VALID_ARTIST_MODES = {"none", "fixed", "random"}
POSITIVE_PROMPT_NODE_ID = "11"
NEGATIVE_PROMPT_NODE_ID = "12"
DUCK_PASSWORD_NODE_ID = "100"
WIDTH_NODE_ID = "97"
HEIGHT_NODE_ID = "98"
PROMPT_FIELD_NAME = "text"
RESOLUTION_FIELD_NAME = "value"
MOSS_PROMPT_NODE_ID = "1360"
MOSS_LATENT_NODE_ID = "7"
MOSS_DUCK_PASSWORD_NODE_ID = "1539"
# 2 MP presets rounded to the MOSS latent's 16-pixel grid.
MOSS_RESOLUTION_MULTIPLE = 16
MOSS_RESOLUTION_PRESETS = {
    "1:1": (1456, 1456),
    "2:3": (1184, 1776),
    "3:2": (1776, 1184),
    "3:4": (1248, 1680),
    "4:3": (1680, 1248),
    "9:16": (1088, 1936),
    "16:9": (1936, 1088),
    "21:9": (2208, 944),
}
RESOLUTION_SIZE_PATTERN = re.compile(r"(\d+)\s*[xX*×]\s*(\d+)")
RESOLUTION_DIGITS_PATTERN = re.compile(r"\d+")
RESOLUTION_FLAG_NAMES = {"-s", "--size"}
LEGACY_WORKFLOW_CONFIG_KEYS = (
    "prompt_delivery_mode",
    "prompt_node_id",
    "prompt_field_name",
    "negative_node_id",
    "duck_password_node_id",
)
PROMPT_ENHANCEMENT_DISABLED = "disabled"
PROMPT_MOSS_LAYOUT_DIRECT = "moss_layout_direct"
PROMPT_ENHANCEMENT_SUCCESS = "enhanced"
PROMPT_ENHANCEMENT_NO_PROVIDER = "no_provider_fallback"
PROMPT_ENHANCEMENT_TIMEOUT = "timeout_fallback"
PROMPT_ENHANCEMENT_FAILED = "error_fallback"
PROMPT_ENHANCEMENT_INVALID = "invalid_output_fallback"
PROMPT_FINAL_INVALID = "invalid_final_prompt"
R18_ROUTE_NORMAL = "normal"
R18_ROUTE_R18 = "r18"
R18_PROMPT_TERMS = (
    "nsfw",
    "r18",
    "r 18",
    "18+",
    "adult content",
    "rating explicit",
    "rating_explicit",
    "explicit",
    "erotic",
    "porn",
    "hentai",
    "nude",
    "naked",
    "nudity",
    "topless",
    "bottomless",
    "nipples",
    "areola",
    "genitals",
    "penis",
    "vagina",
    "pussy",
    "sex",
    "sexual",
    "intercourse",
    "oral sex",
    "fellatio",
    "cunnilingus",
    "masturbation",
    "ejaculation",
    "cum",
    "semen",
    "orgasm",
    "anal",
    "bdsm",
    "bondage",
)
R18_CJK_TERMS = (
    "r18",
    "r-18",
    "nsfw",
    "成人",
    "色情",
    "裸",
    "裸体",
    "全裸",
    "露点",
    "乳头",
    "生殖器",
    "阴茎",
    "阴道",
    "私处",
    "性爱",
    "性交",
    "做爱",
    "口交",
)
DEFAULT_ARTIST_IDS = (
    "@tare",
    "@umi",
    "@hjl",
    "@unohana_pochiko",
    "@ningen_mame",
    "@sugimura_tomokazu",
    "@jyt",
    "@navy",
    "@seungju_lee",
    "@herio",
    "@c.honey",
    "@nahanmin",
    "@misheng_liu_yin",
    "@haruki_(colorful_macaron)",
    "@daeho_cha",
    "@yusan",
    "@yue",
    "@mokokoiro",
    "@renge",
    "@minowa_sukyaru",
    "@chigusa_minori",
)
DEFAULT_ARTIST_RANDOM_LIST = "\n".join(DEFAULT_ARTIST_IDS)
FALLBACK_PROMPT_SKILL = (
    "You are an ANIMA3 prompt engineer for anime text-to-image generation. "
    "Translate and enhance the user's idea into one concise English positive prompt. "
    "Use Danbooru-style tags first, ordered by subject count, character identity, appearance, "
    "clothing/state, pose/action, expression, camera/shot, scene/environment, and detail/mood. "
    "Return only one line of final prompt text. Do not output explanations, markdown, JSON, or self-check notes."
)


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "y"}
    return bool(value)


@register(
    "astrbot_plugin_draw_with_duck",
    "Luochang",
    "按 SKILL.md 规则增强并翻译提示词，调用 RunningHub 生成鸭子图并用 SS_tools 解码后返回图片",
    "v1.4.0",
)
class DrawWithDuckPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config

        self.api_key = str(config.get("runninghub_api_key", "") or "").strip()
        self.workflow_id = str(config.get("workflow_id", "2055280648360873986") or "").strip()
        self.r18_review_enabled = _as_bool(config.get("r18_review_enabled", False), False)
        self.r18_api_key = str(config.get("r18_api_key", "") or "").strip()
        self.r18_workflow_id = str(
            config.get("r18_workflow_id", DEFAULT_R18_WORKFLOW_ID) or DEFAULT_R18_WORKFLOW_ID
        ).strip()
        self.api_base = str(config.get("api_base", "https://www.runninghub.ai") or "").rstrip("/")
        self.query_api_base = str(
            config.get("query_api_base", self.api_base) or self.api_base
        ).rstrip("/")
        self.moss_api_key = str(config.get("moss_api_key", "") or "").strip()
        self.moss_workflow_id = str(config.get("moss_workflow_id", "") or "").strip()
        self.moss_api_base = str(
            config.get("moss_api_base", "") or self.api_base
        ).rstrip("/")
        self.moss_query_api_base = str(
            config.get("moss_query_api_base", "") or self.moss_api_base
        ).rstrip("/")
        self.moss_r18_api_key = str(config.get("moss_r18_api_key", "") or "").strip()
        self.moss_r18_workflow_id = str(
            config.get("moss_r18_workflow_id", "") or ""
        ).strip()
        self.moss_instance_type = str(
            config.get("moss_instance_type", "plus") or "plus"
        ).strip()
        self.moss_prompt_template = str(config.get("moss_prompt_template", "{prompt}") or "{prompt}")
        self.add_metadata = _as_bool(config.get("add_metadata", True), True)
        self.instance_type = str(config.get("instance_type", "default") or "default").strip()
        self.use_personal_queue = _as_bool(config.get("use_personal_queue", False), False)
        self.retain_seconds = int(config.get("retain_seconds", 0) or 0)

        self.negative_prompt = str(config.get("negative_prompt", "") or "").strip()
        self.duck_password = str(config.get("duck_password", "") or "")

        self.custom_resolution_enabled = _as_bool(
            config.get("custom_resolution_enabled", True), True
        )

        ignored_workflow_keys = [
            key for key in LEGACY_WORKFLOW_CONFIG_KEYS if config.get(key, None) is not None
        ]
        if ignored_workflow_keys:
            logger.warning(
                "legacy workflow routing settings are ignored; ANIMA uses fixed nodes "
                f"11.text/12.text/97.value/98.value/100.password: {', '.join(ignored_workflow_keys)}"
            )

        self.enhance_prompt = _as_bool(config.get("enhance_prompt", True), True)
        legacy_danbooru_format = _as_bool(config.get("prompt_danbooru_tag_format", True), True)
        self.prompt_output_style = str(config.get("prompt_output_style", "") or "").strip().lower()
        if not self.prompt_output_style:
            self.prompt_output_style = "danbooru_tags" if legacy_danbooru_format else "skill_mixed"
        if self.prompt_output_style not in VALID_PROMPT_OUTPUT_STYLES:
            logger.warning(
                f"invalid prompt_output_style={self.prompt_output_style}, fallback by legacy config"
            )
            self.prompt_output_style = "danbooru_tags" if legacy_danbooru_format else "skill_mixed"
        self.prompt_danbooru_tag_format = self.prompt_output_style == "danbooru_tags"
        self.prompt_provider_id = str(config.get("prompt_provider_id", "") or "").strip()
        self.prompt_timeout_seconds = max(
            10, int(config.get("prompt_timeout_seconds", 120) or 120)
        )
        self.prompt_template = str(
            config.get("prompt_template", DEFAULT_POSITIVE_TEMPLATE) or DEFAULT_POSITIVE_TEMPLATE
        )
        self.artist_mode = str(config.get("artist_mode", "none") or "none").strip().lower()
        if self.artist_mode not in VALID_ARTIST_MODES:
            logger.warning(f"invalid artist_mode={self.artist_mode}, fallback to none")
            self.artist_mode = "none"
        self.artist_id = self._normalize_artist_id(str(config.get("artist_id", "") or ""))
        self.artist_random_list = str(
            config.get("artist_random_list", DEFAULT_ARTIST_RANDOM_LIST) or DEFAULT_ARTIST_RANDOM_LIST
        )
        self.show_enhanced_prompt = _as_bool(config.get("show_enhanced_prompt", False), False)
        self.output_image_mode = str(config.get("output_image_mode", "decoded") or "decoded").strip().lower()
        if self.output_image_mode not in VALID_OUTPUT_IMAGE_MODES:
            logger.warning(f"invalid output_image_mode={self.output_image_mode}, fallback to decoded")
            self.output_image_mode = "decoded"
        self.send_duck_image = _as_bool(config.get("send_duck_image", False), False)
        self.forward_source_umo = str(config.get("forward_source_umo") or "").strip()

        self.max_retries = max(1, int(config.get("max_retries", 60) or 60))
        self.poll_interval = max(1, int(config.get("poll_interval", 5) or 5))
        self.timeout_seconds = max(30, int(config.get("timeout_seconds", 600) or 600))
        self.keep_files = max(1, int(config.get("keep_files", 30) or 30))

        self.session: aiohttp.ClientSession | None = None
        self._tasks: set[asyncio.Task] = set()
        self._prompt_skill_text: str | None = None

    async def initialize(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90))
        logger.info("DrawWithDuck plugin initialized")

    async def terminate(self):
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
        if self.session:
            await self.session.close()
            self.session = None
        logger.info("DrawWithDuck plugin terminated")

    @filter.command("画图", alias={"drawduck", "duckdraw"}, priority=1)
    async def draw(self, event: AstrMessageEvent):
        try:
            command_arg = self._extract_command_arg(event.message_str)
            mirage = False
            group_id = ""
            while command_arg:
                head, *rest = command_arg.split(maxsplit=1)
                if head == "幻影坦克":
                    mirage = True
                elif head == "转发" or head.startswith("转发到"):
                    match = re.fullmatch(r"转发到([1-9][0-9]*)", head)
                    if not match:
                        yield event.plain_result("请在「转发到」后直接填写 QQ 群号，例如 转发到638361326。")
                        return
                    if group_id:
                        yield event.plain_result("每次画图只能指定一个目标群。")
                        return
                    group_id = match[1]
                else:
                    break
                command_arg = rest[0] if rest else ""
            forward_target = ""
            if group_id:
                if not event.is_private_chat():
                    yield event.plain_result("转发只能从配置的来源私聊发起。")
                    return
                if not self.forward_source_umo:
                    yield event.plain_result("请先在插件配置中填写来源私聊 forward_source_umo。")
                    return
                if event.unified_msg_origin != self.forward_source_umo:
                    yield event.plain_result("当前私聊无权使用转发。")
                    return
                forward_target = f"{event.get_platform_id()}:{MessageType.GROUP_MESSAGE.value}:{group_id}"
            model, command_arg = self._parse_model(command_arg)
            (
                resolution,
                prompt_without_resolution,
                resolution_error,
            ) = self._parse_resolution(command_arg, model)
            if resolution_error:
                yield event.plain_result(resolution_error)
                return
            is_moss_layout = model == "moss" and self._is_moss_layout_prompt(
                prompt_without_resolution
            )
            raw_prompt = (
                prompt_without_resolution
                if is_moss_layout
                else self._clean_raw_prompt(prompt_without_resolution)
            )
            if not raw_prompt:
                yield event.plain_result(self._usage_text())
                return

            config_error = self._check_config(model, use_prompt_template=not is_moss_layout)
            if config_error:
                yield event.plain_result(config_error)
                return

            if (
                not is_moss_layout
                and not self.enhance_prompt
                and not self._is_english_compatible_prompt(raw_prompt)
            ):
                logger.warning(
                    "prompt submission aborted status=disabled non_english_letters=true"
                )
                yield event.plain_result(
                    self._prompt_submission_abort_message(PROMPT_ENHANCEMENT_DISABLED)
                )
                return

            if is_moss_layout:
                progress_message = "收到 MOSS 布局 JSON，正在按原文提交 RunningHub 任务。"
            elif self.enhance_prompt:
                progress_message = "收到，正在润色提示词并提交 RunningHub 任务。"
            else:
                progress_message = (
                    "收到，提示词增强已关闭，正在直接提交英文提示词到 RunningHub。"
                )
            yield event.plain_result(progress_message)

            try:
                if is_moss_layout:
                    enhanced_prompt, enhancement_status = raw_prompt, PROMPT_MOSS_LAYOUT_DIRECT
                else:
                    enhanced_prompt, enhancement_status = await self._enhance_prompt(
                        event, raw_prompt
                    )
                if not is_moss_layout and not self._is_english_compatible_prompt(
                    enhanced_prompt
                ):
                    abort_status = (
                        PROMPT_ENHANCEMENT_INVALID
                        if enhancement_status == PROMPT_ENHANCEMENT_SUCCESS
                        else enhancement_status
                    )
                    logger.warning(
                        "prompt submission aborted "
                        f"status={abort_status} non_english_letters=true"
                    )
                    yield event.plain_result(
                        self._prompt_submission_abort_message(abort_status)
                    )
                    return
                route = self._select_runninghub_route(enhanced_prompt, model)
                final_prompt = (
                    raw_prompt
                    if is_moss_layout
                    else self._build_final_prompt(enhanced_prompt, model)
                )
                if not is_moss_layout and not self._is_english_compatible_prompt(
                    final_prompt
                ):
                    logger.warning(
                        "prompt submission aborted "
                        "status=invalid_final_prompt non_english_letters=true"
                    )
                    yield event.plain_result(
                        self._prompt_submission_abort_message(PROMPT_FINAL_INVALID)
                    )
                    return
                logger.info(
                    f"submitting draw task route={route['mode']} workflow_id={route['workflow_id']} "
                    f"resolution={self._format_resolution(resolution)}"
                )
                task_resp = await self._submit_task(final_prompt, route, resolution)
                task_id = self._extract_task_id(task_resp)
                if not task_id:
                    yield event.plain_result(
                        f"RunningHub 未返回 taskId：{self._brief_json(task_resp)}"
                    )
                    return
                logger.info(
                    f"runninghub task submitted task_id={task_id} route={route['mode']}"
                )
            except Exception as exc:
                logger.error(f"submit draw task failed: {traceback.format_exc()}")
                message = f"提交任务失败：{exc}"
                if resolution is not None and model == "moss":
                    message += (
                        f"\n请确认所选 MOSS 工作流的节点 {MOSS_LATENT_NODE_ID} "
                        "是 EmptyFlux2LatentImage，且 width 和 height 可直接填写。"
                    )
                elif resolution is not None:
                    message += (
                        f"\n提示：自定义分辨率会写入节点 {WIDTH_NODE_ID}.{RESOLUTION_FIELD_NAME}、"
                        f"{HEIGHT_NODE_ID}.{RESOLUTION_FIELD_NAME}，"
                        "请确认工作流存在这两个 INTConstant 节点且节点 ID 未被重编号；"
                        "去掉尺寸参数后重试可绕过此问题。"
                    )
                yield event.plain_result(message)
                return

            task_info = {
                "task_id": task_id,
                "umo": event.unified_msg_origin,
                "sender_id": str(event.get_sender_id()),
                "mirage": mirage,
                "forward_target_umo": forward_target,
                "raw_prompt": raw_prompt,
                "enhanced_prompt": enhanced_prompt,
                "prompt_enhancement_status": enhancement_status,
                "final_prompt": final_prompt,
                "prompt_output_style": self.prompt_output_style,
                "artist_mode": "none" if model == "moss" else self.artist_mode,
                "route_mode": route["mode"],
                "model": model,
                "workflow_id": route["workflow_id"],
                "width": resolution[0] if resolution else None,
                "height": resolution[1] if resolution else None,
                "created_at": time.time(),
            }
            try:
                await self.put_kv_data(
                    f"duck_task_{task_id}", json.dumps(task_info, ensure_ascii=False)
                )
            except Exception as exc:
                logger.error(f"save duck task info failed: {traceback.format_exc()}")
                msg = (
                    f"任务已提交：{task_id}\n"
                    f"但后台轮询记录失败，插件无法自动取图。请稍后在 RunningHub 查询任务结果，"
                    f"或重试绘图。错误：{exc}"
                )
                msg += self._prompt_enhancement_notice(enhancement_status)
                msg += self._resolution_notice(resolution)
                if self.show_enhanced_prompt:
                    msg += f"\n最终正向提示词：{final_prompt}"
                yield event.plain_result(msg)
                return

            task = asyncio.create_task(
                self._background_polling(task_id, event.unified_msg_origin)
            )
            self._tasks.add(task)
            task.add_done_callback(self._on_background_task_done)
            logger.info(f"background polling scheduled task_id={task_id}")

            msg = f"任务已提交：{task_id}\n模型：{model.upper()}"
            msg += self._prompt_enhancement_notice(enhancement_status)
            msg += self._resolution_notice(resolution)
            if self.show_enhanced_prompt:
                msg += f"\n最终正向提示词：{final_prompt}"
            yield event.plain_result(msg)
        finally:
            event.stop_event()

    @filter.command("画图帮助", alias={"duckdrawhelp"}, priority=1)
    async def draw_help(self, event: AstrMessageEvent):
        try:
            yield event.plain_result(
                "鸭子图绘图插件\n"
                "用法：/画图 [幻影坦克] [转发到<群号>] [anima|moss] [宽 高] 提示词\n"
                "例如 /画图 幻影坦克 转发到638361326 moss 1024x1024 雨夜古城。两个开关可单独用或交换顺序。\n"
                "幻影坦克生成带文字封面的 APNG。目标群只收到一张图片。\n"
                "在来源私聊用 /sid 获取 UMO，填入 forward_source_umo；目标群号随指令指定。\n"
                "不写模型默认 ANIMA。例如 /画图 moss 16:9 雨夜古城。\n"
                "示例：/画图 蓝发机器人少女，夜晚水面，赛博朋克\n"
                "自定义分辨率：/画图 1152 864 蓝发机器人少女\n"
                "也支持：/画图 1152x864 蓝发机器人少女、/画图 -s 1152x864 蓝发机器人少女\n"
                "ANIMA 宽高为正整数。MOSS 宽高须为 16 的倍数，"
                "例如 /画图 moss 1408x1120 雨夜古城。\n"
                "MOSS 的 2 MP 比例预设：\n"
                f"{self._moss_resolution_options()}\n"
                "MOSS 使用工作流自带的画师串和负向提示词。\n"
                "说明：尺寸决定首段生成尺寸，最终大小由所选工作流决定。\n"
                "流程：当前会话模型增强并翻译提示词 -> RunningHub 生成鸭子图 -> SS_tools 解码 -> 返回解码后的图片。\n"
                "MOSS 布局 JSON 会原样提交，可含中文对白。普通提示词在关闭增强后须用英文。"
            )
        finally:
            event.stop_event()

    def _usage_text(self) -> str:
        return (
            "用法：/画图 [幻影坦克] [转发到<群号>] [anima|moss] [宽 高] 提示词\n"
            "例如：/画图 蓝发机器人少女，夜晚水面，赛博朋克\n"
            "自定义分辨率：/画图 anima 1152 864 蓝发机器人少女\n"
            "MOSS：/画图 moss 1408x1120 雨夜古城（也可用 16:9 等比例预设）"
        )

    def _parse_model(self, command_arg: str) -> tuple[str, str]:
        parts = command_arg.strip().split(maxsplit=1)
        if parts and parts[0].lower() in {"anima", "moss"}:
            return parts[0].lower(), parts[1] if len(parts) > 1 else ""
        return "anima", command_arg

    def _extract_command_arg(self, message: str) -> str:
        text = (message or "").strip()
        if not text:
            return ""
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            return ""
        return parts[1].strip()

    def _parse_size_token(self, token: str) -> tuple[int, int] | None:
        match = RESOLUTION_SIZE_PATTERN.fullmatch(str(token or "").strip())
        if not match:
            return None
        return int(match.group(1)), int(match.group(2))

    def _moss_resolution_options(self) -> str:
        return "、".join(
            f"{ratio} ({width}×{height})"
            for ratio, (width, height) in MOSS_RESOLUTION_PRESETS.items()
        )

    def _parse_resolution(
        self, arg: str, model: str = "anima"
    ) -> tuple[tuple[int, int] | None, str, str]:
        """从命令参数头部剥离分辨率，返回 (分辨率, 剩余提示词, 错误消息)。"""
        text = str(arg or "").strip()
        if not text:
            return None, "", ""

        tokens = text.split(maxsplit=2)
        width: int | None = None
        height: int | None = None
        consumed = 0

        has_size_flag = tokens[0].lower() in RESOLUTION_FLAG_NAMES
        if has_size_flag:
            if len(tokens) < 2:
                return (
                    None,
                    text,
                    "分辨率参数不完整：请在 -s / --size 后填写尺寸，"
                    "例如 /画图 -s 1152x864 提示词。",
                )
        size_token_index = 1 if has_size_flag else 0
        size_token = tokens[size_token_index]
        if model == "moss" and re.fullmatch(r"\d+:\d+", size_token):
            preset = MOSS_RESOLUTION_PRESETS.get(size_token)
            if preset is None:
                return (
                    None,
                    text,
                    f"MOSS 不支持比例 {size_token}。可用预设：{self._moss_resolution_options()}。",
                )
            width, height = preset
            consumed = size_token_index + 1
        else:
            parsed = self._parse_size_token(size_token)
            if parsed is not None:
                width, height = parsed
                consumed = size_token_index + 1
            elif has_size_flag:
                return (
                    None,
                    text,
                    f"无法识别分辨率“{size_token}”，请用 -s 宽x高，"
                    "例如 /画图 -s 1152x864 提示词。",
                )
            elif (
                len(tokens) >= 2
                and RESOLUTION_DIGITS_PATTERN.fullmatch(tokens[0])
                and RESOLUTION_DIGITS_PATTERN.fullmatch(tokens[1])
            ):
                width, height = int(tokens[0]), int(tokens[1])
                consumed = 2

        if width is None or height is None:
            return None, text, ""

        remaining = text.split(maxsplit=consumed)[consumed] if len(tokens) > consumed else ""
        if not self.custom_resolution_enabled:
            return (
                None,
                remaining,
                "插件配置已关闭自定义分辨率，已忽略尺寸参数。"
                "请去掉尺寸后重试，例如 /画图 提示词。",
            )
        error = self._validate_resolution(width, height)
        if error:
            return None, remaining, error
        if model == "moss" and (
            width % MOSS_RESOLUTION_MULTIPLE or height % MOSS_RESOLUTION_MULTIPLE
        ):
            return (
                None,
                remaining,
                "MOSS 的宽度和高度都必须是 16 的倍数，例如 1408x1120。",
            )
        return (width, height), remaining, ""

    def _validate_resolution(self, width: int, height: int) -> str:
        if width <= 0 or height <= 0:
            return "分辨率宽度和高度必须为正整数，请调整后重试。"
        return ""

    def _format_resolution(self, resolution: tuple[int, int] | None) -> str:
        if not resolution:
            return "workflow_default"
        return f"{resolution[0]}x{resolution[1]}"

    def _resolution_notice(self, resolution: tuple[int, int] | None) -> str:
        if not resolution:
            return ""
        return f"\n分辨率：{resolution[0]}x{resolution[1]}（最终尺寸以所选工作流为准）"

    def _check_config(self, model: str = "anima", *, use_prompt_template: bool = True) -> str:
        is_moss = model == "moss"
        if not (self.moss_api_key if is_moss else self.api_key):
            return f"请先在插件配置中填写 {'moss_api_key' if is_moss else 'runninghub_api_key'}。"
        if not (self.moss_workflow_id if is_moss else self.workflow_id):
            return f"请先在插件配置中填写 {'moss_workflow_id' if is_moss else 'workflow_id'}，即 RunningHub 工作流 ID。"
        if not use_prompt_template:
            return ""
        template_name = "moss_prompt_template" if is_moss else "prompt_template"
        template = self.moss_prompt_template if is_moss else self.prompt_template
        template_sentinel = "astrbot_prompt_sentinel"
        try:
            rendered_template = template.format(
                prompt=template_sentinel
            )
        except Exception:
            return template_name + " 格式无效，请保留可用的 {prompt} 占位符。"
        if template_sentinel not in rendered_template:
            return template_name + " 必须包含 {prompt} 占位符。"
        if not self._is_english_compatible_prompt(rendered_template):
            return template_name + " 只能包含英文提示词、数字和标点。"
        return ""

    async def _enhance_prompt(
        self, event: AstrMessageEvent, prompt: str
    ) -> tuple[str, str]:
        fallback_prompt = self._clean_raw_prompt(prompt)
        if not self.enhance_prompt:
            logger.info(
                "prompt enhancement disabled, using raw prompt "
                f"english_compatible={self._is_english_compatible_prompt(fallback_prompt)}"
            )
            return fallback_prompt, PROMPT_ENHANCEMENT_DISABLED

        provider_id = await self._get_prompt_provider_id(event.unified_msg_origin)
        if not provider_id:
            logger.warning("no available prompt provider, fallback to raw prompt")
            return fallback_prompt, PROMPT_ENHANCEMENT_NO_PROVIDER

        system_prompt = self._build_prompt_system_prompt()
        user_prompt = self._build_prompt_user_prompt(prompt)
        started_at = time.monotonic()
        deadline = started_at + self.prompt_timeout_seconds
        logger.info(
            f"prompt enhancement started provider_id={provider_id} "
            f"timeout_seconds={self.prompt_timeout_seconds}"
        )

        saw_invalid_output = False
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                elapsed = time.monotonic() - started_at
                logger.warning(
                    f"prompt enhancement timed out after {elapsed:.2f}s "
                    f"provider_id={provider_id}, fallback to raw prompt"
                )
                return fallback_prompt, PROMPT_ENHANCEMENT_TIMEOUT
            try:
                resp = await asyncio.wait_for(
                    self.context.llm_generate(
                        chat_provider_id=provider_id,
                        prompt=user_prompt,
                        system_prompt=system_prompt,
                    ),
                    timeout=remaining,
                )
                completion_text = str(
                    getattr(resp, "completion_text", "") or ""
                ).strip()
                if completion_text and not self._is_english_compatible_prompt(
                    completion_text
                ):
                    saw_invalid_output = True
                    logger.warning(
                        "prompt enhancement returned non-English text "
                        f"({attempt + 1}/2)"
                    )
                    text = ""
                else:
                    text = self._format_enhanced_prompt(completion_text)
                    if not self._is_english_compatible_prompt(text):
                        saw_invalid_output = True
                        logger.warning(
                            "prompt enhancement became unusable after formatting "
                            f"({attempt + 1}/2)"
                        )
                        text = ""
                if text:
                    elapsed = time.monotonic() - started_at
                    logger.info(
                        f"prompt enhancement completed provider_id={provider_id} "
                        f"elapsed_seconds={elapsed:.2f}"
                    )
                    return text, PROMPT_ENHANCEMENT_SUCCESS
                if not completion_text:
                    logger.warning(
                        f"prompt enhancement returned empty text ({attempt + 1}/2)"
                    )
            except asyncio.TimeoutError:
                elapsed = time.monotonic() - started_at
                logger.warning(
                    f"prompt enhancement timed out after {elapsed:.2f}s "
                    f"provider_id={provider_id}, fallback to raw prompt"
                )
                return fallback_prompt, PROMPT_ENHANCEMENT_TIMEOUT
            except Exception as exc:
                logger.warning(
                    f"prompt enhancement failed ({attempt + 1}/2) "
                    f"error_type={type(exc).__name__}"
                )
            if attempt == 0:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(min(1, remaining))

        elapsed = time.monotonic() - started_at
        fallback_status = (
            PROMPT_ENHANCEMENT_INVALID
            if saw_invalid_output
            else PROMPT_ENHANCEMENT_FAILED
        )
        logger.warning(
            f"prompt enhancement exhausted retries after {elapsed:.2f}s "
            f"provider_id={provider_id} status={fallback_status}, fallback to raw prompt"
        )
        return fallback_prompt, fallback_status

    def _prompt_enhancement_notice(self, status: str) -> str:
        if status == PROMPT_MOSS_LAYOUT_DIRECT:
            return "\n已原样使用 MOSS 布局 JSON。"
        if status == PROMPT_ENHANCEMENT_DISABLED:
            return "\n提示词增强已关闭，已直接使用英文原提示词。"
        if status == PROMPT_ENHANCEMENT_TIMEOUT:
            return "\n提示词润色超时，已使用英文原提示词继续提交。"
        if status == PROMPT_ENHANCEMENT_NO_PROVIDER:
            return "\n未找到可用的提示词模型，已使用英文原提示词继续提交。"
        if status == PROMPT_ENHANCEMENT_FAILED:
            return "\n提示词润色失败，已使用英文原提示词继续提交。"
        if status == PROMPT_ENHANCEMENT_INVALID:
            return "\n提示词模型未返回有效英文结果，已使用英文原提示词继续提交。"
        return ""

    def _prompt_submission_abort_message(self, status: str) -> str:
        if status == PROMPT_ENHANCEMENT_DISABLED:
            reason = "提示词增强已关闭，但输入包含非英文文字。"
        elif status == PROMPT_ENHANCEMENT_TIMEOUT:
            reason = "提示词润色超时，且原提示词包含非英文文字，无法安全降级。"
        elif status == PROMPT_ENHANCEMENT_NO_PROVIDER:
            reason = "未找到可用的提示词模型，且原提示词包含非英文文字。"
        elif status == PROMPT_ENHANCEMENT_INVALID:
            reason = "提示词模型未返回有效英文结果，且原提示词无法直接提交。"
        elif status == PROMPT_FINAL_INVALID:
            reason = "最终正向提示词包含非英文文字，请检查 prompt_template 配置。"
        else:
            reason = "提示词润色失败，且原提示词包含非英文文字，无法安全降级。"
        return (
            f"{reason}\n"
            "普通提示词需要以英文提交。请开启提示词增强后重试，"
            "或改用英文提示词。\n"
            "未提交 RunningHub 任务，不会消耗本次绘图点数。"
        )

    def _clean_raw_prompt(self, text: str) -> str:
        text = str(text or "").strip()
        return re.sub(r"[ \t]*[\r\n]+[ \t]*", " ", text).strip()

    def _is_moss_layout_prompt(self, text: str) -> bool:
        if not text.startswith("{"):
            return False
        try:
            layout = json.loads(text)
        except (ValueError, RecursionError):
            return False
        return (
            isinstance(layout, dict)
            and isinstance(layout.get("summary"), dict)
            and isinstance(layout.get("items"), list)
            and layout.get("bbox_coord_space") == "abs_centralized"
            and layout.get("bbox_format") == "yxyx"
        )

    def _is_english_compatible_prompt(self, text: str) -> bool:
        text = str(text or "").strip()
        if not text:
            return False
        has_ascii_letter = any(char.isascii() and char.isalpha() for char in text)
        return has_ascii_letter and all(
            not char.isalpha()
            or (char.isascii() and "a" <= char.lower() <= "z")
            for char in text
        )

    def _build_prompt_system_prompt(self) -> str:
        skill_text = self._load_prompt_skill()
        if self.prompt_output_style == "danbooru_tags":
            format_rule = (
                "After following the skill, force the final output into strict Danbooru-style tags: "
                "lowercase English, comma-separated, underscores instead of spaces, no natural-language sentences."
            )
        elif self.prompt_output_style == "natural_english":
            format_rule = (
                "Natural English output protocol overrides any conflicting output-format instructions in the skill. "
                "Return exactly one line in this shape: "
                "'1girl, solo, Character Name, Series Title, A natural English sentence... Another sentence...'. "
                "The prefix must contain only 3-6 short comma-separated basics: subject count, solo/group, "
                "character name, series title, and essential identity tags. Do not put appearance, clothing, "
                "expression, pose, action, background, lighting, mood, or style details into the prefix as tags. "
                "Write those details as 2-3 complete natural English sentences, about 35-80 English words after "
                "the prefix. Preserve proper capitalization, character names, series titles, and punctuation. "
                "Do not force underscores. Do not output a pure tag list. "
                "Example input: 伊地知虹夏微笑站在日本街道. "
                "Example output: 1girl, solo, Ijichi Nijika, Bocchi the Rock!, A cheerful anime girl, Ijichi Nijika, "
                "is smiling while standing on a Japanese street during the daytime. She has short blonde hair "
                "with a side ponytail and bright yellow eyes. The atmosphere is warm, lively, and relaxed, "
                "with soft natural light, clean line art, and delicate anime-style details."
            )
        else:
            format_rule = (
                "After following the skill, keep its output protocol: tags first, with a short English "
                "natural-language supplement at the end only when the skill says it is needed."
            )
        return (
            f"{skill_text}\n\n"
            "Runtime constraints for this plugin:\n"
            "- Follow the skill above when translating and enhancing the user idea.\n"
            "- Output only the final positive prompt as one plain-text line.\n"
            "- Do not output explanations, markdown, code fences, JSON, headings, self-check notes, or negative prompt.\n"
            f"- {format_rule}"
        )

    def _build_prompt_user_prompt(self, prompt: str) -> str:
        if self.prompt_output_style == "natural_english":
            return (
                "User idea:\n"
                f"{prompt}\n\n"
                "Return only the final one-line positive prompt. Use a short 3-6 item tag prefix, "
                "then 2-3 complete natural English sentences. Do not return a pure comma-separated tag list."
            )
        return (
            "User idea:\n"
            f"{prompt}\n\n"
            "Return only the final one-line prompt."
        )

    def _load_prompt_skill(self) -> str:
        if self._prompt_skill_text is not None:
            return self._prompt_skill_text

        skill_path = Path(__file__).with_name("SKILL.md")
        for encoding in ("utf-8", "utf-8-sig", "gbk"):
            try:
                self._prompt_skill_text = skill_path.read_text(encoding=encoding).strip()
                if self._prompt_skill_text:
                    return self._prompt_skill_text
            except UnicodeDecodeError:
                continue
            except FileNotFoundError:
                logger.warning(f"prompt skill file not found: {skill_path}")
                break
            except Exception as exc:
                logger.warning(f"failed to read prompt skill file {skill_path}: {exc}")
                break

        self._prompt_skill_text = FALLBACK_PROMPT_SKILL
        return self._prompt_skill_text

    async def _get_prompt_provider_id(self, umo: str) -> str | None:
        if self.prompt_provider_id:
            try:
                provider = self.context.get_provider_by_id(self.prompt_provider_id)
                if provider:
                    return self.prompt_provider_id
                logger.warning(f"configured prompt provider is unavailable: {self.prompt_provider_id}")
            except Exception as exc:
                logger.warning(f"get configured prompt provider failed: {exc}")

        try:
            provider_id = await self.context.get_current_chat_provider_id(umo=umo)
            if provider_id:
                return provider_id
        except Exception as exc:
            logger.warning(f"get current provider failed: {exc}")

        try:
            providers = self.context.get_all_providers()
            if providers:
                meta = providers[0].meta()
                provider_id = getattr(meta, "id", None)
                if provider_id:
                    return provider_id
        except Exception as exc:
            logger.warning(f"get first available provider failed: {exc}")

        return None

    def _clean_llm_prompt(self, text: str) -> str:
        return self._format_enhanced_prompt(text)

    def _format_enhanced_prompt(self, text: str) -> str:
        if self.prompt_output_style == "natural_english":
            return self._clean_natural_english_prompt(text)
        cleaned = self._clean_prompt_text(text)
        if self.prompt_output_style == "danbooru_tags":
            return self._normalize_danbooru_tags(cleaned)
        return cleaned

    def _clean_natural_english_prompt(self, text: str) -> str:
        text = text.strip()
        text = re.sub(r"^```(?:\w+)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
        text = text.strip("\"'` \n\r\t")
        text = re.sub(r"^\s*(?:[-*+•]|\d+[\.)]|[a-zA-Z][\.)])\s+", "", text, flags=re.MULTILINE)
        text = re.sub(r"\b(?:positive\s*)?prompt\s*[:：]", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(?:tags?|danbooru\s*tags?)\s*[:：]", "", text, flags=re.IGNORECASE)
        text = re.sub(r"[\n\r]+", " ", text)
        text = re.sub(r"(,\s*){2,}", ", ", text)
        text = re.sub(r"\s+([,.!?;:])", r"\1", text)
        return " ".join(text.split())

    def _clean_prompt_text(self, text: str) -> str:
        text = text.strip()
        text = re.sub(r"^```(?:\w+)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
        text = text.strip("\"'` \n\r\t")
        text = re.sub(r"^\s*(?:[-*+•]|\d+[\.)]|[a-zA-Z][\.)])\s+", "", text, flags=re.MULTILINE)
        text = re.sub(r"\b(?:positive\s*)?prompt\s*[:：]", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(?:tags?|danbooru\s*tags?)\s*[:：]", "", text, flags=re.IGNORECASE)
        text = re.sub(r"[\n\r]+", ", ", text)
        text = re.sub(r"(,\s*){2,}", ", ", text)
        text = re.sub(r"\s+([,.!?;:])", r"\1", text)
        return " ".join(text.split())

    def _normalize_danbooru_tags(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""

        text = re.sub(r"^```(?:\w+)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
        text = text.strip("\"'` \n\r\t")
        text = re.sub(r"^\s*(?:[-*+•]|\d+[\.)]|[a-zA-Z][\.)])\s+", "", text, flags=re.MULTILINE)
        text = re.sub(r"\b(?:positive\s*)?prompt\s*[:：]", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(?:tags?|danbooru\s*tags?)\s*[:：]", "", text, flags=re.IGNORECASE)
        text = re.sub(r"[\n\r;；、，]+", ",", text)

        tags: list[str] = []
        seen: set[str] = set()
        for raw_tag in text.split(","):
            tag = raw_tag.strip().strip("\"'`[]{}")
            if not tag:
                continue
            tag = tag.lower()
            tag = re.sub(r"\s*-\s*", "_", tag)
            tag = re.sub(r"\s+", "_", tag)
            tag = re.sub(r"[^a-z0-9_():.+-]", "", tag)
            tag = re.sub(r"_+", "_", tag).strip("_")
            if not tag or tag in seen:
                continue
            seen.add(tag)
            tags.append(tag)

        return ", ".join(tags)

    def _build_final_prompt(self, prompt: str, model: str = "anima") -> str:
        template = self.moss_prompt_template if model == "moss" else self.prompt_template
        try:
            final_prompt = template.format(prompt=prompt)
        except Exception:
            fallback = "{prompt}" if model == "moss" else DEFAULT_POSITIVE_TEMPLATE
            final_prompt = fallback.format(prompt=prompt)
        final_prompt = final_prompt.strip()
        if model == "moss":
            return final_prompt
        return self._apply_artist_prompt(final_prompt)

    def _apply_artist_prompt(self, prompt: str) -> str:
        artist = self._select_artist_id()
        if not artist:
            return prompt
        if self._prompt_has_artist(prompt, artist):
            return prompt
        if not prompt:
            return artist
        return f"{artist}, {prompt}"

    def _select_artist_id(self) -> str:
        if self.artist_mode == "none":
            return ""
        if self.artist_mode == "fixed":
            return self.artist_id
        artists = self._parse_artist_list(self.artist_random_list)
        if not artists:
            artists = list(DEFAULT_ARTIST_IDS)
        return random.choice(artists)

    def _parse_artist_list(self, text: str) -> list[str]:
        artists: list[str] = []
        seen: set[str] = set()
        for raw_artist in re.split(r"[\n\r,;，；、]+|(?=@)", text or ""):
            artist = self._normalize_artist_id(raw_artist)
            if not artist or artist in seen:
                continue
            seen.add(artist)
            artists.append(artist)
        return artists

    def _normalize_artist_id(self, artist: str) -> str:
        artist = (artist or "").strip().strip("\"'`")
        if not artist:
            return ""
        artist = artist.lstrip("@").strip().lower()
        artist = re.sub(r"\s+", "_", artist)
        artist = re.sub(r"_+", "_", artist)
        artist = re.sub(r"[^a-z0-9_().+-]", "", artist).strip("_")
        if not artist:
            return ""
        return f"@{artist}"

    def _prompt_has_artist(self, prompt: str, artist: str) -> bool:
        return bool(re.search(rf"(?<![a-zA-Z0-9_]){re.escape(artist)}(?![a-zA-Z0-9_])", prompt, re.IGNORECASE))

    def _select_runninghub_route(
        self, enhanced_prompt: str, model: str = "anima"
    ) -> dict[str, str]:
        if model == "moss":
            return self._moss_runninghub_route(
                self.r18_review_enabled and self._is_r18_prompt(enhanced_prompt)
            )
        if not self.r18_review_enabled:
            return self._normal_runninghub_route()
        if not self._is_r18_prompt(enhanced_prompt):
            return self._normal_runninghub_route()
        if not self.r18_api_key:
            raise RuntimeError("提示词被判定为 R18，但未配置 r18_api_key。")
        if not self.r18_workflow_id:
            raise RuntimeError("提示词被判定为 R18，但未配置 r18_workflow_id。")
        return {
            "mode": R18_ROUTE_R18,
            "api_key": self.r18_api_key,
            "workflow_id": self.r18_workflow_id,
            "api_base": self.api_base,
            "query_api_base": self.query_api_base,
        }

    def _normal_runninghub_route(self) -> dict[str, str]:
        return {
            "mode": R18_ROUTE_NORMAL,
            "api_key": self.api_key,
            "workflow_id": self.workflow_id,
            "api_base": self.api_base,
            "query_api_base": self.query_api_base,
        }

    def _moss_runninghub_route(self, r18: bool = False) -> dict[str, str]:
        api_key = self.moss_r18_api_key if r18 else self.moss_api_key
        workflow_id = self.moss_r18_workflow_id if r18 else self.moss_workflow_id
        prefix = "moss_r18" if r18 else "moss"
        if not api_key:
            raise RuntimeError(f"MOSS 任务需要配置 {prefix}_api_key。")
        if not workflow_id:
            raise RuntimeError(f"MOSS 任务需要配置 {prefix}_workflow_id。")
        return {
            "mode": R18_ROUTE_R18 if r18 else R18_ROUTE_NORMAL,
            "model": "moss",
            "api_key": api_key,
            "workflow_id": workflow_id,
            "api_base": self.moss_api_base,
            "query_api_base": self.moss_query_api_base,
            "instance_type": self.moss_instance_type,
        }

    def _route_from_task_info(self, task_info: dict[str, Any]) -> dict[str, str]:
        if task_info.get("model") == "moss":
            route = self._moss_runninghub_route(
                task_info.get("route_mode") == R18_ROUTE_R18
            )
            route["workflow_id"] = str(
                task_info.get("workflow_id") or route["workflow_id"]
            )
            return route
        if task_info.get("route_mode") == R18_ROUTE_R18:
            if not self.r18_api_key:
                raise RuntimeError("R18 任务需要使用 r18_api_key 查询结果，但当前未配置 r18_api_key。")
            return {
                "mode": R18_ROUTE_R18,
                "api_key": self.r18_api_key,
                "workflow_id": str(task_info.get("workflow_id") or self.r18_workflow_id),
                "api_base": self.api_base,
                "query_api_base": self.query_api_base,
            }
        return self._normal_runninghub_route()

    def _is_r18_prompt(self, prompt: str) -> bool:
        text = (prompt or "").strip().lower()
        if not text:
            return False
        normalized = re.sub(r"[_\-]+", " ", text)
        normalized = re.sub(r"\s+", " ", normalized)
        for term in R18_PROMPT_TERMS:
            pattern = rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
            if re.search(pattern, normalized, flags=re.IGNORECASE):
                return True
        return any(term in text for term in R18_CJK_TERMS)

    async def _submit_task(
        self,
        prompt: str,
        route: dict[str, str],
        resolution: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        node_info_list = self._build_node_info_list(
            prompt, resolution, route.get("model", "anima")
        )
        payload: dict[str, Any] = {
            "addMetadata": self.add_metadata,
            "nodeInfoList": node_info_list,
            "instanceType": route.get("instance_type", self.instance_type),
            "usePersonalQueue": self.use_personal_queue,
        }
        if self.retain_seconds > 0:
            payload["retainSeconds"] = self.retain_seconds

        headers = self._headers(with_bearer=True, api_key=route["api_key"])
        url = f"{route['api_base']}/openapi/v2/run/workflow/{route['workflow_id']}"
        assert self.session is not None
        async with self.session.post(url, json=payload, headers=headers) as resp:
            data = await self._read_json_response(resp)
        if not data.get("taskId"):
            raise RuntimeError(self._brief_json(data))
        return data

    def _build_node_info_list(
        self,
        prompt: str,
        resolution: tuple[int, int] | None = None,
        model: str = "anima",
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]]
        if model == "moss":
            items = [
                {
                    "nodeId": MOSS_PROMPT_NODE_ID,
                    "fieldName": "prompt",
                    "fieldValue": prompt,
                }
            ]
            if resolution is not None:
                for field, value in zip(("width", "height"), resolution, strict=True):
                    items.append(
                        {
                            "nodeId": MOSS_LATENT_NODE_ID,
                            "fieldName": field,
                            "fieldValue": value,
                        }
                    )
            if self.duck_password:
                items.append(
                    {
                        "nodeId": MOSS_DUCK_PASSWORD_NODE_ID,
                        "fieldName": "password",
                        "fieldValue": self.duck_password,
                    }
                )
            return items

        items = [
            {
                "nodeId": POSITIVE_PROMPT_NODE_ID,
                "fieldName": PROMPT_FIELD_NAME,
                "fieldValue": prompt,
            },
        ]
        if self.negative_prompt:
            items.append(
                {
                    "nodeId": NEGATIVE_PROMPT_NODE_ID,
                    "fieldName": PROMPT_FIELD_NAME,
                    "fieldValue": self.negative_prompt,
                }
            )
        if resolution is not None:
            width, height = resolution
            items.append(
                {
                    "nodeId": WIDTH_NODE_ID,
                    "fieldName": RESOLUTION_FIELD_NAME,
                    "fieldValue": width,
                }
            )
            items.append(
                {
                    "nodeId": HEIGHT_NODE_ID,
                    "fieldName": RESOLUTION_FIELD_NAME,
                    "fieldValue": height,
                }
            )
        if self.duck_password:
            items.append(
                {
                    "nodeId": DUCK_PASSWORD_NODE_ID,
                    "fieldName": "password",
                    "fieldValue": self.duck_password,
                }
            )
        return items

    def _headers(self, with_bearer: bool = False, api_key: str | None = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if with_bearer:
            headers["Authorization"] = f"Bearer {api_key or self.api_key}"
        return headers

    async def _read_json_response(self, resp: aiohttp.ClientResponse) -> dict[str, Any]:
        text = await resp.text()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {text[:300]}")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid JSON response: {text[:300]}") from exc

    def _extract_task_id(self, data: dict[str, Any]) -> str:
        if data.get("taskId"):
            return str(data["taskId"])
        task_data = data.get("data")
        if isinstance(task_data, dict) and task_data.get("taskId"):
            return str(task_data["taskId"])
        return ""

    def _on_background_task_done(self, task: asyncio.Task):
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        if exc:
            logger.error(
                "unhandled background polling error "
                f"error_type={type(exc).__name__}: {str(exc)[:500]}"
            )

    async def _background_polling(self, task_id: str, direct_umo: str):
        notification_umo = direct_umo
        task_info: dict[str, Any] = {"task_id": task_id, "umo": direct_umo}
        try:
            logger.info(f"background polling started task_id={task_id}")
            raw = await self.get_kv_data(f"duck_task_{task_id}", default=None)
            if not raw:
                raise RuntimeError(f"task info not found: {task_id}")

            parsed_task_info = json.loads(raw)
            if not isinstance(parsed_task_info, dict):
                raise RuntimeError(
                    f"invalid task info format: {type(parsed_task_info).__name__}"
                )
            task_info.update(parsed_task_info)
            task_info["task_id"] = task_id
            saved_umo = task_info.get("umo")
            if not notification_umo and saved_umo:
                notification_umo = str(saved_umo)
            task_info["umo"] = notification_umo
            route = self._route_from_task_info(task_info)
            outputs = await self._poll_outputs(task_id, route)
            duck_url = self._pick_first_url(outputs)
            if not duck_url:
                raise RuntimeError(f"no output url in response: {self._brief_json(outputs)}")

            paths = await self._download_and_decode(task_id, duck_url)
            result_path = paths["decoded"]
            if task_info.get("mirage"):
                output = self._data_dir() / "mirage" / f"{task_id}.png"
                try:
                    await asyncio.to_thread(save_mirage, result_path, output)
                except Exception as exc:
                    raise RuntimeError(f"幻影坦克 APNG 生成失败：{exc}") from exc
                result_path = str(output)
                chain = MessageChain().file_image(result_path)
            else:
                chain = self._result_chain(result_path, paths.get("duck"))
            origin_send = self._deliver_image(notification_umo, chain, notification_umo)
            if target := task_info.get("forward_target_umo"):
                send_status, task_info["forward_status"] = await asyncio.gather(
                    origin_send,
                    self._deliver_image(target, MessageChain().file_image(result_path), notification_umo),
                )
            else:
                send_status = await origin_send
            task_info["status"] = "completed"
            task_info["send_status"] = send_status
            task_info["output_image_mode"] = "mirage" if task_info.get("mirage") else self.output_image_mode
            task_info["duck_url"] = duck_url
            task_info["decoded_path"] = paths["decoded"]
            await self.put_kv_data(
                f"duck_task_{task_id}", json.dumps(task_info, ensure_ascii=False)
            )
            self._clean_old_files()
            logger.info(f"background polling completed task_id={task_id}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                f"background polling failed task_id={task_id}: {traceback.format_exc()}"
            )
            task_info["status"] = "failed"
            task_info["error"] = str(exc)[:500]
            try:
                await self.put_kv_data(
                    f"duck_task_{task_id}",
                    json.dumps(task_info, ensure_ascii=False),
                )
            except Exception as save_exc:
                logger.warning(
                    f"failed to persist background task failure task_id={task_id}: {save_exc}"
                )
            try:
                await self.context.send_message(
                    notification_umo,
                    MessageChain().message(f"绘图或解码失败：{exc}"),
                )
            except Exception as send_exc:
                logger.warning(f"failed to send failure message: {send_exc}")

    async def _poll_outputs(self, task_id: str, route: dict[str, str]) -> dict[str, Any]:
        deadline = time.time() + self.timeout_seconds
        last_data: dict[str, Any] = {}

        for _ in range(self.max_retries):
            if time.time() > deadline:
                break

            try:
                data = await self._query_v2(task_id, route)
                last_data = data
                status = self._extract_status(data)
                if status == "SUCCESS":
                    return data
                if status in {"FAILED", "ERROR", "FAILURE"}:
                    raise RuntimeError(self._extract_error_message(data) or self._brief_json(data))
            except RuntimeError:
                raise
            except Exception as exc:
                logger.warning(f"v2 query failed, trying legacy outputs: {exc}")

            try:
                legacy = await self._query_legacy_outputs(task_id, route)
                if isinstance(legacy.get("data"), list) and legacy["data"]:
                    return legacy
                last_data = legacy
            except Exception as exc:
                logger.warning(f"legacy outputs query failed: {exc}")

            await asyncio.sleep(self.poll_interval)

        raise TimeoutError(f"RunningHub task timeout, last response: {self._brief_json(last_data)}")

    async def _query_v2(self, task_id: str, route: dict[str, str]) -> dict[str, Any]:
        assert self.session is not None
        url = f"{route['query_api_base']}/openapi/v2/query"
        headers = self._headers(with_bearer=True, api_key=route["api_key"])
        async with self.session.post(url, json={"taskId": task_id}, headers=headers) as resp:
            return await self._read_json_response(resp)

    async def _query_legacy_outputs(self, task_id: str, route: dict[str, str]) -> dict[str, Any]:
        assert self.session is not None
        url = f"{route['api_base']}/task/openapi/outputs"
        payload = {"apiKey": route["api_key"], "taskId": task_id}
        async with self.session.post(url, json=payload, headers=self._headers()) as resp:
            return await self._read_json_response(resp)

    def _extract_status(self, data: Any) -> str:
        if isinstance(data, dict):
            for key in ("status", "taskStatus"):
                if data.get(key) is not None:
                    return str(data[key]).upper()
            nested = data.get("data")
            if isinstance(nested, dict):
                return self._extract_status(nested)
        return ""

    def _extract_error_message(self, data: Any) -> str:
        if isinstance(data, dict):
            for key in ("errorMessage", "error", "msg", "message"):
                value = data.get(key)
                if value:
                    return str(value)
            nested = data.get("data")
            if isinstance(nested, dict):
                return self._extract_error_message(nested)
        return ""

    def _pick_first_url(self, outputs: Any) -> str:
        if isinstance(outputs, dict):
            for key in ("url", "fileUrl", "resultUrl", "imageUrl"):
                value = outputs.get(key)
                if isinstance(value, str) and value.startswith(("http://", "https://")):
                    return value
            for key in ("results", "outputs", "data", "files", "images"):
                value = outputs.get(key)
                url = self._pick_first_url(value)
                if url:
                    return url
        elif isinstance(outputs, list):
            for item in outputs:
                url = self._pick_first_url(item)
                if url:
                    return url
        return ""

    async def _download_and_decode(self, task_id: str, duck_url: str) -> dict[str, str]:
        root = self._data_dir()
        duck_dir = root / "duck"
        decoded_dir = root / "decoded"
        duck_dir.mkdir(parents=True, exist_ok=True)
        decoded_dir.mkdir(parents=True, exist_ok=True)

        duck_path = duck_dir / f"{task_id}.png"
        assert self.session is not None
        async with self.session.get(duck_url, timeout=aiohttp.ClientTimeout(total=120)) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(f"download duck image failed HTTP {resp.status}: {body[:200]}")
            duck_path.write_bytes(await resp.read())

        try:
            decoded_path, _ = await asyncio.to_thread(
                decode_duck_image,
                duck_path,
                decoded_dir,
                self.duck_password,
                task_id,
            )
        except DuckDecodeError:
            raise
        except Exception as exc:
            raise DuckDecodeError(str(exc)) from exc

        return {"duck": str(duck_path), "decoded": decoded_path}

    def _result_chain(self, decoded_path: str, duck_path: str | None = None) -> MessageChain:
        if self.output_image_mode == "duck":
            if not duck_path:
                raise RuntimeError("duck image output requested, but duck image path is missing")
            chain = (
                MessageChain()
                .message(f"画好了，这是鸭子图。可在 {DUCK_DECODER_URL} 解码查看原图。")
                .file_image(duck_path)
            )
        else:
            chain = MessageChain().message("画好了，已从鸭子图中解码出原图。").file_image(decoded_path)
            if self.send_duck_image and duck_path:
                chain = chain.message(f"\n鸭子图备份，可在 {DUCK_DECODER_URL} 解码：").file_image(duck_path)
        return chain

    async def _deliver_image(self, target: str, chain: MessageChain, origin: str) -> str:
        label = "转发" if target != origin else "回图"
        try:
            if await self.context.send_message(target, chain) is False:
                raise RuntimeError("未找到会话对应的平台实例，请检查 UMO。")
            return "sent"
        except Exception as exc:
            if self._is_platform_send_timeout(exc):
                status = "platform_timeout"
                notice = f"{label}回执超时，图片可能仍在上传或已经送达，未重复发送。"
            else:
                status = "failed"
                notice = f"图片已生成，{label}失败：{exc}"
            logger.warning(f"image delivery target={target} status={status}: {exc}")
        try:
            await self.context.send_message(origin, MessageChain().message(notice))
        except Exception as exc:
            logger.warning(f"failed to report image delivery status: {exc}")
        return status

    def _is_platform_send_timeout(self, exc: Exception) -> bool:
        text = str(exc)
        return ("WebSocket API call timeout" in text or "retcode=1200" in text
                or "Timeout: NTEvent" in text)

    def _data_dir(self) -> Path:
        return Path(get_astrbot_data_path()) / "plugin_data" / "draw_with_duck"

    def _clean_old_files(self):
        try:
            for sub in ("duck", "decoded", "mirage"):
                directory = self._data_dir() / sub
                if not directory.exists():
                    continue
                files = sorted(directory.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
                for old in files[self.keep_files :]:
                    if old.is_file():
                        old.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning(f"clean old duck files failed: {exc}")

    def _brief_json(self, data: Any) -> str:
        try:
            return json.dumps(data, ensure_ascii=False)[:500]
        except Exception:
            return str(data)[:500]
