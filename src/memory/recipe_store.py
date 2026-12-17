from src.memory.sqlite_recipe_store import SqliteRecipeStore


class RecipeStore(SqliteRecipeStore):
    def __init__(self, store_path: str = "memory_store.json"):
        super().__init__(store_path)
