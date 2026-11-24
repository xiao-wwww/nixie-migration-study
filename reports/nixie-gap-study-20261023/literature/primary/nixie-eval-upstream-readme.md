# Evaluation For Nixie

Check our main repository [Nixie](https://github.com/XOR-op/nixie) if you want to use in your own environment.

Prerequisites:
- [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

After installing uv, run the following command to evaluate this repository:

```bash
uv sync
```

We recommend to use commit [b7466db](https://github.com/XOR-op/nixie/commit/b7466db682cecc0b8a566e814701191d466a0a93) for running all the evaluations, in which we use `nihilphase` as our internal codename.

## Baseline & Workload Installation

### Baselines
- Naive UVM:
    run `make all` in `executable` folder
- nvshare:
    [nvshare](https://github.com/grgalex/nvshare) commit 1a8f211 with patch in `patch/nvshare.patch` for CUDA graph fix
- TGS:
    [TGS](https://github.com/pkusys/TGS) commit e1c6a31 with patch in `patch/tgs.patch` for CUDA graph fix

### Workloads
- [llama.cpp](https://github.com/ggml-org/llama.cpp): version b7027
- [SGLang](https://github.com/sgl-project/sglang): version 0.5.4.post1
- [ComfyUI](https://github.com/comfy-org/ComfyUI): git commit eaf68c9
- [Ollama](https://github.com/ollama/ollama): version 0.12.11

### Model Preparation
- llama.cpp and SGLang will download models automatically during the first run.
- For Ollama, we need to manually convert them from llama.cpp GGUF checkpoints. Refer to `ollama_modelfiles` folder for example `modelfile`s.
- For ComfyUI, follow the instructions of ComfyUI to prepare the models in ComfyUI's respective folders:
    - [Qwen-Image](https://huggingface.co/Comfy-Org/qwen_image) with [LightX2V](https://huggingface.co/lightx2v/Qwen-Image-Lightning):
        - qwen_image_fp8_e4m3fn_scaled.safetensors
        - qwen_2.5_vl_7b_fp8_scaled.safetensors
        - qwen_image_vae.safetensors
        - Qwen-Image-Lightning-4steps-V2.0.safetensors
    - [Z-Image](https://huggingface.co/Comfy-Org/z_image_turbo):
        - z_image_turbo_bf16.safetensors
        - ae.safetensors
        - qwen_3_4b.safetensors

### Configuration
The configuration file is in `config/service_config.toml`. You need to modify it to change the base paths, e.g. `daemon_path` and `shared_lib_path`.

## Run Evaluation
Start command server 
```bash
uv run command_server.py (-c <path_to_config_file>) (-p <port>)
```

The exact commands are in `config/service_config.toml`.

Then run evaluation
```bash
uv run run.py (--builtin <builtin_module_name> | --name <app_name>) (--port <port>)
```

### Individual Evaluations

- Context Switch: 
    ```bash
    uv run run.py -b rotate-builtin
    ```
- Oversubscription Trend:
    ```bash
    uv run run.py -b trend-analysis
    ```
- Space Curve: 
    ```bash
    uv run run.py -b space:gemma3
    uv run run.py -b space:qwen3
    ```
- Case Study:
    ```bash
    uv run run.py -b comfyui-all:qwen-image
    uv run run.py -b comfyui-all:z-image
    uv run run.py -b coding-all:all
    uv run run.py -b mix-kvcomm-all
    uv run run.py -b batching-all
    ```
- Overhead:
    ```bash
    uv run run.py -b malloc_bench
    uv run run.py -b resnet_bench
    ```

Output data will be stored in `data/` folder by default.

## Generate Figures
Images will be stored in `output/` folder by default.

Generate all figures with one command:

```bash
uv run generate_all_figures.py
```

<details>
<summary>Figure Breakdown</summary>

- `figure/rotate_llm.py`: `output/microbenchmark/rotate_ttft.png` (Fig 6), `output/microbenchmark/throughput_comparison.png` (Fig 7)
- `figure/trend_analysis.py`: `output/microbenchmark/trend_analysis.png` (Fig 8)
- `figure/space_analysis.py`: `output/microbenchmark/space_analysis_llama.cpp-gemma3.png` and `output/microbenchmark/space_analysis_llama.cpp-qwen3.png` (Fig 9)
- `figure/overhead_malloc_bench.py`: `output/overhead/malloc.png` (Fig 10)
- `figure/overhead_resnet_bench.py`: `output/overhead/resnet.png` (Fig 10)
- `figure/case_study_comfyui.py`: `output/case_study/case_study_comfyui_all.png` (Fig 11)
- `figure/case_study_mix_kvcomm.py`: `output/case_study/case_study_mix_kvcomm.png` (Fig 12)
- `figure/case_study_coding.py`: `output/case_study/coding.png` (Fig 13)
- `figure/case_study_batching.py`: `output/case_study/case_study_batching.png` (Fig 14)

</details>
