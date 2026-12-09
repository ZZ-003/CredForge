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
from src.core.models import ExtractorRecord, LLMGenRecord
from src.graph.state import GraphState
from src.tools import MediaProcessor, get_file_type

MAX_FILE_SIZE = 50000


class NodeExtractor:
    def __init__(self):
        self.node_name = "Extractor"
        self.logger = logging.getLogger(self.node_name) # logger 在 src/config/init_logger.py 中配置，不要随意修改 @uuy
        self.prompt_map = settings.PROMPTS
        self.llm, self.llm_info = LLMFactory.create_llm("extractor_agent") # 最后读取到 config\config.toml 中 line2~9 的信息
        self.media_processor = MediaProcessor()

    @staticmethod
    def _is_duplicate(a: dict, b: dict) -> bool:
        """判断两个凭证对象是否为同一凭证的不同解析形式。"""
        if a.get("key_type") != b.get("key_type"):
            return False

        a_data = a.get("key_data", {})
        b_data = b.get("key_data", {})
        if not a_data or not b_data:
            return False

        # 策略 1: 同 key_type 且 host+port 完全一致 → 视为同一服务实例
        if "host" in a_data and "host" in b_data:
            if a_data["host"] == b_data["host"]:
                a_port = a_data.get("port", "")
                b_port = b_data.get("port", "")
                if a_port == b_port:
                    return True

        # 策略 2: 值重叠度 ≥ 70% → 视为同一凭证的不同解析
        # 忽略长度 ≤ 1 的值（如 "0"），避免短通用值干扰
        a_vals = {str(v).strip().lower() for v in a_data.values() if len(str(v).strip()) > 1}
        b_vals = {str(v).strip().lower() for v in b_data.values() if len(str(v).strip()) > 1}
        if a_vals and b_vals:
            intersection = a_vals & b_vals  # 取两个集合的交集
            smaller = min(len(a_vals), len(b_vals))
            if smaller > 0 and len(intersection) / smaller >= 0.7:
                return True

        # 策略 3: URL ↔ 拆分字段互验
        # 若一方有 url/endpoint 包含 ://，另一方有多个拆分字段，
        # 且拆分字段的非 URL 值全部是该 URL 的子串 → 视为同一凭证
        for src, dst in [(a_data, b_data), (b_data, a_data)]:
            url_val = src.get("url") or src.get("endpoint") or ""
            if "://" in url_val and len(dst) > 1:
                dst_core = [
                    str(v).strip() for v in dst.values()
                    if len(str(v).strip()) > 1 and "://" not in str(v)
                ]
                if dst_core and all(v in url_val for v in dst_core):
                    return True

        return False

    @staticmethod
    def _normalize_pem_values(credentials: list[dict]) -> list[dict]:
        """确保 PEM 格式的凭证值以换行符结尾，避免 ssh-keygen/OpenSSL 解析失败。"""
        for cred in credentials:
            key_data = cred.get("key_data")
            if not isinstance(key_data, dict):
                continue
            for field, value in key_data.items():
                if isinstance(value, str) and "-----BEGIN " in value and "-----END " in value:
                    if not value.endswith("\n"):
                        key_data[field] = value + "\n"
        return credentials

    @staticmethod
    def _deduplicate_credentials(credentials: list[dict]) -> list[dict]:
        """对提取结果去重，保留字段最完整的版本。"""
        if len(credentials) <= 1:
            return credentials

        result: list[dict] = []
        for cred in credentials:
            merged = False
            for i, existing in enumerate(result):
                if NodeExtractor._is_duplicate(existing, cred):
                    # 保留 key_data 字段数更多的那个
                    if len(cred.get("key_data", {})) > len(existing.get("key_data", {})):
                        result[i] = cred
                    merged = True
                    break
            if not merged:
                result.append(cred)
        return result

    def _retrieve_content(self, audit_file_path: str) -> str:
        """
        读取待审计文件内容（支持多模态：文本、图片、音视频）
        """
        if not audit_file_path:
            return ""
            
        path = Path(audit_file_path)
        if not path.exists() or not path.is_file():
            return ""
            
        try:
            root_logger = logging.getLogger()
            original_root_level = root_logger.level
            original_disable_level = logging.root.manager.disable
            original_handlers = list(root_logger.handlers)

            # 使用 MediaProcessor 自动识别并处理文件内容（包含文本直接读取）
            content = self.media_processor.process(str(path))

            # Some media backends (e.g., OCR toolchains) may mutate global logging
            # state and suppress subsequent workflow INFO logs. Restore root logger.
            try:
                if logging.root.manager.disable != logging.NOTSET:
                    logging.disable(logging.NOTSET)

                if root_logger.level > logging.INFO:
                    root_logger.setLevel(logging.INFO)

                if not root_logger.handlers and original_handlers:
                    for handler in original_handlers:
                        root_logger.addHandler(handler)
            except Exception:
                # never block extraction result because of logging restoration
                pass

            if not content:
                self.logger.warning(f"No content extracted from {path.name}")
                return ""
            
            # 记录文件信息
            self.logger.info(f"Extractor context: Processed {path.name} via MediaProcessor")
            return f"\n[Source: {path.name}]\n{str(content)[:MAX_FILE_SIZE]}\n"
        except Exception as e:
            self.logger.error(f"Failed to process file {audit_file_path}: {e}")
            return ""
    
    def process(self, state: GraphState) -> dict:
        self.logger.info("Start analyzing context...")
        # timing
        start_ts = time.monotonic()
        start_time = datetime.now().isoformat()

        # --- Ablation Check ---
        # TODO 这里还需要设置消融上下文吗?
        self.logger.info("Parsing with audit files")
        audit_content = self._retrieve_content(state["audit_file_path"])

        # 2. 准备 Prompt, 没有prompt直接报错退出
        prompt_str = self.prompt_map["extractor_prompt"]["template"]
        if not prompt_str:
            raise ValueError(f"Prompt of {self.node_name} not found in prompt map.")

        # 预初始化 token 统计变量，避免异常时未定义
        total_tokens = prompt_tokens = completion_tokens = 0
        llm_duration = 0.0

        try:
            # 通过上下文管理器把 cb 注册到当前上下文中， with 块内所有 LLM 调用都会携带这个回调。
            with get_openai_callback() as cb:
                # 3. LLM 提取
                prompt_input = {"audit_content": audit_content}
                
                # Use PromptTemplate to ensure correct escaping
                prompt_tmpl = ChatPromptTemplate.from_template(prompt_str)
                chain = prompt_tmpl | self.llm | JsonOutputParser()

                llm_start = time.monotonic()
                key_info = chain.invoke(prompt_input)
                llm_duration = round(time.monotonic() - llm_start, 4)
                
                total_tokens = cb.total_tokens
                prompt_tokens = cb.prompt_tokens
                completion_tokens = cb.completion_tokens

            # 标准化为列表格式
            if isinstance(key_info, dict):
                # 单个凭证 dict，包装为列表（兼容旧版LLM输出）
                if key_info.get("key_type") in [None, "None", "Unknown"]:
                    key_info_list = []
                else:
                    key_info_list = [key_info]
            elif isinstance(key_info, list):
                # 过滤掉无效条目
                key_info_list = [
                    item for item in key_info
                    if isinstance(item, dict) and item.get("key_type") not in [None, "None", "Unknown"]
                ]
            else:
                key_info_list = []

            if not key_info_list:
                self.logger.error(f"Extractor failed to extract valid information from content. Raw output: {key_info}")
            else:
                self.logger.info(f"success, Found {len(key_info_list)} credential(s): {key_info_list}")
            
            status = "success"
        except TimeoutError as e:
            self.logger.error(f"Timeout during LLM invocation: {e}")
            key_info_list = []
            status = "failed"
        except Exception as e:
            self.logger.error(f"{str(e)}")
            key_info_list = []
            status = "failed"

        extractor_record = ExtractorRecord(
            agent_name=self.node_name,
            start_time=start_time,
            status=status,
            llm_config = self.llm_info,
            audit_content=audit_content,
            key_info=key_info_list,
        )

        try:
            extractor_record.llm_record = LLMGenRecord(
                model_name=self.llm_info.get("model_name"),
                duration_time=llm_duration,
                total_tokens=total_tokens,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        except Exception:
            self.logger.error("Failed to create LLMGenRecord")

        # finish timing
        end_time = datetime.now().isoformat()
        duration = round(time.monotonic() - start_ts, 4)
        extractor_record.end_time = end_time
        extractor_record.duration = duration

        # Handle both single dict and list of dicts from LLM
        key_info_final = extractor_record.key_info
        if not isinstance(key_info_final, list):
            key_info_final = [key_info_final] if key_info_final else []
        
        # 过滤无效条目
        key_info_final = [
            item for item in key_info_final
            if isinstance(item, dict) and item.get("key_type") not in [None, "None", "Unknown"]
        ]

        # PEM 格式凭证值规范化（LLM 可能丢失尾部换行）
        key_info_final = self._normalize_pem_values(key_info_final)

        # 去重：合并同一凭证的不同解析形式，保留字段最完整的版本
        before_dedup = len(key_info_final)
        key_info_final = self._deduplicate_credentials(key_info_final)
        if before_dedup > len(key_info_final):
            self.logger.info(
                f"Deduplicated credentials: {before_dedup} -> {len(key_info_final)}"
            )
        
        self.logger.info(f"Extracted {len(key_info_final)} credential(s) from {state['audit_file_path']}")
        
        result_wrap = {
            "key_info_list": key_info_final,
            "key_info": {},
            "current_credential_index": 0,
            "extractor_record": extractor_record.model_dump(), # 把 Pydantic 对象转成普通 dict
            "media_type": get_file_type(state["audit_file_path"]),
            "final_verification_result": "[NO KEY INFO FOUND]" if not key_info_final else None,
        }

        return result_wrap


if __name__ == "__main__":
    # 简单测试
    extractor = NodeExtractor()
    test_state = {
        # "audit_file_path": "tmp/main.py",
        # "audit_file_path": "tmp/audio_001.mp3",
        # "audit_file_path": "tmp/chat_1.mp4",
        "audit_file_path": "tmp/chat_01.png",
    }
    result = extractor.process(test_state)

    save_path = Path(settings.BASE_PATH / "agent_output_simple" / f"{Path(__file__).stem}.json")
    save_path.parent.mkdir(exist_ok=True, parents=True)
    # result may be a Pydantic model
    save_path.write_text(json.dumps(result, indent=4), encoding="utf-8")

    print(f"Result saved to {save_path}")