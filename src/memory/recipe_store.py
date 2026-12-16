import logging
from pathlib import Path
from typing import Dict, List, Optional
from src.web.json_store import lock_for, read_json, write_json

# MVP实现：基于本地 JSON 文件的简单“记忆”存储
# 后续优化路线会是 ChromaDB 或 Milvus
class RecipeStore:
    def __init__(self, store_path: str = "memory_store.json"):
        self.store_path = Path(store_path)
        self.logger = logging.getLogger("RecipeStore")
        # 确保父目录存在（把 store_path 当作文件路径处理）
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.data = self._load()

    def _load(self) -> List[Dict]:
        data = read_json(self.store_path, [])
        if not isinstance(data, list):
            raise ValueError("Invalid recipe store")
        return data

    def _save(self):
        write_json(self.store_path, self.data)

    def list_recipes(self) -> List[Dict]:
        with lock_for(self.store_path):
            return self._load()

    def append_manual(self, recipe: Dict) -> int:
        with lock_for(self.store_path):
            self.data = self._load()
            self.data.append(recipe)
            self._save()
            return len(self.data) - 1

    def delete_at(self, index: int) -> bool:
        with lock_for(self.store_path):
            self.data = self._load()
            if index < 0 or index >= len(self.data):
                return False
            self.data.pop(index)
            self._save()
            return True
        
    def _get_embedding(self, text: str) -> List[float]:
        """
        [待实现]
        这里将来会调用 OpenAI Embeddings 或 HuggingFace 来获取向量。
        为了符合草案要求，我们先定义好接口。
        """
        # return openai.embeddings.create(input=[text], model="text-embedding-3-small").data[0].embedding
        return [0.0] * 1536

    def search_vector(self, query: str) -> Optional[Dict]:
        """
        语义检索接口。
        """
        # query_vec = self._get_embedding(query)
        # best_dot_product = -1
        # ... 向量检索逻辑 ...
        return None

    def search_no_count(self, key_type: str, key_keys: List[str]) -> Optional[Dict]:
        """
        检索但不递增 hit_count。用于存在性检查等内部查询。
        """
        with lock_for(self.store_path):
            for item in self._load():
                if item["key_type"] == key_type and set(item["key_keys"]) == set(key_keys):
                    return dict(item)
        return None

    def search(self, key_type: str, key_keys: List[str]) -> Optional[Dict]:
        """
        启发式检索（按类型 + 字段精确匹配）。
        本质上是对精确结构匹配做一次“哈希查找”。
        命中配方时递增 hit_count。
        """
        with lock_for(self.store_path):
            self.data = self._load()
            for item in self.data:
                if item["key_type"] == key_type and set(item["key_keys"]) == set(key_keys):
                    self.logger.info(f"Hit recipe for {key_type}")
                    item["hit_count"] = item.get("hit_count", 0) + 1
                    self._save()
                    return dict(item)
        return None

    def add_recipe(self, key_type: str, key_keys: List[str], code_template: str, commands: List[str] | None = None, template_variables: List[str] | None = None, original_code: str | None = None, metadata: Dict | None = None):
        """
        保存验证成功的配方。
        """
        description = f"Method to verify {key_type} with keys {key_keys}"
        # vector = self._get_embedding(description)
        
        # 简单去重
        with lock_for(self.store_path):
            self.data = self._load()
            if any(item["key_type"] == key_type and set(item["key_keys"]) == set(key_keys) for item in self.data):
                return False

            self.logger.info(f"Learning new recipe for {key_type}...")
            new_recipe = {
                "key_type": key_type,
                "key_keys": key_keys,
                "code_template": code_template,
                "original_code": original_code,
                "template_variables": template_variables or [],
                "commands": commands or [],
                "description": description,
                "hit_count": 0,
                "success_count": 1
            }
            if metadata:
                new_recipe.update(metadata)
            self.data.append(new_recipe)
            self._save()
            return True

    def increment_success_count(self, key_type: str, key_keys: List[str]) -> bool:
        """
        递增已有配方的 success_count（在验证通过后调用）。
        找到并更新成功返回 True，否则返回 False。
        """
        with lock_for(self.store_path):
            self.data = self._load()
            for item in self.data:
                if item["key_type"] == key_type and set(item["key_keys"]) == set(key_keys):
                    item["success_count"] = item.get("success_count", 1) + 1
                    self._save()
                    self.logger.info(f"Updated success_count for {key_type} to {item['success_count']}")
                    return True
        return False

    def increment_hit_count(self, key_type: str, key_keys: List[str]) -> bool:
        """
        手动递增已有配方的 hit_count（与 search 分开使用）。
        找到并更新成功返回 True，否则返回 False。
        """
        with lock_for(self.store_path):
            self.data = self._load()
            for item in self.data:
                if item["key_type"] == key_type and set(item["key_keys"]) == set(key_keys):
                    item["hit_count"] = item.get("hit_count", 0) + 1
                    self._save()
                    self.logger.info(f"Updated hit_count for {key_type} to {item['hit_count']}")
                    return True
        return False
