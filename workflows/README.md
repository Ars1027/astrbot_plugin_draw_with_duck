# MOSS SFT BF16 鸭子图工作流

当前插件使用 [moss_duck_custom_size.json](moss_duck_custom_size.json)。它基于 `MOSS动漫工作流_Duck.json`，通过节点 `7` 的 `width` 和 `height` 直接设置画布尺寸，保留原工作流的模型、LoRA、采样和鸭子图输出。导入 RunningHub 后发布，并将工作流 ID 配置到 `moss_workflow_id`。尺寸预设见[插件 README](../README.md#工作流节点)。

以下为历史工作流及其旧版使用说明。

- `moss_sft_bf16_duck.json`：ComfyUI / RunningHub 画布导入文件，基于用户提供的 MOSS 工作流修改。
- `moss_sft_bf16_duck_api.json`：同一拓扑的 API 格式，固定种子，供检查或直接调用 ComfyUI `/prompt` 使用；插件实际调用的是 RunningHub 已发布工作流。

## 参数

| 项目 | 设置 |
| --- | --- |
| 主模型 | `moss_image_sft_bf16.safetensors` |
| 文本编码器 | `qwen3.5_9b_bf16.safetensors`，类型 `moss_image` |
| VAE | `flux2-vae.safetensors` |
| 采样器 / 调度器 | `euler` / `simple` |
| 步数 / CFG | 50 / 3 |
| Flow Shift | `ModelSamplingAuraFlow`，5，`flow` |
| 负分支跳层 | 单流第 22 层，区间 0～1 |
| 默认原图尺寸 | 1536×1024，batch 1 |
| 种子 | 画布版每次随机；API 版为固定示例值，可自行修改 `22.noise_seed` |
| 鸭子图 | `compress=2`，默认密码为空 |

参考 [OpenMOSS 推理配置](https://github.com/OpenMOSS/MOSS-Image#-sampling-settings)。保留附件中的 BF16 文本编码器和 VAE；不加载加速或去条纹 LoRA，不增加超分阶段。

## 安装与发布

1. 更新到支持 MOSS-Image 的 ComfyUI（文生图要求 0.42.0 或更新版）。
2. 安装 [ComfyUI-KJNodes](https://github.com/kijai/ComfyUI-KJNodes) 的 `INTConstant` 和 [copyangle/SS_tools](https://github.com/copyangle/SS_tools) 的 `DuckHideNode`。本导出按当前 SS_tools 的布尔型 `combine_video` 接口构建；若平台使用旧版节点，需更新或在界面重新添加 DuckHideNode 后保留 ID 100。
3. 从 [Comfy-Org/MOSS-Image](https://huggingface.co/Comfy-Org/MOSS-Image) 准备上述模型，分别放入 `models/diffusion_models`、`models/text_encoders`、`models/vae`。
4. 在 RunningHub 导入画布文件，确认模型可选、节点齐全，发布后将真实工作流 ID 填入插件 `moss_workflow_id`，填入 `moss_api_key`。
5. 插件热重载后发送 `/画图 moss 1536x1024 雨夜古城`。默认使用 `moss_instance_type=plus`（48G）。

未在 RunningHub 提交真实任务；静态检查和单元测试覆盖拓扑、参数映射和模型 API 路由。

## 插件固定接口

| 节点 | 输入 / 用途 |
| --- | --- |
| 11 | `CLIPTextEncode.text`，正向文本，未连线 |
| 12 | `CLIPTextEncode.text`，负向文本，未连线 |
| 97 / 98 | `INTConstant.value`，宽 / 高 |
| 40 | `EmptyFlux2LatentImage`，宽高接 97 / 98 |
| 100 | `DuckHideNode.password`，与插件 `duck_password` 一致 |
| 86 | `SaveImage`，只保存 100 输出的鸭子图 |

输出链路：`29 SamplerCustomAdvanced → 31 VAEDecode → 100 DuckHideNode → 86 SaveImage`。

附件原有的工作流内提示词扩写链已移除。插件沿用现有的共享提示词增强设置，没有加入 MOSS 专用增强。MOSS 最终模板默认 `{prompt}`，共享画师设置仍然生效。关闭增强后仍按插件现有规则只接受英文，尚不支持保留混合中文文案或 Layout JSON 直投。
