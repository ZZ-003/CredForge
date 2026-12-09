import operator
from typing import Annotated, Any, TypedDict

from pydantic import BaseModel, Field

# --- 数据模型 ---
class KeyInfo(BaseModel):
    key_type: str = Field(description="密钥类型，如 AWS, MySQL, Redis")
    key_data: dict[str, str] = Field(description="具体的密钥键值对")
    source_file: str = Field(description="来源文件")

class EnvConfig(BaseModel):
    # 每次实例化都会生成一个空列表
    commands: list[str] = Field(default_factory=list, description="环境配置命令列表，如 pip install xxx, apt-get install -y xxx 等")
    base_image: str = Field(default="python:3.10-slim")

# --- 状态定义 ---
class GraphState(TypedDict):
    # 输入相关
    config_flags: dict[str, bool]       # Ablation Switches
    audit_file_path: str                # 输入文件路径 (作为检索起点)
    media_type: str                     # 多模态类型: image, video, audio, pdf, word, ppt, text
    
    # extractor 相关
    key_info_list: list[dict]           # 提取出的所有凭证列表
    key_info: dict                      # 当前正在处理的凭证 (由 credential_dispatcher 设置)
    current_credential_index: int       # 当前凭证在 key_info_list 中的索引
    extractor_record: dict              # 提取节点结果记录 (ExtractorResult dict)
    
    # generator 相关
    recipe_source: str                  # 配方来源: 'memory' or 'llm'
    # LLM usage records: mapping agent name -> LLMGenRecord dict
    generator_record: dict[str, Any]
    
    
    # runner 相关
    runner_records: Annotated[list[dict], operator.add] # 历次执行结果 (ExecResult dict)，在多个节点更新该字段时，拼接信息而不是覆盖
    runner_outputs: Annotated[list[str], operator.add]  # 历次执行输出，在多个节点更新该字段时，拼接信息而不是覆盖
    runner_records_offset: int          # 当前凭证在 runner_records 中的起始偏移量
    
    retry_count: int                    # 当前重试次数
    
    # fixer 相关
    fixer_records: Annotated[list[dict], operator.add] # 修复节点结果记录 (FixerRecord dict)
    fixer_records_offset: int           # 当前凭证在 fixer_records 中的起始偏移量
    
    # code run
    code_env_list: Annotated[list[dict], operator.add]
    code_env_list_offset: int           # 当前凭证在 code_env_list 中的起始偏移量
    
    # learner 相关
    learner_record: dict                    # Learner 节点结果记录
    
    # 多凭证验证结果 (每个凭证处理完后追加一条记录)
    all_verification_results: Annotated[list[dict], operator.add]
    
    # 最终结果
    final_verification_result: str | None  # 最终验证结果