from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class LLMConfig(BaseModel):
    #v alidate_assignment=True：赋值时会重新校验类型是否能对上
    model_config = ConfigDict(validate_assignment=True)
    model_name: str = Field("Not records", description="使用的语言模型名称")
    temperature: float | None = None  # 温度参数
    max_tokens: int | None = None  # 最大生成长度
    top_p: float | None = None  # 采样参数


class LLMGenRecord(BaseModel):
    model_config = ConfigDict(validate_assignment=True)
    # 1. 生成模型
    # default_factory= 是“函数”，每次实例化时调用一次。一般的 default= 是“值”，类定义时求值一次；
    created_at: str = Field(
        default_factory=lambda: datetime.now().isoformat(),
        description="生成时间",
    )
    # 使用的模型名称
    model_name: str | None = None
    # 5. 模型消耗时间
    duration_time: float = Field(default=0.0, description="耗时(秒)")
    # 6. Token 消耗量 (直接放在主类中)
    total_tokens: int = Field(default=0, description="总 Token 消耗")
    # 可选：如果需要记录明细，可以设为默认 0，不需要时就不传
    prompt_tokens: int = Field(default=0, description="提示词 Token")
    completion_tokens: int = Field(default=0, description="输出 Token")


class AgentResult(BaseModel):
    """通用 Agent 结果基类"""
    # 允许接收未在类里声明的额外字段，并保留它们。
    model_config = ConfigDict(extra="allow")

    agent_name: str
    start_time: str = Field(default_factory=lambda: datetime.now().isoformat())
    end_time: str = ""
    duration: float = 0.0
    status: str | None = "failed"
    error_msg: Optional[str] = None
    llm_config: LLMConfig | None = None
    llm_record: Optional[LLMGenRecord] = None


class ExtractorRecord(AgentResult):
    audit_content: str | None = None
    key_info: dict | list | None = None


class GeneratorResult(AgentResult):
    code_env: dict | None = None
    recipe_source: str = "llm"  # llm vs memory


class LearnerRecord(AgentResult):
    """Learner 节点的记录模型，保存学习到的配方信息及存储结果"""

    model_config = ConfigDict(validate_assignment=True)

    key_type: str | None = None
    key_keys: list[str] = Field(default_factory=list)
    code_template: str | None = None
    original_code: str | None = None
    template_variables: list[str] = Field(default_factory=list, description="模板包含的变量")
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    commands: list[str] = Field(default_factory=list, description="环境配置命令列表")

    # memory persistence info
    memory_saved: bool = False
    memory_path: str | None = None
    memory_error: str | None = None


class CommandResult(BaseModel):
    """单条命令的执行结果"""
    model_config = ConfigDict(validate_assignment=True)

    command: str = Field(description="执行的命令")
    success: bool = Field(default=False, description="命令是否执行成功")
    output: str = Field(default="", description="命令输出")
    error: str | None = Field(default=None, description="错误信息")
    duration: float = Field(default=0.0, description="命令执行耗时(秒)")


class RunnerRecord(AgentResult):
    # Runner 的执行记录，复用 AgentResult 的通用字段
    model_config = ConfigDict(validate_assignment=True)

    script_content: str
    env_vars: dict[str, str] | None = None  # 环境变量
    container_id: str | None = None  # Docker 容器 ID
    executed_commands: list[dict] = Field(default_factory=list, description="已执行的命令及其结果")  # CommandResult 列表
    code_run_success: bool  # 是否执行成成功，跟验证结果无关

    output: str | None = None
    # Timing breakdowns
    commands_execution_time: float = Field(default=0.0, description="命令执行总耗时(秒)")
    script_execution_time: float = Field(default=0.0, description="脚本执行耗时(秒)")


class FixerRecord(AgentResult):
    # store LLM config used during fixing
    # additional fixer fields (previously in AgentFixCodeResult)
    llm_result: dict | None = None
    diagnosis_type: str | None = None      # "env" | "script" | "mixed"
    diagnosis_detail: str | None = None    # 具体诊断描述
