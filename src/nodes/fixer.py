import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from langchain_community.callbacks import get_openai_callback
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate

from src.config.settings import settings
from src.core.llm_factory import LLMFactory
from src.core.models import FixerRecord, LLMConfig, LLMGenRecord

# ── 错误诊断分类规则 ──
# 环境、依赖、网络类问题
_ENV_PATTERNS = [
    r"SSLError", r"SSL:", r"TLS", r"socket\.gaierror", r"DNS",
    r"Name or service not known", r"timed out", r"ConnectionRefused",
    r"COMMAND FAILED", r"ModuleNotFoundError", r"ImportError",
    r"No module named", r"ConnectionError", r"ConnectionResetError",
    r"OSError.*Errno", r"timeout", r"EHOSTUNREACH", r"ENETUNREACH",
]
# 代码问题
_SCRIPT_PATTERNS = [
    r"SyntaxError", r"IndentationError", r"TypeError",
    r"AttributeError", r"ValueError", r"NameError", r"KeyError",
    r"IndexError", r"ZeroDivisionError", r"UnboundLocalError",
]


def _classify_error(error_msg: str) -> tuple[str, str]:
    """根据 error_msg 进行规则化预分类。

    Returns:
        (diagnosis_type, diagnosis_detail)
        diagnosis_type: "env" | "script" | "mixed" | "unknown"
    """
    if not error_msg:
        return "unknown", "empty error message"

    env_hits = [p for p in _ENV_PATTERNS if re.search(p, error_msg, re.IGNORECASE)]
    script_hits = [p for p in _SCRIPT_PATTERNS if re.search(p, error_msg, re.IGNORECASE)]

    if env_hits and script_hits:
        dtype = "mixed"
        detail = f"env=[{', '.join(env_hits)}]; script=[{', '.join(script_hits)}]"
    elif env_hits:
        dtype = "env"
        detail = f"matched: {', '.join(env_hits)}"
    elif script_hits:
        dtype = "script"
        detail = f"matched: {', '.join(script_hits)}"
    else:
        dtype = "unknown"
        detail = "no known pattern matched"

    return dtype, detail


class NodeFixer:
    def __init__(self):
        self.node_name = "Fixer"
        self.logger = logging.getLogger(self.node_name)
        self.logger.info(f"Initializing {self.node_name}...")

        # 1. 初始化 LLM
        self.llm, self.llm_info = LLMFactory.create_llm("fixer_agent")

        # 2. 配置与路径
        self.chain = self._build_chain()

    def _build_chain(self):
        """构建 LangChain 修复链 (代码 B 的核心结构)"""
        # 从 settings 获取 prompt 模板
        try:
            prompt_tpl = settings.PROMPTS["fixer_prompt"]["template"]
        except KeyError:
            raise KeyError(f"{self.node_name} prompt template not found in settings.")
        prompt = PromptTemplate.from_template(prompt_tpl)
        chain = prompt | self.llm | JsonOutputParser()
        return chain

    def execute(self, state: dict) -> FixerRecord:
        """
        融合执行入口
        """
        self.logger.info("Executing Code Fixer...")
        result = FixerRecord(agent_name=self.node_name)
        result.llm_config = LLMConfig(**self.llm_info)
        result.start_time = datetime.now().isoformat()

        # 获取最后一次 runner 执行的错误信息
        runner_records = state.get("runner_records", [])
        # 只取当前凭证范围内的 runner 记录（避免混入上一个凭证的记录）
        offset = state.get("runner_records_offset", 0)
        current_runner_records = runner_records[offset:]
        runner_record = current_runner_records[-1] if current_runner_records else {}
        error_msg = runner_record.get("output", "")

        # 收集当前凭证范围内已执行过的命令
        all_executed_commands = []
        for rec in current_runner_records:
            cmds = rec.get("executed_commands", [])
            all_executed_commands.extend(cmds)

        # --- Step 0: 规则化错误预分类 ---
        diag_type, diag_detail = _classify_error(error_msg)
        result.diagnosis_type = diag_type
        result.diagnosis_detail = diag_detail
        self.logger.info(f"Error diagnosis: type={diag_type}, detail={diag_detail}")

        # --- Step: 尝试 LLM 修复 ---
        self.logger.info("Calling LLM for repair...")
        start_ts = time.monotonic()
        try:
            with get_openai_callback() as cb:
                llm_result = self.chain.invoke(
                    {
                        "code_env": state["code_env_list"][-1],
                        "error_msg": error_msg,
                        "executed_env": {
                            "executed_commands": all_executed_commands,
                        },
                    }
                )
                
                # 校验 LLM 返回格式
                if not isinstance(llm_result, dict):
                    raise ValueError(f"LLM returned non-dict: {type(llm_result)}")
                if "code" not in llm_result:
                    raise ValueError("LLM response missing 'code' field")
                if "commands" not in llm_result:
                    llm_result["commands"] = []  # commands 缺失，默认为空
                if not isinstance(llm_result.get("commands"), list):
                    llm_result["commands"] = []  # commands 类型非 list 则重置为空
                
                # 合并 LLM 返回的 diagnosis （如果有的话）
                llm_diagnosis = llm_result.pop("diagnosis", None)
                if isinstance(llm_diagnosis, dict):
                    llm_dtype = llm_diagnosis.get("type", "")
                    llm_ddetail = llm_diagnosis.get("detail", "")
                    # LLM 诊断可补充/覆盖规则分类
                    if llm_dtype and result.diagnosis_type in ("unknown", None):
                        result.diagnosis_type = llm_dtype
                    if llm_ddetail:
                        result.diagnosis_detail = (result.diagnosis_detail or "") + f" | llm: {llm_ddetail}"

                result.llm_result = llm_result
                result.status = "success"
                result.duration = round(time.monotonic() - start_ts, 4)
                # store LLM usage into the standardized `llm_record` field
                result.llm_record = LLMGenRecord(
                    created_at=datetime.now().isoformat(),
                    model_name=self.llm_info.get("model_name"),
                    duration_time=result.duration,
                    total_tokens=cb.total_tokens,
                    prompt_tokens=cb.prompt_tokens,
                    completion_tokens=cb.completion_tokens,
                )
        except Exception as e:
            self.logger.error(f"LLM fix failed: {e}")
            result.status = "error"
            result.error_msg = f"LLM error: {str(e)}"
            result.llm_result = {}  # 异常时设置空字典

        # finalize timing
        result.end_time = datetime.now().isoformat()
        return result

    def process(self, state: dict) -> dict:
        """Process wrapper to accept pipeline state and return structured result.

        Expected input: state or state['input_data'] containing keys like 'code', 'error_msg', 'env_config'.
        Returns a dict with `fixed_code`, `updated_env_config`, and `fixer_record` (serialized).
        """
        self.logger.info("NodeFixer.process called")

        res_record = self.execute(state)

        # 仅返回“增量”的修复结果，避免与 GraphState 的 operator.add 再次叠加导致重复
        code_env = res_record.llm_result
        delta_envs = []
        if isinstance(code_env, dict) and code_env.get("code"):
            # 强制使用配置文件中的 base_image，而不是 LLM 生成的
            code_env["base_image"] = settings.BASE_IMAGE
            delta_envs = [code_env]

        result_wrap = {
            "retry_count": state.get("retry_count", 0) + 1,
            "code_env_list": delta_envs,  # GraphState 会用 add 合并为 append
            "fixer_records": [res_record.model_dump()],  # 同样走 add 追加
        }
        self.logger.info("NodeFixer.process completed")

        return result_wrap



if __name__ == "__main__":
    # 配置基础日志
    logging.basicConfig(level=logging.INFO)

    code_str = 'import requests print(requests.get("https://www.google.com", timeout=5).status_code)'
    test_status = {
        "code_env_list": [
            {
                "code": 'import requests print(requests.get("https://www.google.com", timeout=5).status_code)',
                "commands": ["pip install --no-cache-dir requests"],
                "base_image": settings.BASE_IMAGE,
            }
        ],
        "final_verification_result": 'File "/tmp/task_5e49938487624618a19df61166303abb.py", line 1\n    import requests print(requests.get("https://www.google.com", timeout=5).status_code)\n                    ^^^^^\nSyntaxError: invalid syntax',
        "runner_outputs": [
            'File "/tmp/task_5e49938487624618a19df61166303abb.py", line 1\n    import requests print(requests.get("https://www.google.com", timeout=5).status_code)\n                    ^^^^^\nSyntaxError: invalid syntax'
        ],
        "runner_records": [
            {
                "agent_name": "Runner",
                "start_time": "2026-02-20T22:45:34.644390",
                "end_time": "2026-02-20T22:45:34.821528",
                "duration": 1.3584,
                "status": "success",
                "error_msg": None,
                "llm_config": None,
                "llm_record": None,
                "script_content": 'import requests print(requests.get("https://www.google.com", timeout=5).status_code)',
                "env_vars": {
                    "http_proxy": "http://host.docker.internal:7894",
                    "https_proxy": "http://host.docker.internal:7894",
                    "ftp_proxy": "http://host.docker.internal:7894",
                    "all_proxy": "socks5h://host.docker.internal:7894",
                    "HTTP_PROXY": "http://host.docker.internal:7894",
                    "HTTPS_PROXY": "http://host.docker.internal:7894",
                    "ALL_PROXY": "socks5h://host.docker.internal:7894",
                    "no_proxy": "localhost,127.0.0.1,host.docker.internal",
                    "NO_PROXY": "localhost,127.0.0.1,host.docker.internal",
                    "PYTHONUNBUFFERED": "1",
                },
                "executed_commands": [
                    {
                        "command": "pip install --no-cache-dir requests",
                        "success": True,
                        "output": "",
                        "error": None,
                        "duration": 1.1805
                    }
                ],
                "code_run_success": False,
                "output": 'File "/tmp/task_15062859a23b4e20b4cc4764896dccf7.py", line 1\n    import requests print(requests.get("https://www.google.com", timeout=5).status_code)\n                    ^^^^^\nSyntaxError: invalid syntax',
                "commands_execution_time": 1.1805,
                "script_execution_time": 0.1766,
            }
        ],
    }

    agent = NodeFixer()

    # 使用 process 封装入口，兼容 pipeline state
    result = agent.process(test_status)

    # 保存结果为 JSON
    save_path = Path(
        settings.BASE_PATH / "agent_output_simple" / f"{Path(__file__).stem}.json"
    )
    save_path.parent.mkdir(exist_ok=True, parents=True)
    save_path.write_text(json.dumps(result, indent=4), encoding="utf-8")
    print(f"Result saved to: {save_path}")
