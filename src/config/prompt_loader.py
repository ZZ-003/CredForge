import yaml
from pathlib import Path
from typing import Any

class PromptLoader:
    # 输入 config\prompts 
    def __init__(self, directory_path: str):
        """
        初始化 PromptLoader
        :param directory_path: 存放 yaml 文件的文件夹路径
        """
        self.directory_path = Path(directory_path)
        self.prompts = self.load_all()

    def load_all(self) -> dict[str, Any]:
        """
        Load all .yml or .yaml files in the directory
                :return: dictionary {file name (no suffix): yaml content}
        """
        if not self.directory_path.exists():
            raise FileNotFoundError(f"Directory does not exist: {self.directory_path}")
        
        prompts = {}

        # 遍历目录下的所有文件
        for file_path in self.directory_path.iterdir():
            # 检查文件后缀是否为 yaml 或 yml
            if file_path.is_file() and file_path.suffix in ['.yml', '.yaml']:
                try:
                    with open(file_path, 'r', encoding='utf-8') as f:
                        content = yaml.safe_load(f)
                        
                        # file_path.stem 获取不带后缀的文件名 (例如 'data.yaml' -> 'data')
                        key_name = file_path.stem 
                        prompts[key_name] = content
                except Exception as e:
                    print(f"Warning: Failed to load file {file_path.name}: {e}")
                    
        return prompts
    