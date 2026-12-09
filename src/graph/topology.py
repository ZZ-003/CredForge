import logging
import threading

from langgraph.graph import END, StateGraph

from src.config.settings import settings
from src.graph.state import GraphState
from src.nodes.dispatcher import CredentialDispatcher, CredentialDone
from src.nodes.extractor import NodeExtractor
from src.nodes.fixer import NodeFixer
from src.nodes.generator import NodeGenerator
from src.nodes.learner import NodeLearner
from src.nodes.runner import NodeRunner

# 保证图结构文件在多线程环境下只写入一次
_graph_exported = False
_graph_export_lock = threading.Lock()


def create_workflow():
    logger = logging.getLogger("Workflow") 
    # 1. 实例化节点
    extractor = NodeExtractor()
    credential_dispatcher = CredentialDispatcher()
    generator = NodeGenerator()
    runner = NodeRunner()
    fixer = NodeFixer()
    credential_done = CredentialDone()
    # 使用封装好的 NodeLearner，传入 generator 的 memory 引用，使得学习阶段写入的记忆和生成阶段读取的记忆是同一个对象
    learner = NodeLearner(memory_manager=generator.memory)

    # 2. 构建图
    workflow = StateGraph(GraphState)
    
    workflow.add_node("extractor", extractor.process)
    workflow.add_node("credential_dispatcher", credential_dispatcher.process)
    workflow.add_node("generator", generator.process)
    workflow.add_node("runner", runner.process)
    workflow.add_node("fixer", fixer.process)
    workflow.add_node("learner", learner.process)
    workflow.add_node("credential_done", credential_done.process)

    # 3. 连线与路由逻辑
    workflow.set_entry_point("extractor")
    
    # --- 路由 1: Extractor 决策 ---
    def check_extractor(state: GraphState):
        """检查是否提取到凭证，有则进入凭证调度"""
        key_info_list = state.get("key_info_list", [])
        
        if not key_info_list or len(key_info_list) == 0:
            logger.info("No credentials extracted. Ending workflow.")
            return "end"
        
        logger.info("Extracted %d credential(s), dispatching", len(key_info_list))
        return "continue"

    workflow.add_conditional_edges(
        "extractor",
        check_extractor,
        {
            "continue": "credential_dispatcher",
            "end": END
        }
    )
    
    # --- 路由 2: credential_dispatcher -> generator ---
    workflow.add_edge("credential_dispatcher", "generator")
    
    # --- 路由 3: Generator 之后固定进入 runner ---
    workflow.add_edge("generator", "runner")
    
    # 消融专用 logger，与各节点 logger 名称对齐
    _learner_logger = logging.getLogger("Learner")
    _fixer_logger = logging.getLogger("Fixer")

    # --- 路由 4: runner 决策 (Self-Correction 核心) ---
    def check_runner(state: GraphState):
        flags = state.get("config_flags", {})
        enable_diagnosis = flags.get("enable_diagnosis", True)
        enable_memory = flags.get("enable_memory", True)

        # 获取最后一次执行结果
        runner_records = state.get("runner_records", []) or []
        if not runner_records:
            return "credential_done"

        last_runner_record = runner_records[-1]
        
        # 情况 A: 执行成功 -> 根据 enable_memory 决定是否进入学习阶段
        if last_runner_record["code_run_success"]:
            if enable_memory:
                logger.info("Execution verified successfully. Proceeding to Learner.")
                return "learner"
            else:
                _learner_logger.info("[Ablation] Learner DISABLED (enable_memory=False)")
                return "credential_done"
        
        # 情况 B: 达到重试上限 -> 记录失败结果并进入下一个凭证
        if state.get("retry_count", 0) >= settings.MAX_FIX_RETRIES:
            logger.info("Max retries (%d) reached. Moving to next credential.", settings.MAX_FIX_RETRIES)
            return "credential_done"

        # 情况 C: 执行失败 -> 根据 enable_diagnosis 决定是否进入 Fixer
        if enable_diagnosis:
            return "fixer"
        else:
            _fixer_logger.info("[Ablation] Fixer DISABLED (enable_diagnosis=False)")
            return "credential_done"

    workflow.add_conditional_edges(
        "runner",
        check_runner,
        {
            "learner": "learner",
            "fixer": "fixer",
            "credential_done": "credential_done",
        }
    )
    
    # --- 路由 5: 修复循环 ---
    workflow.add_edge("fixer", "runner") 
    
    # --- 路由 6: Learner -> credential_done ---
    workflow.add_edge("learner", "credential_done")
    
    # --- 路由 7: credential_done 决策: 是否还有更多凭证 ---
    def check_all_credentials_done(state: GraphState):
        """检查是否所有凭证都已处理完毕"""
        index = state.get("current_credential_index", 0)
        key_info_list = state.get("key_info_list", [])
        
        if index < len(key_info_list):
            logger.info("Moving to credential [%d/%d]", index + 1, len(key_info_list))
            return "next"
        
        logger.info("All %d credential(s) processed, ending workflow", len(key_info_list))
        return "end"

    workflow.add_conditional_edges(
        "credential_done",
        check_all_credentials_done,
        {
            "next": "credential_dispatcher",
            "end": END,
        }
    )
    
    app = workflow.compile()
    
    # 图结构文件导出：多线程安全，只写入一次
    # global _graph_exported
    # if not _graph_exported:
    #     with _graph_export_lock:
    #         if not _graph_exported:
    #             try:
    #                 graph_png_path = os.path.join(settings.BASE_PATH, "graph_structure.png")
    #                 graph_md_path = os.path.join(settings.BASE_PATH, "graph_structure.md")
                    
    #                 graph_png = app.get_graph().draw_mermaid_png()
    #                 with open(graph_png_path, "wb") as f:
    #                     f.write(graph_png)
    #                 logger.info("The workflow structure diagram has been saved to: %s", graph_png_path)
                    
    #                 mermaid_code = app.get_graph().draw_mermaid()
    #                 with open(graph_md_path, "w", encoding="utf-8") as f:
    #                     f.write(mermaid_code)
    #                 logger.info("The workflow structure diagram has been saved to: %s", graph_md_path)
    #             except Exception as e:
    #                 logger.warning("Failed to export graph structure: %s", e)
    #             finally:
    #                 _graph_exported = True
    
    # 返回 app 和 runner 引用（用于 Engine 清理容器）
    return app, runner
