from __future__ import annotations

import asyncio
import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image, ImageChops, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "_draw_with_duck_test_package"


class _Logger:
    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


class _MessageChain:
    def __init__(self, chain=None):
        self.chain = list(chain or [])

    def message(self, text):
        self.chain.append(SimpleNamespace(text=text))
        return self

    def file_image(self, path):
        self.chain.append(SimpleNamespace(file=path))
        return self

    @property
    def plain_text(self):
        return "".join(getattr(item, "text", "") for item in self.chain)


class _Star:
    def __init__(self, context):
        self.context = context
        self._kv = {}

    async def put_kv_data(self, key, value):
        self._kv[key] = value

    async def get_kv_data(self, key, default=None):
        return self._kv.get(key, default)


def _identity_decorator(*args, **kwargs):
    return lambda target: target


def _install_import_stubs():
    aiohttp = types.ModuleType("aiohttp")
    aiohttp.ClientResponse = type("ClientResponse", (), {})
    aiohttp.ClientSession = type("ClientSession", (), {})
    aiohttp.ClientTimeout = lambda **kwargs: SimpleNamespace(**kwargs)
    sys.modules["aiohttp"] = aiohttp

    astrbot = types.ModuleType("astrbot")
    astrbot.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    api.AstrBotConfig = dict
    api.logger = _Logger()

    event_api = types.ModuleType("astrbot.api.event")
    event_api.AstrMessageEvent = object
    event_api.MessageChain = _MessageChain
    event_api.filter = SimpleNamespace(command=_identity_decorator)
    platform_api = types.ModuleType("astrbot.api.platform")
    platform_api.MessageType = SimpleNamespace(GROUP_MESSAGE=SimpleNamespace(value="GroupMessage"))

    star_api = types.ModuleType("astrbot.api.star")
    star_api.Context = object
    star_api.Star = _Star
    star_api.register = _identity_decorator

    core = types.ModuleType("astrbot.core")
    core.__path__ = []
    utils = types.ModuleType("astrbot.core.utils")
    utils.__path__ = []
    path_api = types.ModuleType("astrbot.core.utils.astrbot_path")
    path_api.get_astrbot_data_path = lambda: str(ROOT)

    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.event": event_api,
            "astrbot.api.platform": platform_api,
            "astrbot.api.star": star_api,
            "astrbot.core": core,
            "astrbot.core.utils": utils,
            "astrbot.core.utils.astrbot_path": path_api,
        }
    )

    package = types.ModuleType(PACKAGE_NAME)
    package.__path__ = [str(ROOT)]
    sys.modules[PACKAGE_NAME] = package

    decoder = types.ModuleType(f"{PACKAGE_NAME}.ss_tools_decoder")
    decoder.DuckDecodeError = type("DuckDecodeError", (Exception,), {})
    decoder.decode_duck_image = lambda *args, **kwargs: ("decoded.png", {})
    sys.modules[f"{PACKAGE_NAME}.ss_tools_decoder"] = decoder


_install_import_stubs()
plugin_module = importlib.import_module(f"{PACKAGE_NAME}.main")


class _Result:
    def __init__(self, text):
        self.text = text


class _PersistentStopEvent:
    def __init__(self, message_str):
        self.message_str = message_str
        self.unified_msg_origin = "platform:friend:user"
        self._force_stopped = False

    def plain_result(self, text):
        return _Result(text)

    def stop_event(self):
        self._force_stopped = True

    def is_stopped(self):
        return self._force_stopped

    def get_sender_id(self):
        return "user"

    def is_private_chat(self):
        return True

    def get_platform_id(self):
        return self.unified_msg_origin.split(":", 1)[0]


class _Context:
    def __init__(self):
        self.sent = []

    async def llm_generate(self, **kwargs):
        return SimpleNamespace(completion_text="1girl, blue hair")

    async def send_message(self, umo, chain):
        self.sent.append((umo, chain))


def _make_plugin(**overrides):
    config = {
        "runninghub_api_key": "runninghub-key",
        "workflow_id": "workflow-id",
        "enhance_prompt": True,
        "prompt_output_style": "danbooru_tags",
    }
    config.update(overrides)
    context = _Context()
    return plugin_module.DrawWithDuckPlugin(context, config), context


class DrawFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_draw_continues_after_progress_and_stops_only_when_exhausted(self):
        plugin, _ = _make_plugin()
        event = _PersistentStopEvent("/画图 蓝发少女")
        plugin._enhance_prompt = AsyncMock(
            return_value=("1girl, blue_hair", plugin_module.PROMPT_ENHANCEMENT_SUCCESS)
        )
        plugin._submit_task = AsyncMock(return_value={"taskId": "task-123"})

        release_background = asyncio.Event()

        async def background_polling(task_id, umo):
            await release_background.wait()

        plugin._background_polling = background_polling
        generator = plugin.draw(event)

        progress = await anext(generator)
        self.assertIn("正在润色提示词", progress.text)
        self.assertFalse(event.is_stopped())
        plugin._enhance_prompt.assert_not_awaited()

        submitted = await anext(generator)
        self.assertIn("任务已提交：task-123", submitted.text)
        plugin._enhance_prompt.assert_awaited_once()
        plugin._submit_task.assert_awaited_once()
        self.assertEqual(len(plugin._tasks), 1)
        self.assertFalse(event.is_stopped())

        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        self.assertTrue(event.is_stopped())

        release_background.set()
        await asyncio.gather(*list(plugin._tasks), return_exceptions=True)
        await asyncio.sleep(0)

    async def test_usage_and_config_errors_stop_after_their_reply(self):
        plugin, _ = _make_plugin()
        usage_event = _PersistentStopEvent("/画图")
        usage_generator = plugin.draw(usage_event)

        usage = await anext(usage_generator)
        self.assertIn("用法", usage.text)
        self.assertFalse(usage_event.is_stopped())
        with self.assertRaises(StopAsyncIteration):
            await anext(usage_generator)
        self.assertTrue(usage_event.is_stopped())

        plugin.api_key = ""
        config_event = _PersistentStopEvent("/画图 蓝发少女")
        config_generator = plugin.draw(config_event)
        config_error = await anext(config_generator)
        self.assertIn("runninghub_api_key", config_error.text)
        with self.assertRaises(StopAsyncIteration):
            await anext(config_generator)
        self.assertTrue(config_event.is_stopped())

    async def test_closing_generator_runs_stop_finally(self):
        plugin, _ = _make_plugin()
        event = _PersistentStopEvent("/画图 蓝发少女")
        generator = plugin.draw(event)

        await anext(generator)
        self.assertFalse(event.is_stopped())
        await generator.aclose()
        self.assertTrue(event.is_stopped())

    async def test_draw_help_replies_before_stopping(self):
        plugin, _ = _make_plugin()
        event = _PersistentStopEvent("/画图帮助")
        generator = plugin.draw_help(event)

        help_result = await anext(generator)
        self.assertIn("鸭子图绘图插件", help_result.text)
        self.assertFalse(event.is_stopped())
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        self.assertTrue(event.is_stopped())

    async def test_submit_failure_replies_and_does_not_start_background_task(self):
        plugin, _ = _make_plugin()
        event = _PersistentStopEvent("/画图 蓝发少女")
        plugin._enhance_prompt = AsyncMock(
            return_value=("1girl, blue_hair", plugin_module.PROMPT_ENHANCEMENT_SUCCESS)
        )
        plugin._submit_task = AsyncMock(side_effect=RuntimeError("submit failed"))
        generator = plugin.draw(event)

        await anext(generator)
        failure = await anext(generator)
        self.assertIn("提交任务失败：submit failed", failure.text)
        self.assertFalse(plugin._tasks)
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        self.assertTrue(event.is_stopped())

    async def test_disabled_non_english_prompts_are_rejected_without_submission(self):
        for prompt in ("蓝发少女", "2B站在东京街道"):
            with self.subTest(prompt=prompt):
                plugin, _ = _make_plugin(enhance_prompt=False)
                plugin._enhance_prompt = AsyncMock()
                plugin._submit_task = AsyncMock()
                event = _PersistentStopEvent(f"/画图 {prompt}")
                generator = plugin.draw(event)

                rejection = await anext(generator)

                self.assertIn("输入包含非英文文字", rejection.text)
                self.assertIn("未提交 RunningHub 任务", rejection.text)
                self.assertIn("不会消耗本次绘图点数", rejection.text)
                plugin._enhance_prompt.assert_not_awaited()
                plugin._submit_task.assert_not_awaited()
                self.assertFalse(plugin._kv)
                self.assertFalse(plugin._tasks)
                self.assertFalse(event.is_stopped())
                with self.assertRaises(StopAsyncIteration):
                    await anext(generator)
                self.assertTrue(event.is_stopped())

    async def test_disabled_english_prompt_is_submitted_without_normalization(self):
        plugin, _ = _make_plugin(enhance_prompt=False)
        plugin._submit_task = AsyncMock(return_value={"taskId": "task-direct"})
        plugin._background_polling = AsyncMock()
        event = _PersistentStopEvent("/画图 2B in a rainy Tokyo street")
        generator = plugin.draw(event)

        progress = await anext(generator)
        submitted = await anext(generator)

        self.assertIn("提示词增强已关闭", progress.text)
        self.assertNotIn("正在润色", progress.text)
        self.assertIn("已直接使用英文原提示词", submitted.text)
        submitted_prompt = plugin._submit_task.await_args.args[0]
        self.assertIn("2B in a rainy Tokyo street", submitted_prompt)
        self.assertNotIn("2b_in_a_rainy_tokyo_street", submitted_prompt)
        stored = json.loads(plugin._kv["duck_task_task-direct"])
        self.assertEqual(stored["enhanced_prompt"], "2B in a rainy Tokyo street")
        self.assertEqual(
            stored["prompt_enhancement_status"],
            plugin_module.PROMPT_ENHANCEMENT_DISABLED,
        )
        self.assertNotIn("prompt_delivery_mode", stored)
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        await asyncio.gather(*list(plugin._tasks), return_exceptions=True)

    async def test_disabled_english_prompt_keeps_r18_routing(self):
        plugin, _ = _make_plugin(
            enhance_prompt=False,
            r18_review_enabled=True,
            r18_api_key="r18-key",
            r18_workflow_id="r18-workflow",
        )
        plugin._submit_task = AsyncMock(return_value={"taskId": "task-r18"})
        plugin._background_polling = AsyncMock()
        event = _PersistentStopEvent("/画图 1girl, explicit, bedroom")
        generator = plugin.draw(event)

        await anext(generator)
        await anext(generator)

        route = plugin._submit_task.await_args.args[1]
        self.assertEqual(route["mode"], plugin_module.R18_ROUTE_R18)
        self.assertEqual(route["workflow_id"], "r18-workflow")
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        await asyncio.gather(*list(plugin._tasks), return_exceptions=True)

    async def test_non_english_fallback_statuses_abort_before_runninghub(self):
        statuses = (
            plugin_module.PROMPT_ENHANCEMENT_TIMEOUT,
            plugin_module.PROMPT_ENHANCEMENT_NO_PROVIDER,
            plugin_module.PROMPT_ENHANCEMENT_FAILED,
            plugin_module.PROMPT_ENHANCEMENT_INVALID,
        )
        for status in statuses:
            with self.subTest(status=status):
                plugin, _ = _make_plugin()
                plugin._enhance_prompt = AsyncMock(return_value=("蓝发少女", status))
                plugin._submit_task = AsyncMock()
                event = _PersistentStopEvent("/画图 蓝发少女")
                generator = plugin.draw(event)

                progress = await anext(generator)
                rejection = await anext(generator)

                self.assertIn("正在润色提示词", progress.text)
                self.assertIn("未提交 RunningHub 任务", rejection.text)
                plugin._submit_task.assert_not_awaited()
                self.assertFalse(plugin._kv)
                self.assertFalse(plugin._tasks)
                with self.assertRaises(StopAsyncIteration):
                    await anext(generator)
                self.assertTrue(event.is_stopped())

    async def test_final_prompt_is_revalidated_before_runninghub(self):
        plugin, _ = _make_plugin()
        plugin._enhance_prompt = AsyncMock(
            return_value=("1girl, blue hair", plugin_module.PROMPT_ENHANCEMENT_SUCCESS)
        )
        plugin._build_final_prompt = MagicMock(return_value="masterpiece, 蓝发少女")
        plugin._submit_task = AsyncMock()
        event = _PersistentStopEvent("/画图 蓝发少女")
        generator = plugin.draw(event)

        await anext(generator)
        rejection = await anext(generator)

        self.assertIn("最终正向提示词包含非英文文字", rejection.text)
        self.assertIn("未提交 RunningHub 任务", rejection.text)
        plugin._submit_task.assert_not_awaited()
        self.assertFalse(plugin._kv)
        self.assertFalse(plugin._tasks)
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)

    async def test_prompt_timeout_uses_one_budget_and_falls_back(self):
        plugin, context = _make_plugin()
        event = _PersistentStopEvent("/画图 blue hair")
        plugin.prompt_timeout_seconds = 0.02
        plugin._get_prompt_provider_id = AsyncMock(return_value="provider-id")
        plugin._build_prompt_system_prompt = lambda: "system"
        plugin._build_prompt_user_prompt = lambda prompt: prompt

        async def never_returns(**kwargs):
            await asyncio.Event().wait()

        context.llm_generate = never_returns
        started_at = asyncio.get_running_loop().time()
        prompt, status = await plugin._enhance_prompt(
            event, "2B in a rainy Tokyo street"
        )
        elapsed = asyncio.get_running_loop().time() - started_at

        self.assertEqual(status, plugin_module.PROMPT_ENHANCEMENT_TIMEOUT)
        self.assertEqual(prompt, "2B in a rainy Tokyo street")
        self.assertLess(elapsed, 0.5)

    async def test_prompt_success_returns_enhanced_status(self):
        plugin, _ = _make_plugin()
        event = _PersistentStopEvent("/画图 blue hair")
        plugin._get_prompt_provider_id = AsyncMock(return_value="provider-id")
        plugin._build_prompt_system_prompt = lambda: "system"
        plugin._build_prompt_user_prompt = lambda prompt: prompt

        prompt, status = await plugin._enhance_prompt(event, "blue hair")

        self.assertEqual(status, plugin_module.PROMPT_ENHANCEMENT_SUCCESS)
        self.assertIn("blue_hair", prompt)

    async def test_prompt_fast_failures_retry_twice_then_fall_back(self):
        plugin, context = _make_plugin()
        event = _PersistentStopEvent("/画图 blue hair")
        plugin.prompt_timeout_seconds = 2
        plugin._get_prompt_provider_id = AsyncMock(return_value="provider-id")
        plugin._build_prompt_system_prompt = lambda: "system"
        plugin._build_prompt_user_prompt = lambda prompt: prompt
        context.llm_generate = AsyncMock(side_effect=RuntimeError("provider down"))

        with patch.object(plugin_module.asyncio, "sleep", new=AsyncMock()):
            _, status = await plugin._enhance_prompt(event, "blue hair")

        self.assertEqual(status, plugin_module.PROMPT_ENHANCEMENT_FAILED)
        self.assertEqual(context.llm_generate.await_count, 2)

    async def test_non_english_llm_outputs_retry_then_fall_back_as_invalid(self):
        plugin, context = _make_plugin()
        event = _PersistentStopEvent("/画图 蓝发少女")
        plugin._get_prompt_provider_id = AsyncMock(return_value="provider-id")
        plugin._build_prompt_system_prompt = lambda: "system"
        plugin._build_prompt_user_prompt = lambda prompt: prompt
        context.llm_generate = AsyncMock(
            return_value=SimpleNamespace(completion_text="蓝发少女，东京街道")
        )

        with patch.object(plugin_module.asyncio, "sleep", new=AsyncMock()):
            prompt, status = await plugin._enhance_prompt(event, "蓝发少女")

        self.assertEqual(prompt, "蓝发少女")
        self.assertEqual(status, plugin_module.PROMPT_ENHANCEMENT_INVALID)
        self.assertEqual(context.llm_generate.await_count, 2)

    async def test_non_english_llm_output_can_recover_on_retry(self):
        plugin, context = _make_plugin()
        event = _PersistentStopEvent("/画图 蓝发少女")
        plugin._get_prompt_provider_id = AsyncMock(return_value="provider-id")
        plugin._build_prompt_system_prompt = lambda: "system"
        plugin._build_prompt_user_prompt = lambda prompt: prompt
        context.llm_generate = AsyncMock(
            side_effect=[
                SimpleNamespace(completion_text="蓝发少女"),
                SimpleNamespace(completion_text="1girl, blue hair, Tokyo street"),
            ]
        )

        with patch.object(plugin_module.asyncio, "sleep", new=AsyncMock()):
            prompt, status = await plugin._enhance_prompt(event, "蓝发少女")

        self.assertEqual(status, plugin_module.PROMPT_ENHANCEMENT_SUCCESS)
        self.assertIn("blue_hair", prompt)
        self.assertEqual(context.llm_generate.await_count, 2)

    async def test_llm_output_unusable_after_formatting_uses_raw_fallback(self):
        plugin, context = _make_plugin(prompt_output_style="skill_mixed")
        event = _PersistentStopEvent("/画图 Blue-haired heroine")
        plugin._get_prompt_provider_id = AsyncMock(return_value="provider-id")
        plugin._build_prompt_system_prompt = lambda: "system"
        plugin._build_prompt_user_prompt = lambda prompt: prompt
        context.llm_generate = AsyncMock(
            return_value=SimpleNamespace(completion_text="Prompt: !!!")
        )

        with patch.object(plugin_module.asyncio, "sleep", new=AsyncMock()):
            prompt, status = await plugin._enhance_prompt(
                event, "Blue-haired heroine"
            )

        self.assertEqual(prompt, "Blue-haired heroine")
        self.assertEqual(status, plugin_module.PROMPT_ENHANCEMENT_INVALID)
        self.assertEqual(context.llm_generate.await_count, 2)

    def test_english_compatibility_rejects_non_ascii_letter_scripts(self):
        plugin, _ = _make_plugin()

        self.assertEqual(
            plugin._clean_raw_prompt("  Blue  hair\r\n  Tokyo  "),
            "Blue  hair Tokyo",
        )
        self.assertTrue(plugin._is_english_compatible_prompt("2B, rain, Tokyo"))
        self.assertTrue(plugin._is_english_compatible_prompt("1girl, smile ✨"))
        self.assertFalse(plugin._is_english_compatible_prompt("蓝发少女"))
        self.assertFalse(plugin._is_english_compatible_prompt("2B站在东京街道"))
        self.assertFalse(plugin._is_english_compatible_prompt("café portrait"))
        self.assertFalse(plugin._is_english_compatible_prompt("K portrait"))
        self.assertFalse(plugin._is_english_compatible_prompt("123, !!! ✨"))

    def test_prompt_template_must_preserve_prompt_and_use_english(self):
        missing_placeholder, _ = _make_plugin(prompt_template="masterpiece")
        invalid_format, _ = _make_plugin(prompt_template="masterpiece, {prompt")
        non_english, _ = _make_plugin(prompt_template="杰作, {prompt}")

        self.assertIn("必须包含 {prompt}", missing_placeholder._check_config())
        self.assertIn("格式无效", invalid_format._check_config())
        self.assertIn("只能包含英文", non_english._check_config())

    async def test_timeout_fallback_status_is_saved_and_reported(self):
        plugin, _ = _make_plugin()
        event = _PersistentStopEvent("/画图 blue hair")
        plugin._enhance_prompt = AsyncMock(
            return_value=("blue_hair", plugin_module.PROMPT_ENHANCEMENT_TIMEOUT)
        )
        plugin._submit_task = AsyncMock(return_value={"taskId": "task-timeout"})
        plugin._background_polling = AsyncMock()
        generator = plugin.draw(event)

        await anext(generator)
        submitted = await anext(generator)

        self.assertIn("提示词润色超时", submitted.text)
        stored = json.loads(plugin._kv["duck_task_task-timeout"])
        self.assertEqual(
            stored["prompt_enhancement_status"],
            plugin_module.PROMPT_ENHANCEMENT_TIMEOUT,
        )
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        await asyncio.gather(*list(plugin._tasks), return_exceptions=True)

    async def test_english_fallback_statuses_still_submit_raw_prompt(self):
        statuses = (
            plugin_module.PROMPT_ENHANCEMENT_NO_PROVIDER,
            plugin_module.PROMPT_ENHANCEMENT_FAILED,
            plugin_module.PROMPT_ENHANCEMENT_INVALID,
        )
        for status in statuses:
            with self.subTest(status=status):
                plugin, _ = _make_plugin()
                plugin._enhance_prompt = AsyncMock(
                    return_value=("Blue-haired heroine in Tokyo", status)
                )
                plugin._submit_task = AsyncMock(
                    return_value={"taskId": f"task-{status}"}
                )
                plugin._background_polling = AsyncMock()
                event = _PersistentStopEvent(
                    "/画图 Blue-haired heroine in Tokyo"
                )
                generator = plugin.draw(event)

                await anext(generator)
                submitted = await anext(generator)

                self.assertIn("英文原提示词", submitted.text)
                sent_prompt = plugin._submit_task.await_args.args[0]
                self.assertIn("Blue-haired heroine in Tokyo", sent_prompt)
                with self.assertRaises(StopAsyncIteration):
                    await anext(generator)
                await asyncio.gather(*list(plugin._tasks), return_exceptions=True)

    async def test_background_preflight_failures_are_persisted_and_reported(self):
        cases = {
            "missing": AsyncMock(return_value=None),
            "read_error": AsyncMock(side_effect=RuntimeError("kv unavailable")),
            "invalid_json": AsyncMock(return_value="{invalid json"),
            "non_object": AsyncMock(return_value="[]"),
            "route_error": AsyncMock(
                return_value=json.dumps(
                    {
                        "task_id": "task-bad",
                        "umo": "wrong:friend:user",
                        "route_mode": "r18",
                    }
                )
            ),
        }

        for name, get_kv_mock in cases.items():
            with self.subTest(name=name):
                plugin, context = _make_plugin()
                plugin.get_kv_data = get_kv_mock

                await plugin._background_polling("task-bad", "direct:friend:user")

                persisted = json.loads(plugin._kv["duck_task_task-bad"])
                self.assertEqual(persisted["task_id"], "task-bad")
                self.assertEqual(persisted["status"], "failed")
                self.assertEqual(persisted["umo"], "direct:friend:user")
                self.assertEqual(len(context.sent), 1)
                self.assertEqual(context.sent[0][0], "direct:friend:user")
                self.assertIn("绘图或解码失败", context.sent[0][1].plain_text)

    async def test_background_failure_reporting_is_best_effort(self):
        plugin, context = _make_plugin()
        plugin.get_kv_data = AsyncMock(return_value=None)
        plugin.put_kv_data = AsyncMock(side_effect=RuntimeError("write failed"))
        context.send_message = AsyncMock(side_effect=RuntimeError("send failed"))

        await plugin._background_polling("task-bad", "direct:friend:user")

        plugin.put_kv_data.assert_awaited_once()
        context.send_message.assert_awaited_once()

    async def test_background_success_persists_completed_status(self):
        plugin, _ = _make_plugin()
        task_info = {
            "task_id": "task-ok",
            "umo": "direct:friend:user",
            "route_mode": "normal",
            "workflow_id": "workflow-id",
        }
        plugin._kv["duck_task_task-ok"] = json.dumps(task_info)
        plugin._poll_outputs = AsyncMock(
            return_value={"status": "SUCCESS", "url": "https://example.com/duck.png"}
        )
        plugin._download_and_decode = AsyncMock(
            return_value={"decoded": "decoded.png", "duck": "duck.png"}
        )
        plugin._clean_old_files = MagicMock()

        await plugin._background_polling("task-ok", "direct:friend:user")

        persisted = json.loads(plugin._kv["duck_task_task-ok"])
        self.assertEqual(persisted["status"], "completed")
        self.assertEqual(persisted["send_status"], "sent")
        plugin._poll_outputs.assert_awaited_once()
        plugin._download_and_decode.assert_awaited_once()
        [(umo, chain)] = plugin.context.sent
        self.assertEqual((umo, chain.chain[-1].file), ("direct:friend:user", "decoded.png"))
        plugin._clean_old_files.assert_called_once()

    async def test_done_callback_consumes_unknown_task_exception(self):
        plugin, _ = _make_plugin()

        async def fail_unexpectedly():
            raise RuntimeError("unexpected")

        task = asyncio.create_task(fail_unexpectedly())
        plugin._tasks.add(task)
        task.add_done_callback(plugin._on_background_task_done)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        self.assertTrue(task.done())
        self.assertNotIn(task, plugin._tasks)

    def test_legacy_workflow_settings_are_ignored_for_fixed_nodes(self):
        legacy_config = {
            "prompt_delivery_mode": "workflow_input",
            "prompt_node_id": "93",
            "prompt_field_name": "custom_text",
            "negative_node_id": "98",
            "duck_password_node_id": "99",
            "negative_prompt": "bad anatomy",
            "duck_password": "duck-secret",
        }
        with patch.object(plugin_module.logger, "warning") as warning:
            plugin, _ = _make_plugin(**legacy_config)

        self.assertEqual(warning.call_count, 1)
        warning_text = warning.call_args.args[0]
        for key in plugin_module.LEGACY_WORKFLOW_CONFIG_KEYS:
            self.assertIn(key, warning_text)
        self.assertNotIn("custom_text", warning_text)
        self.assertNotIn("duck-secret", warning_text)
        self.assertEqual(
            plugin._build_node_info_list("1girl, blue hair"),
            [
                {
                    "nodeId": "11",
                    "fieldName": "text",
                    "fieldValue": "1girl, blue hair",
                },
                {
                    "nodeId": "12",
                    "fieldName": "text",
                    "fieldValue": "bad anatomy",
                },
                {
                    "nodeId": "100",
                    "fieldName": "password",
                    "fieldValue": "duck-secret",
                },
            ],
        )
        self.assertFalse(hasattr(plugin, "prompt_delivery_mode"))
        self.assertFalse(hasattr(plugin, "prompt_node_id"))

    def test_empty_optional_overrides_only_write_positive_prompt(self):
        plugin, _ = _make_plugin()

        self.assertEqual(
            plugin._build_node_info_list("1girl, blue hair"),
            [
                {
                    "nodeId": "11",
                    "fieldName": "text",
                    "fieldValue": "1girl, blue hair",
                }
            ],
        )

    def test_parse_resolution_accepts_supported_syntaxes(self):
        plugin, _ = _make_plugin()
        cases = (
            ("1152 864 蓝发少女", (1152, 864), "蓝发少女"),
            ("1152x864 蓝发少女", (1152, 864), "蓝发少女"),
            ("1152X864 蓝发少女", (1152, 864), "蓝发少女"),
            ("1152*864 蓝发少女", (1152, 864), "蓝发少女"),
            ("-s 1152x864 蓝发少女", (1152, 864), "蓝发少女"),
            ("--size 1152x864 蓝发少女", (1152, 864), "蓝发少女"),
            ("1024 1024", (1024, 1024), ""),
            ("1150 865 蓝发少女", (1150, 865), "蓝发少女"),
            ("256x512 蓝发少女", (256, 512), "蓝发少女"),
            ("1152x4096 蓝发少女", (1152, 4096), "蓝发少女"),
            ("2048x512 蓝发少女", (2048, 512), "蓝发少女"),
            ("1 9 蓝发少女", (1, 9), "蓝发少女"),
            ("100000x512 蓝发少女", (100000, 512), "蓝发少女"),
        )
        for raw, expected_resolution, expected_prompt in cases:
            with self.subTest(raw=raw):
                resolution, remaining, error = plugin._parse_resolution(raw)
                self.assertEqual(resolution, expected_resolution)
                self.assertEqual(remaining, expected_prompt)
                self.assertEqual(error, "")

    def test_parse_resolution_does_not_swallow_plain_prompts(self):
        plugin, _ = _make_plugin()
        for raw in ("蓝发少女", "2girls, blue hair", "1152 蓝发少女", "1girl in 2024"):
            with self.subTest(raw=raw):
                resolution, remaining, error = plugin._parse_resolution(raw)
                self.assertIsNone(resolution)
                self.assertEqual(remaining, raw)
                self.assertEqual(error, "")

    def test_parse_resolution_rejects_invalid_sizes(self):
        plugin, _ = _make_plugin()
        cases = (
            "0 864 蓝发少女",
            "1152x0 蓝发少女",
            "0x0 蓝发少女",
            "-s -1x864 蓝发少女",
            "-s 1.5x864 蓝发少女",
            "-s 蓝发少女",
            "-s 1152 蓝发少女",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                resolution, _, error = plugin._parse_resolution(raw)
                self.assertIsNone(resolution)
                self.assertTrue(error)

    def test_legacy_resolution_limits_are_ignored(self):
        plugin, _ = _make_plugin(
            resolution_step=16, resolution_min_side=512, resolution_max_side=2048
        )
        self.assertEqual(
            plugin._parse_resolution("1150x4097 蓝发少女"),
            ((1150, 4097), "蓝发少女", ""),
        )

    def test_parse_resolution_rejected_when_custom_resolution_disabled(self):
        plugin, _ = _make_plugin(custom_resolution_enabled=False)

        resolution, remaining, error = plugin._parse_resolution("1152 864 蓝发少女")

        self.assertIsNone(resolution)
        self.assertEqual(remaining, "蓝发少女")
        self.assertIn("已关闭自定义分辨率", error)

    def test_build_node_info_list_writes_resolution_nodes(self):
        plugin, _ = _make_plugin(negative_prompt="bad anatomy", duck_password="duck-secret")

        self.assertEqual(
            plugin._build_node_info_list("1girl, blue hair", (1152, 864)),
            [
                {"nodeId": "11", "fieldName": "text", "fieldValue": "1girl, blue hair"},
                {"nodeId": "12", "fieldName": "text", "fieldValue": "bad anatomy"},
                {"nodeId": "97", "fieldName": "value", "fieldValue": 1152},
                {"nodeId": "98", "fieldName": "value", "fieldValue": 864},
                {"nodeId": "100", "fieldName": "password", "fieldValue": "duck-secret"},
            ],
        )
        self.assertEqual(
            plugin._build_node_info_list("1girl, blue hair"),
            [
                {"nodeId": "11", "fieldName": "text", "fieldValue": "1girl, blue hair"},
                {"nodeId": "12", "fieldName": "text", "fieldValue": "bad anatomy"},
                {"nodeId": "100", "fieldName": "password", "fieldValue": "duck-secret"},
            ],
        )

    async def test_draw_with_resolution_strips_size_before_enhancement(self):
        plugin, _ = _make_plugin()
        plugin._enhance_prompt = AsyncMock(
            return_value=("1girl, blue_hair", plugin_module.PROMPT_ENHANCEMENT_SUCCESS)
        )
        plugin._submit_task = AsyncMock(return_value={"taskId": "task-res"})
        plugin._background_polling = AsyncMock()
        event = _PersistentStopEvent("/画图 1150x4097 蓝发少女")
        generator = plugin.draw(event)

        progress = await anext(generator)
        self.assertIn("正在润色提示词", progress.text)
        submitted = await anext(generator)

        self.assertIn("任务已提交：task-res", submitted.text)
        self.assertIn("分辨率：1150x4097", submitted.text)
        self.assertEqual(plugin._enhance_prompt.await_args.args[1], "蓝发少女")
        self.assertEqual(plugin._submit_task.await_args.args[2], (1150, 4097))
        stored = json.loads(plugin._kv["duck_task_task-res"])
        self.assertEqual(stored["width"], 1150)
        self.assertEqual(stored["height"], 4097)
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        await asyncio.gather(*list(plugin._tasks), return_exceptions=True)

    async def test_draw_rejects_invalid_resolution_without_submitting(self):
        plugin, _ = _make_plugin()
        plugin._enhance_prompt = AsyncMock()
        plugin._submit_task = AsyncMock()
        event = _PersistentStopEvent("/画图 0 864 蓝发少女")
        generator = plugin.draw(event)

        rejection = await anext(generator)

        self.assertIn("必须为正整数", rejection.text)
        plugin._enhance_prompt.assert_not_awaited()
        plugin._submit_task.assert_not_awaited()
        self.assertFalse(plugin._kv)
        self.assertFalse(plugin._tasks)
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        self.assertTrue(event.is_stopped())

    async def test_config_and_version_contract(self):
        default_plugin, _ = _make_plugin()
        clamped_plugin, _ = _make_plugin(prompt_timeout_seconds=1)
        schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
        metadata = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
        source = (ROOT / "main.py").read_text(encoding="utf-8")

        self.assertEqual(default_plugin.prompt_timeout_seconds, 120)
        self.assertEqual(clamped_plugin.prompt_timeout_seconds, 10)
        self.assertEqual(schema["prompt_timeout_seconds"]["default"], 120)
        for key in plugin_module.LEGACY_WORKFLOW_CONFIG_KEYS:
            self.assertNotIn(key, schema)
        self.assertEqual(schema["custom_resolution_enabled"]["default"], True)
        self.assertEqual(default_plugin.custom_resolution_enabled, True)
        self.assertIn("version: v1.4.0", metadata)
        self.assertIn('    "v1.4.0",', source)


class MirageForwardTests(unittest.IsolatedAsyncioTestCase):
    source = "platform:friend:user"
    target = "platform:GroupMessage:638361326"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plugin, self.context = _make_plugin(
            moss_api_key="key", moss_workflow_id="wf", output_image_mode="duck",
            send_duck_image=True, forward_source_umo=self.source,
        )
        self.plugin._data_dir = lambda: self.root
        self.plugin._submit_task = AsyncMock(return_value={"taskId": "sample"})
        self.plugin._poll_outputs = AsyncMock(return_value={"url": "https://example.org/duck"})
        self.decoded = str(self.root / "sample.png")
        Image.new("RGB", (80, 60), "teal").save(self.decoded)
        self.plugin._download_and_decode = AsyncMock(return_value={"decoded": self.decoded, "duck": "duck.png"})

    async def run_draw(self, command):
        results = [r.text async for r in self.plugin.draw(_PersistentStopEvent(command))]
        self.assertIn("任务已提交", results[-1])
        await asyncio.gather(*list(self.plugin._tasks))
        return json.loads(self.plugin._kv["duck_task_sample"])

    async def test_four_delivery_modes_and_reversed_switches(self):
        layout = json.dumps({"summary": {}, "items": [{"text": "幻影坦克 转发"}],
                             "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx"},
                            ensure_ascii=False, indent=2)
        for flags in ("", "幻影坦克", "转发到638361326", "幻影坦克 转发到638361326", "转发到638361326 幻影坦克"):
            with self.subTest(flags=flags):
                self.context.sent.clear()
                info = await self.run_draw(f"/drawduck {flags} moss 1024x1024 {layout}")
                self.assertEqual(self.plugin._submit_task.await_args.args[0], layout)
                self.assertEqual(info["status"], "completed")
                mirage, forward = "幻影坦克" in flags, "转发" in flags
                self.assertEqual(info["mirage"], mirage)
                self.assertEqual(info["forward_target_umo"], self.target if forward else "")
                path = str(self.root / "mirage" / "sample.png") if mirage else self.decoded
                self.assertEqual([u for u, _ in self.context.sent],
                                 [self.source, self.target] if forward else [self.source])
                original = self.context.sent[0][1]
                if mirage:
                    self.assertEqual([part.file for part in original.chain], [path])
                    self.assertTrue(Path(path).is_file())
                else:
                    self.assertIn("鸭子图", original.plain_text)
                    self.assertEqual(original.chain[-1].file, "duck.png")
                if forward:
                    self.assertEqual([part.file for part in self.context.sent[1][1].chain], [path])
                    self.assertEqual(info["forward_status"], "sent")

    async def test_pending_tasks_keep_their_flags_and_original_target(self):
        p = self.plugin
        p._submit_task.side_effect = [{"taskId": "first"}, {"taskId": "second"}]
        p._enhance_prompt = AsyncMock(return_value=("river", plugin_module.PROMPT_ENHANCEMENT_SUCCESS))
        gate = asyncio.Event()

        async def poll(*args):
            await gate.wait()
            return {"url": "https://example.org/duck"}

        p._poll_outputs = poll
        for command in ("/画图 转发到638361326 river", "/画图 转发到123456 anima 画一辆 幻影坦克 转发到987654 海报"):
            results = [r.text async for r in p.draw(_PersistentStopEvent(command))]
            self.assertIn("任务已提交", results[-1])
        p._enhance_prompt.assert_awaited_with(unittest.mock.ANY, "画一辆 幻影坦克 转发到987654 海报")
        gate.set()
        await asyncio.gather(*list(p._tasks))
        second_target = "platform:GroupMessage:123456"
        self.assertCountEqual([u for u, _ in self.context.sent], [self.source, self.source, self.target, second_target])
        for key, expected in (("first", self.target), ("second", second_target)):
            info = json.loads(p._kv[f"duck_task_{key}"])
            self.assertEqual((info["mirage"], info["forward_target_umo"]), (False, expected))

    async def test_forward_rejected_before_generation(self):
        for private, source, flag, reason in (
            (False, self.source, "转发到638361326", "私聊"),
            (True, "platform:friend:other", "转发到638361326", "无权"),
            (True, "", "转发到638361326", "配置"),
            (True, self.source, "转发", "群号"),
            (True, self.source, "转发到", "群号"),
            (True, self.source, "转发到12abc", "群号"),
            (True, self.source, "转发到123 转发到456", "一个目标群"),
        ):
            with self.subTest(reason=reason, flag=flag):
                self.plugin.forward_source_umo = source
                event = _PersistentStopEvent(f"/画图 {flag} blue sky")
                event.is_private_chat = lambda: private
                results = [r.text async for r in self.plugin.draw(event)]
                self.assertEqual(len(results), 1)
                self.assertIn(reason, results[0])
                self.plugin._submit_task.assert_not_awaited()
                self.assertFalse(self.context.sent)

    async def test_encoding_failure_never_sends_uncovered_image(self):
        Path(self.decoded).unlink()
        info = await self.run_draw("/画图 幻影坦克 转发到638361326 blue sky")
        self.assertEqual(info["status"], "failed")
        self.assertEqual(len(self.context.sent), 1)
        umo, msg = self.context.sent[0]
        self.assertEqual(umo, self.source)
        self.assertIn("APNG 生成失败", msg.plain_text)
        self.assertFalse(any(hasattr(part, "file") for part in msg.chain))

    async def test_failed_or_uncertain_forward_keeps_original_and_is_not_retried(self):
        for failure, expected in ((False, "failed"), (RuntimeError("retcode=1200"), "platform_timeout")):
            with self.subTest(status=expected):
                send = self.context.send_message = AsyncMock(side_effect=[True, failure, True])
                info = await self.run_draw("/画图 转发到638361326 blue sky")
                self.assertEqual(info["status"], "completed")
                self.assertEqual(info["send_status"], "sent")
                self.assertEqual(info["forward_status"], expected)
                self.assertEqual([call.args[0] for call in send.await_args_list],
                                 [self.source, self.target, self.source])
                self.assertIn("转发", send.await_args_list[-1].args[1].plain_text)

    async def test_group_upload_starts_while_private_receipt_is_pending(self):
        for error, expected in ((RuntimeError("WebSocket API call timeout"), "platform_timeout"),
                                (RuntimeError("connection closed"), "failed")):
            with self.subTest(expected=expected):
                group_started = asyncio.Event()
                calls = []

                async def send(umo, chain):
                    calls.append((umo, chain))
                    if umo == self.target:
                        group_started.set()
                    elif any(hasattr(part, "file") for part in chain.chain):
                        await asyncio.wait_for(group_started.wait(), 1)
                        raise error
                    return True

                self.context.send_message = send
                info = await self.run_draw("/画图 幻影坦克 转发到638361326 blue sky")
                self.assertEqual(info["status"], "completed")
                self.assertEqual(info["send_status"], expected)
                self.assertEqual(info["forward_status"], "sent")
                self.assertEqual([u for u, c in calls if any(hasattr(p, "file") for p in c.chain)],
                                 [self.source, self.target])
                self.assertEqual(len(calls), 3)
                self.assertEqual(calls[-1][0], self.source)
                self.assertNotIn("解码失败", calls[-1][1].plain_text)
                if expected == "platform_timeout":
                    self.assertIn("可能仍在上传", calls[-1][1].plain_text)

    def test_poster_and_playback_frame_at_different_aspect_ratios(self):
        for size in ((256, 256), (480, 160), (160, 480)):
            with self.subTest(size=size):
                original = Image.new("RGBA", size, (20, 60, 80, 180))
                ImageDraw.Draw(original).line((0, 0, *size), fill="red", width=5)
                original.save(self.decoded)
                output = self.root / "mirage" / "sample.png"
                plugin_module.save_mirage(self.decoded, output)
                with Image.open(output) as animation:
                    self.assertFalse(animation.info.get("default_image", False))
                    self.assertEqual(animation.info["loop"], 1)
                    self.assertEqual(animation.n_frames, 2)
                    self.assertEqual(animation.size, size)
                    poster = animation.convert("L")
                    self.assertEqual(poster.getextrema(), (0, 255))
                    left, top, right, bottom = ImageChops.invert(poster).getbbox()
                    self.assertGreater(min(left, top, size[0]-right, size[1]-bottom), 0)
                    self.assertAlmostEqual(left + right, size[0], delta=4)
                    self.assertAlmostEqual(top + bottom, size[1], delta=4)
                    animation.seek(1)
                    self.assertEqual(animation.convert("RGBA").tobytes(), original.tobytes())


class ModelRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_moss_layout_preserves_chinese_text_and_boxes_in_runninghub_payload(self):
        prompt = json.dumps(
            {
                "summary": {"canvas": "multi_panel", "caption": "A four-panel comic"},
                "items": [
                    {
                        "label": "text",
                        "caption": "Speech bubble",
                        "text": "这是中国护照。\n  请看！",
                        "bbox": [-240, -128, -160, 112],
                    }
                ],
                "bbox_coord_space": "abs_centralized",
                "bbox_format": "yxyx",
            },
            ensure_ascii=False,
            indent=2,
        )
        for enhance_prompt in (False, True):
            with self.subTest(enhance_prompt=enhance_prompt):
                plugin, _ = _make_plugin(
                    enhance_prompt=enhance_prompt,
                    moss_api_key="moss-key",
                    moss_workflow_id="moss-workflow",
                    moss_prompt_template="plugin prefix, {prompt}",
                )
                plugin._enhance_prompt = AsyncMock()
                plugin._background_polling = AsyncMock()
                response = SimpleNamespace(
                    status=200, text=AsyncMock(return_value='{"taskId":"layout"}')
                )
                request = MagicMock()
                request.__aenter__ = AsyncMock(return_value=response)
                request.__aexit__ = AsyncMock(return_value=False)
                plugin.session = SimpleNamespace(post=MagicMock(return_value=request))

                event = _PersistentStopEvent(f"/画图 moss 9:16 {prompt}")
                results = [result.text async for result in plugin.draw(event)]

                self.assertIn("任务已提交：layout", results[-1])
                plugin._enhance_prompt.assert_not_awaited()
                fields = plugin.session.post.call_args.kwargs["json"]["nodeInfoList"]
                self.assertEqual(
                    fields,
                    [
                        {"nodeId": "1360", "fieldName": "prompt", "fieldValue": prompt},
                        {"nodeId": "7", "fieldName": "width", "fieldValue": 1088},
                        {"nodeId": "7", "fieldName": "height", "fieldValue": 1936},
                    ],
                )
                await asyncio.gather(*list(plugin._tasks))

    async def test_model_commands_submit_and_poll_with_matching_credentials(self):
        plugin, _ = _make_plugin(
            enhance_prompt=False,
            moss_api_key="moss-key",
            moss_workflow_id="moss-workflow",
            moss_api_base="https://moss.example",
            moss_query_api_base="https://moss-query.example",
            artist_mode="fixed",
            artist_id="@tare",
        )
        plugin._submit_task = AsyncMock(
            side_effect=[{"taskId": "moss-task"}, {"taskId": "anima-task"}]
        )
        plugin._background_polling = AsyncMock()
        # Interleave commands on the same instance; selection must stay local to each task.
        moss = plugin.draw(_PersistentStopEvent("/画图 MoSs 9:16 misty river"))
        anima = plugin.draw(_PersistentStopEvent("/画图 anima blue hair"))
        await anext(moss)
        await anext(anima)
        await anext(moss)
        await anext(anima)
        for generator in (moss, anima):
            with self.assertRaises(StopAsyncIteration):
                await anext(generator)
        await asyncio.gather(*list(plugin._tasks))
        calls = plugin._submit_task.await_args_list
        self.assertEqual(calls[0].args[0], "misty river")
        self.assertEqual(calls[0].args[2], (1088, 1936))
        self.assertIn("anime screenshot", calls[1].args[0])
        self.assertTrue(calls[1].args[0].startswith("@tare, "))
        for task_id, model, key, workflow in (
            ("moss-task", "moss", "moss-key", "moss-workflow"),
            ("anima-task", "anima", "runninghub-key", "workflow-id"),
        ):
            info = json.loads(plugin._kv[f"duck_task_{task_id}"])
            self.assertEqual(info["model"], model)
            route = plugin._route_from_task_info(info)
            self.assertEqual(route["api_key"], key)
            self.assertEqual(route["workflow_id"], workflow)
            self.assertNotIn(key, plugin._kv[f"duck_task_{task_id}"])
        route = calls[0].args[1]
        self.assertEqual(route["api_base"], "https://moss.example")
        self.assertEqual(route["query_api_base"], "https://moss-query.example")

    async def test_moss_submits_to_its_endpoint_with_its_key_and_instance(self):
        plugin, _ = _make_plugin(
            moss_api_key="moss-key",
            moss_workflow_id="moss-workflow",
            moss_api_base="https://moss.example",
            negative_prompt="ANIMA negative override",
            duck_password="duck-secret",
        )
        response = SimpleNamespace(
            status=200, text=AsyncMock(return_value='{"taskId":"ok"}')
        )
        request = MagicMock()
        request.__aenter__ = AsyncMock(return_value=response)
        request.__aexit__ = AsyncMock(return_value=False)
        plugin.session = SimpleNamespace(post=MagicMock(return_value=request))
        route = plugin._select_runninghub_route("river", "moss")
        await plugin._submit_task("river", route, (1408, 1120))
        args, kwargs = plugin.session.post.call_args
        self.assertEqual(
            args[0], "https://moss.example/openapi/v2/run/workflow/moss-workflow"
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer moss-key")
        self.assertEqual(kwargs["json"]["instanceType"], "plus")
        self.assertEqual(
            kwargs["json"]["nodeInfoList"],
            [
                {"nodeId": "1360", "fieldName": "prompt", "fieldValue": "river"},
                {"nodeId": "7", "fieldName": "width", "fieldValue": 1408},
                {"nodeId": "7", "fieldName": "height", "fieldValue": 1120},
                {"nodeId": "1539", "fieldName": "password", "fieldValue": "duck-secret"},
            ],
        )

    async def test_missing_moss_settings_or_invalid_sizes_never_submit(self):
        cases = (
            ({}, "/画图 moss river", "moss_api_key"),
            ({"moss_api_key": "key"}, "/画图 moss river", "moss_workflow_id"),
            ({}, "/画图 moss 1409x1120 river", "16 的倍数"),
            ({}, "/画图 moss 1408x1121 river", "16 的倍数"),
            ({}, "/画图 moss 5:4 river", "不支持比例"),
            ({"custom_resolution_enabled": False}, "/画图 moss 1:1 river", "已关闭自定义分辨率"),
        )
        for config, message, error in cases:
            with self.subTest(message=message, config=config):
                plugin, _ = _make_plugin(**config)
                plugin._enhance_prompt = AsyncMock()
                plugin._submit_task = AsyncMock()
                results = [
                    r.text async for r in plugin.draw(_PersistentStopEvent(message))
                ]
                self.assertEqual(len(results), 1)
                self.assertIn(error, results[0])
                plugin._enhance_prompt.assert_not_awaited()
                plugin._submit_task.assert_not_awaited()

    def test_moss_accepts_exact_sizes_and_presets_and_keeps_workflow_defaults(self):
        plugin, _ = _make_plugin(negative_prompt="ANIMA negative override")
        for value, size in (
            ("1408x1120", (1408, 1120)),
            ("1408×1120", (1408, 1120)),
            ("1408 1120", (1408, 1120)),
            ("-s 1408x1120", (1408, 1120)),
            ("16:9", (1936, 1088)),
            ("--size 21:9", (2208, 944)),
            *plugin_module.MOSS_RESOLUTION_PRESETS.items(),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    plugin._parse_resolution(f"{value} river", "moss"),
                    (size, "river", ""),
                )
        self.assertEqual(plugin._parse_resolution("river", "moss"), (None, "river", ""))
        self.assertEqual(
            plugin._build_node_info_list("river", model="moss"),
            [{"nodeId": "1360", "fieldName": "prompt", "fieldValue": "river"}],
        )

    def test_moss_config_is_independent_of_anima_and_templates_are_separate(self):
        plugin, _ = _make_plugin(
            runninghub_api_key="",
            workflow_id="",
            prompt_template="invalid",
            moss_api_key="moss-key",
            moss_workflow_id="moss-workflow",
        )
        self.assertEqual(plugin._check_config("moss"), "")
        self.assertIn("runninghub_api_key", plugin._check_config("anima"))
        self.assertEqual(plugin._build_final_prompt("river", "moss"), "river")
        plugin.moss_prompt_template = "{broken}"
        self.assertIn("moss_prompt_template", plugin._check_config("moss"))

    def test_moss_r18_never_switches_to_anima_workflow(self):
        plugin, _ = _make_plugin(
            r18_review_enabled=True,
            r18_api_key="anima-r18-key",
            moss_api_key="moss-key",
            moss_workflow_id="moss-workflow",
        )
        with self.assertRaisesRegex(RuntimeError, "moss_r18_api_key"):
            plugin._select_runninghub_route("explicit", "moss")
        plugin.moss_r18_api_key = "moss-r18-key"
        with self.assertRaisesRegex(RuntimeError, "moss_r18_workflow_id"):
            plugin._select_runninghub_route("explicit", "moss")
        plugin.moss_r18_workflow_id = "moss-r18-workflow"
        route = plugin._select_runninghub_route("explicit", "moss")
        self.assertEqual(route["api_key"], "moss-r18-key")
        self.assertEqual(route["workflow_id"], "moss-r18-workflow")
        # Polling must retain the submitted route even if review is later disabled.
        plugin.r18_review_enabled = False
        saved = {"model": "moss", "route_mode": "r18", "workflow_id": "submitted-id"}
        self.assertEqual(
            plugin._route_from_task_info(saved)["workflow_id"], "submitted-id"
        )
        self.assertEqual(plugin._route_from_task_info(saved)["api_key"], "moss-r18-key")

    def test_default_and_explicit_model_prefixes_preserve_prompt_words(self):
        plugin, _ = _make_plugin()
        for arg, expected in (
            ("river covered in moss", ("anima", "river covered in moss")),
            ("anima river", ("anima", "river")),
            ("MOSS -s 1536x1024 river", ("moss", "-s 1536x1024 river")),
            ("moss", ("moss", "")),
        ):
            self.assertEqual(plugin._parse_model(arg), expected)
        self.assertEqual(plugin._route_from_task_info({})["api_key"], "runninghub-key")

    def test_moss_custom_size_workflow_exposes_active_latent_and_duck_output(self):
        ui = json.loads(
            (ROOT / "workflows/moss_duck_custom_size.json").read_text(encoding="utf-8")
        )
        nodes = {node["id"]: node for node in ui["nodes"]}
        links = {link[0]: link for link in ui["links"]}
        self.assertNotIn(8, nodes)
        for lid, origin, os, target, ts, _ in links.values():
            self.assertIn(lid, nodes[origin]["outputs"][os]["links"])
            self.assertEqual(nodes[target]["inputs"][ts]["link"], lid)

        latent = nodes[7]
        self.assertEqual(latent["type"], "EmptyFlux2LatentImage")
        defaults = latent["widgets_values_named"]
        self.assertEqual(
            (defaults["width"], defaults["height"]),
            plugin_module.MOSS_RESOLUTION_PRESETS["16:9"],
        )
        for node_id, field, source in (
            (19, "latent_image", 7),
            (22, "samples", 19),
            (1539, "images", 22),
            (1531, "images", 1539),
        ):
            self.assertEqual(nodes[node_id]["mode"], 0)
            link = next(p["link"] for p in nodes[node_id]["inputs"] if p["name"] == field)
            self.assertEqual(links[link][1], source)

        plugin, _ = _make_plugin(duck_password="duck-secret")
        for override in plugin._build_node_info_list("river", (1408, 1120), "moss"):
            node = nodes[int(override["nodeId"])]
            port = next(p for p in node["inputs"] if p["name"] == override["fieldName"])
            self.assertIsNone(port.get("link"))

    def test_moss_workflow_ui_and_api_have_consistent_links_and_duck_output(self):
        ui = json.loads(
            (ROOT / "workflows/moss_sft_bf16_duck.json").read_text(encoding="utf-8")
        )
        api = json.loads(
            (ROOT / "workflows/moss_sft_bf16_duck_api.json").read_text(encoding="utf-8")
        )
        nodes = {n["id"]: n for n in ui["nodes"]}
        self.assertEqual(len(nodes), len(ui["nodes"]))
        for lid, origin, os, target, ts, _ in ui["links"]:
            self.assertIn(lid, nodes[origin]["outputs"][os]["links"])
            self.assertEqual(nodes[target]["inputs"][ts]["link"], lid)
            field = nodes[target]["inputs"][ts]["name"]
            self.assertEqual(api[str(target)]["inputs"][field], [str(origin), os])
        self.assertIsNone(
            next(p for p in nodes[11]["inputs"] if p["name"] == "text")["link"]
        )
        self.assertEqual(api["11"]["class_type"], "CLIPTextEncode")
        self.assertEqual(api["12"]["class_type"], "CLIPTextEncode")
        self.assertEqual(api["40"]["inputs"]["width"], ["97", 0])
        self.assertEqual(api["40"]["inputs"]["height"], ["98", 0])
        self.assertEqual(api["86"]["inputs"]["images"], ["100", 0])
        self.assertEqual(api["100"]["class_type"], "DuckHideNode")
        self.assertEqual(api["100"]["inputs"]["images"], ["31", 0])
        self.assertEqual(api["20"]["inputs"]["steps"], 50)
        self.assertEqual(api["41"]["inputs"]["shift"], 5)
        self.assertNotIn("TextGenerate", {n["class_type"] for n in api.values()})


if __name__ == "__main__":
    unittest.main()
