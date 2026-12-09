import json
import logging
import time
from datetime import datetime
from pathlib import Path

from langchain_community.callbacks import get_openai_callback
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate

from src.config.settings import settings
from src.core.llm_factory import LLMFactory
from src.core.models import GeneratorResult, LLMGenRecord
from src.graph.state import EnvConfig, GraphState
from src.memory.recipe_store import RecipeStore


class NodeGenerator:
    def __init__(self):
        self.node_name = "Generator"
        self.logger = logging.getLogger(
            self.node_name
        )  # logger 在 src/config/init_logger.py 中配置，不要随意修改 @uuy
        self.prompt_map = settings.PROMPTS
        self.llm, self.llm_info = LLMFactory.create_llm("generator_agent")
        # 本地记忆库（成功配方）
        self.memory = RecipeStore(settings.MEMORY_PATH)
        # self.pkg_mapping_path = settings.PKG_MAPPING_PATH

    def process(self, state: GraphState) -> dict:
        self.logger.info("Starting code generation process.")
        start_ts = time.monotonic()
        start_time = datetime.now().isoformat()
        key_info = state.get("key_info", {})
        key_type = key_info.get("key_type", "Unknown")
        key_data = key_info.get("key_data", {})
        if not isinstance(key_data, dict):
            key_data = {}
        key_keys = list(key_data.keys())

        self.logger.info(f"Generating code for {key_type}")

        flags = state.get("config_flags", {})
        enable_memory = flags.get("enable_memory", True)

        # 1. 记忆检索
        memory_result = None
        if enable_memory:
            memory_result = self.memory.search(key_type, key_keys)
        else:
            self.logger.info("[Ablation] Memory Recall DISABLED")

        gen_code = ""
        commands = []
        recipe_source = "llm"

        if memory_result:
            self.logger.info(f"[memory_hit] Using recipe for {key_type}")
            recipe_source = "memory"
            template = memory_result.get("code_template", "")

            # 恢复模板中的占位符为具体值
            try:
                gen_code = template
                for k, v in key_data.items():
                    placeholder = f"{{{{key_data['{k}']}}}}" # f-string 里`{{` 表示一个字面量`{`，最后得到"{{key_data['host']}}"
                    str_v = str(v)
                    # 值中含特殊字符时，需转义为 Python 字符串字面量形式
                    escaped_v = (
                        str_v
                        .replace("\\", "\\\\")
                        .replace("\n", "\\n")
                        .replace("\r", "\\r")
                        .replace("\t", "\\t")
                        .replace('"', '\\"')
                    )
                    # 优先尝试转义版本（占位符处于字符串字面量中），再尝试原始值
                    if placeholder in gen_code:
                        gen_code = gen_code.replace(placeholder, escaped_v)
                commands = memory_result.get("commands", [])

                # 校验：如果仍有未替换的占位符，说明模板与当前 key_data 不匹配
                import re
                remaining = re.findall(r"\{\{key_data\['.+?'\]\}\}", gen_code)
                if remaining:
                    self.logger.warning(
                        f"[memory_restore_fail] Unreplaced placeholders: {remaining}. "
                        f"Falling back to LLM generation."
                    )
                    gen_code = ""
                    recipe_source = "llm"
            except Exception as e:
                self.logger.info(f"[template_error] {str(e)}")
                gen_code = ""

        # 2. 零样本生成
        # 预初始化 token 统计变量，避免异常或 memory hit 时未定义
        total_tokens = prompt_tokens = completion_tokens = 0
        llm_duration = 0.0

        if not gen_code:
            self.logger.info("Zero-shot generating...")

            try:
                prompt_str = self.prompt_map["generator_prompt"]["template"]
            except KeyError:
                raise ValueError(f"Prompt of {self.node_name} not found in prompt map.")

            prompt_tmpl = ChatPromptTemplate.from_template(prompt_str)
            chain = prompt_tmpl | self.llm | JsonOutputParser()

            try:
                with get_openai_callback() as cb:
                    llm_start = time.monotonic()
                    result = chain.invoke({"key_info": json.dumps(key_info)})
                    llm_duration = round(time.monotonic() - llm_start, 4)
                    total_tokens = cb.total_tokens # 发送给模型的提示词用量
                    prompt_tokens = cb.prompt_tokens # 模型生成回答的用量
                    completion_tokens = cb.completion_tokens # 总用量 ，通常等于 prompt_tokens + completion_tokens

                gen_code = result.get("code", "")
                commands = result.get("commands", [])
            except Exception as e:
                self.logger.info(f"llm_error {str(e)}")
                return {"gen_code": "", "status": "error"}

        # Clean markdown code blocks
        gen_code = gen_code.replace("```python", "").replace("```", "")

        env_config = EnvConfig(
            commands=commands,
            base_image=settings.BASE_IMAGE,
        )

        gen_res = GeneratorResult(
            agent_name=self.node_name,
            status="success",
            start_time=start_time,
            code_env={"code": gen_code, **env_config.model_dump()},
            recipe_source=recipe_source,
        )

        try:
            gen_res.llm_record = LLMGenRecord(
                model_name=self.llm_info.get("model_name"),
                duration_time=llm_duration if recipe_source == "llm" else 0.0,
                total_tokens=total_tokens,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        except Exception:
            self.logger.error("Failed to create LLMGenRecord")

        # finish timing
        end_time = datetime.now().isoformat()
        gen_res.end_time = end_time
        gen_res.duration = round(time.monotonic() - start_ts, 4)
        code_env_list = {
            "code": gen_code,
            **env_config.model_dump(),
        }

        result_warp = {
            "recipe_source": gen_res.recipe_source,
            # "gen_code": gen_res.gen_code,
            "code_env_list": [code_env_list],
            # "env_config": gen_res.env_config,
            "generator_record": gen_res.model_dump(),
        }
        return result_warp


if __name__ == "__main__":
    gen = NodeGenerator()
    test_state = {
        "key_info": {
            "key_type": "Postgres",
            "key_data": {
                "username": "testuser",
                "password": "TestPass123!",
                "host": "219.223.206.186",
                "port": "5433",
            },
        },
    }

    result = gen.process(test_state)

    save_path = Path(
        settings.BASE_PATH / "agent_output_simple" / f"{Path(__file__).stem}.json"
    )
    save_path.parent.mkdir(exist_ok=True, parents=True)
    save_path.write_text(json.dumps(result, indent=4), encoding="utf-8")

    print(f"Result save to {save_path}")
