# astrbot_plugin_draw_with_duck

AstrBot 鸭子图绘图插件。用户发送 `/画图 提示词` 后，插件默认使用已配置模型按照同目录 `SKILL.md` 的 ANIMA3 规则增强并翻译提示词，调用 RunningHub 工作流生成鸭子图，再用 [copyangle/SS_tools](https://github.com/copyangle/SS_tools) 兼容解码逻辑提取原图。

## 功能

- `/画图 <提示词>`：文生图。
- `/画图 anima <提示词>`、`/画图 moss <提示词>`：选择对应模型的 API Key 和工作流；省略模型时默认 ANIMA，模型名不区分大小写。
- `/画图 <宽> <高> <提示词>`、`/画图 <宽>x<高> <提示词>`、`/画图 -s <宽>x<高> <提示词>`：指定首段生成分辨率。
- `/画图帮助`：查看简要用法。
- 开启提示词增强时，可选择已配置的模型 Provider，按 `SKILL.md` 规则增强并翻译提示词。
- 可配置最终 prompt 是否强制规范化为 Danbooru tag 格式；不会联网校验真实 Danbooru tag 库。
- 可选择提示词输出风格：严格 Danbooru tag、SKILL.md 混合格式，或基础 tag + 英文自然语言描述。
- 可配置画师：不添加、指定一个画师，或每次从候选列表随机抽取。
- 可选开启 R18 审查：基于增强结果或英文直投提示词本地判断，命中后自动切换到 R18 专用 RunningHub API Key 和工作流。
- 最终提示词写入所选工作流的输入节点。ANIMA 使用 `11.text`，MOSS 使用 `1360.prompt`，可直接接收含中文对白的布局 JSON。
- 调用 RunningHub `/openapi/v2/run/workflow/{workflowId}` 提交已发布工作流。
- 下载鸭子图后本地解码，可按配置发送解码后的原图或未解码的鸭子图。
- 当发送鸭子图时，会附带 `https://duck.airush.top/` 提示用户可在线解码查看原图。
- 回图与群转发分别发送和记录结果。QQ 发送回执超时时，仅在发起会话提示图片可能仍在上传，不自动重复发送。

## 配置

必须填写：

- `runninghub_api_key`：ANIMA RunningHub API Key。
- `workflow_id`：ANIMA RunningHub 工作流 ID，默认已填入 `2055280648360873986`。

使用 MOSS 时另填 `moss_api_key`、`moss_workflow_id`。MOSS 可以独立配置使用，不要求先配置 ANIMA；不会自动回退到 ANIMA 的 Key 或工作流。

```text
/画图 anima 蓝发机器人少女
/画图 moss 16:9 雨夜古城
/画图 moss 1408x1120 山间瀑布
```

模型名放在尺寸和提示词之前。不写模型保留旧用法。

### 幻影坦克与私聊转发

在模型名前加上 `幻影坦克`、`转发到<群号>`，按空格分隔。群号紧跟“转发到”。两个开关都只对本次生图生效，可以交换顺序。

| 指令 | 发起会话的最终结果 | 指定聊天 |
| --- | --- | --- |
| `/画图 moss 1024x1024 雨夜古城` | 按原配置发图 | 不发送 |
| `/画图 幻影坦克 moss 1024x1024 雨夜古城` | 一张 APNG | 不发送 |
| `/画图 转发到638361326 moss 1024x1024 雨夜古城` | 按原配置发图 | 一张解码原图 |
| `/画图 幻影坦克 转发到638361326 moss 1024x1024 雨夜古城` | 一张 APNG | 同一张 APNG |

在你与机器人的私聊中发送 `/sid`，把返回的完整 UMO 填入 `forward_source_umo`，留空关闭转发。只有这个私聊能发起转发。每次在指令中指定一个机器人已加入的 QQ 群，无需查询目标群 SID。机器人从当前 QQ 实例发图，目标群只收到图片，进度和错误都留在发起会话。

幻影坦克在本地解码鸭子图后生成。APNG 以白底黑字的“点开查看原图”为第一帧，播放一次后停在原尺寸成图。QQ 若只显示静态预览，两处都可能只看到封面；若在列表自动播放，里图也可能直接显示。

### 模型与输出配置

MOSS 配置：

- `moss_api_key`：对应 RunningHub API Key，可与 ANIMA 相同，但需单独填写。
- `moss_workflow_id`：导入并发布 [MOSS 自定义尺寸工作流](workflows/moss_duck_custom_size.json)，填写 RunningHub 分配的工作流 ID。
- `moss_api_base`：MOSS 提交与旧版结果查询地址，留空沿用 `api_base`。
- `moss_query_api_base`：MOSS V2 查询地址，留空沿用 MOSS 提交地址。
- `moss_instance_type`：默认 `plus`，使用 48G 实例。附带工作流使用 BF16 主模型与 BF16 文本编码器。
- `moss_prompt_template`：默认 `{prompt}`。两种模型共用现有的增强开关、输出风格和 Provider。MOSS 的画师串和负向提示词由工作流提供，插件的画师和负向提示词配置仅用于 ANIMA。
- `moss_r18_api_key`、`moss_r18_workflow_id`：仅全局 `r18_review_enabled` 开启且 MOSS 提示词命中时使用。未配置则报错，不会串到 ANIMA R18 工作流。

模型选择按任务记录，后台查询结果也使用对应模型的 Key 和查询地址。旧任务记录没有模型字段时按 ANIMA 处理。

常用可选项：

- `output_image_mode`：输出图片模式。`decoded` 发送解码后的原图；`duck` 发送未解码的鸭子图并附带在线解码地址。
- `r18_review_enabled`：是否开启 R18 审查与自动路由。开启后会检查增强结果或英文直投提示词，不联网、不调用 LLM 审查。
- `r18_api_key`：R18 专用 RunningHub API Key。仅在开启审查且命中 R18 时使用。
- `r18_workflow_id`：R18 专用工作流 ID，默认 `2060002715337584642`。该工作流需与普通工作流使用相同节点 ID。
- `enhance_prompt`：开启时增强并翻译普通提示词，关闭时普通提示词须用英文。MOSS 布局 JSON 无论开关状态都会原样提交。
- `prompt_output_style`：提示词增强输出风格。`danbooru_tags` 为严格 tag；`skill_mixed` 遵循 `SKILL.md` 的 tag + 短句；`natural_english` 为少量基础 tag + 2-3 句英文自然语言画面描述，不是纯 tag 模式。
- `prompt_danbooru_tag_format`：兼容旧配置。未配置 `prompt_output_style` 时才会用于映射输出风格。
- `instance_type`：RunningHub 实例类型，`default` 为 24G 显存，`plus` 为 48G 显存。
- `use_personal_queue`：是否使用个人独占队列。
- `retain_seconds`：实例保留时长，通常仅企业共享 API Key 生效。
- `prompt_provider_id`：提示词增强/翻译使用的模型 Provider，留空时自动选择当前会话模型。
- `prompt_timeout_seconds`：提示词增强最长等待时间，默认 120 秒、最小 10 秒。超时后仅英文原提示词会降级提交；非英文输入会中止，不创建 RunningHub 任务。
- `prompt_template`：最终正向提示词模板，`{prompt}` 会替换为增强结果或英文直投提示词。
- `artist_mode`：ANIMA 画师选择模式。`none` 不添加画师，`fixed` 使用 `artist_id`，`random` 从 `artist_random_list` 随机抽取。
- `artist_id`：指定画师 ID。可以填 `unohana pochiko`，插件会规范化为 `@unohana_pochiko`。
- `artist_random_list`：随机画师候选列表，支持换行、逗号、分号分隔，也支持 `@tare@umi` 这种连续写法。
- `show_enhanced_prompt`：提交任务后显示实际发送给 RunningHub 的最终正向提示词，包含 `prompt_template` 中的预设内容。
- `duck_password`：如果希望鸭子图加密，填写密码；解码时也会使用同一密码。
- `custom_resolution_enabled`：是否允许用户在命令里自定义分辨率，默认开启。关闭后带尺寸的命令会被拒绝并提示去掉尺寸。
- `negative_prompt`：覆盖 ANIMA 的负向提示词，留空时使用工作流的值。
- `send_duck_image`：兼容旧配置，仅在 `output_image_mode=decoded` 时作为附加鸭子图备份开关。

默认随机画师列表：

`@tare`, `@umi`, `@hjl`, `@unohana_pochiko`, `@ningen_mame`, `@sugimura_tomokazu`, `@jyt`, `@navy`, `@seungju_lee`, `@herio`, `@c.honey`, `@nahanmin`, `@misheng_liu_yin`, `@haruki_(colorful_macaron)`, `@daeho_cha`, `@yusan`, `@yue`, `@mokokoiro`, `@renge`, `@minowa_sukyaru`, `@chigusa_minori`

`natural_english` 示例输出：

`1girl, solo, Ijichi Nijika, Bocchi the Rock!, A cheerful anime girl, Ijichi Nijika, is smiling while standing on a Japanese street during the daytime. She has short blonde hair with a side ponytail and bright yellow eyes. The atmosphere is warm, lively, and relaxed, with soft natural light, clean line art, and delicate anime-style details.`

## SKILL.md

插件会在运行时读取同目录 `SKILL.md`，并把它作为 LLM 提示词增强/翻译的主要规则。修改 `SKILL.md` 后需要热重载或重启插件才会生效。若文件缺失或读取失败，插件会回退到内置的简化 ANIMA3/Danbooru 指令，不会阻塞绘图。

## 工作流节点

ANIMA 使用以下节点。仓库内的 `workflow.json` 是旧版 ANIMA 历史参考。采样步数、CFG、seed 使用已发布工作流的设置。

- 正向提示词：节点 `11` 的 `text`
- 负向提示词：节点 `12` 的 `text`
- 首段生成宽度：节点 `97` 的 `value`（仅当命令带分辨率时下发）
- 首段生成高度：节点 `98` 的 `value`（仅当命令带分辨率时下发）
- DuckHideNode 密码：节点 `100` 的 `password`
- 最终 SaveImage 输出：约定节点 `86`，仅保存鸭子图。插件实际取接口返回的首个图片 URL，不依赖输出节点 ID。

ANIMA 的 `11.text` 必须保持未连线，由插件直接写入最终英文提示词。`97` 和 `98` 为 `INTConstant`，分别连到空 Latent 的宽高输入。

MOSS 使用 `1360.prompt` 接收正向提示词，保留节点 `1359` 的固定前缀和节点 `5` 的负向提示词。节点 `7` 是 `EmptyFlux2LatentImage`，`width` 和 `height` 直接接收像素尺寸。鸭子图密码写入 `1539.password`，由节点 `1531` 输出鸭子图。普通与 R18 工作流需使用各自模型的相同节点映射。已有独立的 MOSS R18 工作流时，可在其画布上同样更新节点 `7` 并取消旧的宽高连线。

### 自定义分辨率语法

```
/画图 1152 864 蓝发机器人少女
/画图 1152x864 蓝发机器人少女
/画图 -s 1152x864 蓝发机器人少女   # --size 亦可
/画图 moss 1408x1120 山间瀑布
/画图 moss 16:9 雨夜古城
```

- ANIMA 接受正整数宽高，例如 `1150x865`。当前线上 ANIMA 工作流会把首段生成结果的长边放大到 2048 再精修。
- MOSS 接受宽、高都为 16 的正整数倍的自定义尺寸。用比例时，插件选取下表约 2 MP 的尺寸。省略尺寸时使用工作流默认值，新版工作流默认为 `1936×1088`。

| MOSS 比例 | 宽 × 高 |
| --- | --- |
| `1:1` | 1456 × 1456 |
| `2:3` | 1184 × 1776 |
| `3:2` | 1776 × 1184 |
| `3:4` | 1248 × 1680 |
| `4:3` | 1680 × 1248 |
| `9:16` | 1088 × 1936 |
| `16:9` | 1936 × 1088 |
| `21:9` | 2208 × 944 |

### 提示词降级规则

- MOSS 布局 JSON：输入为包含 `summary`、`items` 的模型用 JSON，坐标标记为 `abs_centralized` / `yxyx` 时，直接写入 `1360.prompt`。插件保留中文对白、换行和坐标，跳过润色和 `moss_prompt_template`。工作流仍会拼接节点 `1359` 的正向前缀。
- 增强成功：格式化模型返回的英文提示词，写入 ANIMA 的 `11.text` 或 MOSS 的 `1360.prompt`。
- 增强关闭：普通提示词仅支持英文直投。
- 增强超时、无可用 Provider 或连续失败：英文原提示词可以降级提交；非英文输入会中止，并明确说明没有创建 RunningHub 任务。
- LLM 返回非英文文本：视为无效结果并重试，不能把非英文内容直接送入最终文本编码节点。

升级自旧版本时，`prompt_delivery_mode`、`prompt_node_id`、`prompt_field_name`、`negative_node_id`、`duck_password_node_id` 等旧配置会被忽略，并在插件启动时记录一次迁移警告。

## 依赖

插件只依赖 `aiohttp`、`numpy`、`pillow`。SS_tools 的 ComfyUI 节点依赖较重，本插件仅内置鸭子图解码所需的轻量兼容实现。
