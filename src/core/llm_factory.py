from langchain_openai import ChatOpenAI
from langchain_core.language_models import BaseChatModel
from src.config.settings import settings


class LLMFactory:

    @staticmethod
    def create_llm(agent_name: str) -> tuple[BaseChatModel, dict]:
        try:
            llm_config = settings.AGENTS_CONFIG[agent_name]
        except KeyError:
            llm_config = None
            raise KeyError(f"Agent config not found: {agent_name}")
        client = ChatOpenAI(
            model=llm_config["model"],
            api_key=llm_config["api_key"],
            base_url=llm_config["base_url"],
            temperature=llm_config.get("temperature", None), # 值越小，输出越稳定
            top_p = llm_config.get("top_p", None) # 按累计概率划定候选集合：只从达到阈值的最小候选集合中采样
        )
        info = {
            "model_name": llm_config["model"],
            "temperature": llm_config.get("temperature", None),
            "max_tokens": llm_config.get("max_tokens", None),
            "top_p": llm_config.get("top_p", None),
        }
        return client, info
