# Vision Core

[简体中文](README.md)

Vision Core is a built-in Modot task core preset. It uses a separate model to help select views, interpret images, and check easily confused characters.

## Measured results

On the original Terminal-Bench 2.1 `gcode-to-text` task, **the official DeepSeek Flash single-model runs scored 0/5. After adding a vision model, three diagnostic deliveries passed the official checks.** In the two-model workflow, DeepSeek rendered the original toolpath again. GLM-5.3-Flash transcribed the new projection precisely, and the submitted file passed **2/2 checks (reward 1)**. In the other two runs, the parent core called GLM directly to read the image. Both also passed the file-existence and exact-content checks.

The Vision Core preset lets the parent delegate the whole visual task. In a separate image acceptance test, GLM ran as Vision Core and checked two views. DeepSeek retrieved the structured result and produced a delivery file that matched character for character. [Official task runs and Vision Core acceptance](../../docs/benchmarks/modot-engineering-scorecard.md#视觉核心的实测收益)

## Enable and use Vision Core

1. In **Settings → Models**, connect a provider and model that support images and tool calls. You can also use a custom compatible endpoint.
2. Under **Task core presets → Vision core model**, select that connection. Vision Core requires a different model from the parent core. A second model from the same provider is fine.
3. Enable **Vision Core**. The preset becomes available for delegation on the next run.

When it receives a delegation, Vision Core selects up to three views from authorized project materials, including a complete projection and any necessary details. The host deduplicates images by digest, sends a batch request to the configured vision model, and saves the candidate text, uncertain characters, and supporting images as soon as they arrive. The model request and any reconnections share a 90-second deadline for each transcription batch. If the result is uncertain or the first attempt fails, Vision Core can choose different views and run one more batch. The parent core can read the candidate delivery first. Writing to the project still depends on the current permissions and revision. Vision batches use the existing model budget and authorization checks.

The parent core can also render and read images in its own L0 conversation. When a Vision Core model is configured, the parent can call it directly for precise transcription of a single image. Enabling the preset also lets the parent delegate the entire workflow, including image selection, verification, and organizing the evidence.

[Input and output example](example.json) · [Preset manifest](../../loop/plugin_catalog/vision/plugin.json) · [Worker plugin contract](../../docs/worker-plugin-contract.en.md)
