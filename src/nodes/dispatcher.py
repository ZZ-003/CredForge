"""
凭证调度节点：
- CredentialDispatcher: 从 key_info_list 中取出下一个凭证，设置为当前处理目标
- CredentialDone: 记录当前凭证的验证结果，推进索引到下一个凭证
"""
import logging
from datetime import datetime

from src.graph.state import GraphState


class CredentialDispatcher:
    """从 key_info_list 中按索引取出当前待处理的凭证，重置验证相关状态"""

    def __init__(self):
        self.node_name = "CredentialDispatcher"
        self.logger = logging.getLogger(self.node_name)

    def process(self, state: GraphState) -> dict:
        index = state.get("current_credential_index", 0)
        key_info_list = state.get("key_info_list", [])

        if index >= len(key_info_list):
            self.logger.warning(f"Credential index {index} out of range (total {len(key_info_list)})")
            return {"key_info": {}, "final_verification_result": "[NO MORE CREDENTIALS]"}

        current_key = key_info_list[index]
        key_type = current_key.get("key_type", "Unknown")

        self.logger.info(
            "Processing credential [%d/%d]: %s", index + 1, len(key_info_list), key_type
        )

        return {
            "key_info": current_key,
            "retry_count": 0,
            "runner_records_offset": len(state.get("runner_records", [])), # 本凭证第一次执行在全局列表中的起始下标
            "fixer_records_offset": len(state.get("fixer_records", [])), # 本凭证第一次修复的起始下标
            "code_env_list_offset": len(state.get("code_env_list", [])), # 本凭证第一个代码版本的起始下标
            "final_verification_result": None,
        }


class CredentialDone:
    """记录当前凭证的验证结果，推进索引"""

    def __init__(self):
        self.node_name = "CredentialDone"
        self.logger = logging.getLogger(self.node_name)

    def process(self, state: GraphState) -> dict:
        index = state.get("current_credential_index", 0)
        key_info_list = state.get("key_info_list", [])
        key_info = state.get("key_info", {})
        verification_result = state.get("final_verification_result") or "[NO RESULT]"
        key_type = key_info.get("key_type", "Unknown")

        self.logger.info(
            f"Credential [{index + 1}/{len(key_info_list)}] ({key_type}) done: {verification_result}"
        )

        # 获取偏移量，切出当前凭证对应的记录切片
        runner_offset = state.get("runner_records_offset", 0)
        fixer_offset = state.get("fixer_records_offset", 0)
        code_env_offset = state.get("code_env_list_offset", 0)

        cred_runner_records = state.get("runner_records", [])[runner_offset:]
        cred_runner_outputs = state.get("runner_outputs", [])[runner_offset:]
        cred_fixer_records = state.get("fixer_records", [])[fixer_offset:]
        cred_code_env_list = state.get("code_env_list", [])[code_env_offset:]

        # 构造当前凭证的完整验证结果记录（含详细过程数据）
        credential_result = {
            "credential_index": index,
            "key_info": key_info,
            "verification_result": verification_result,
            "timestamp": datetime.now().isoformat(),
            # 每个凭证的详细过程数据
            "generator_record": state.get("generator_record", {}),
            "recipe_source": state.get("recipe_source", ""),
            "retry_count": state.get("retry_count", 0),
            "code_env_list": cred_code_env_list,
            "runner_outputs": cred_runner_outputs,
            "runner_records": cred_runner_records,
            "fixer_records": cred_fixer_records,
            "learner_record": state.get("learner_record") or {},
        }

        # 构造多凭证汇总的 final_verification_result
        # 收集历史结果 + 当前结果
        all_prev = state.get("all_verification_results", [])
        all_results = list(all_prev) + [credential_result]

        summary_parts = []
        for r in all_results:
            kt = r.get("key_info", {}).get("key_type", "Unknown")
            vr = r.get("verification_result", "N/A")
            summary_parts.append(f"[{kt}]: {vr}")
        final_summary = " | ".join(summary_parts)

        next_index = index + 1

        return {
            "current_credential_index": next_index,
            "all_verification_results": [credential_result],  # operator.add 会追加
            "final_verification_result": final_summary,
        }
